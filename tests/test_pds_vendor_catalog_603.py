"""Vendor source detail and internal-charge imports use isolated test data."""
import asyncio
import csv
import io
import json

from fastapi import HTTPException, UploadFile
import pytest

from app.routers import pds_catalog_import as catalog, pds_purchase_orders as suppliers
from app.routers import pds_parts_store as storefront
from tests.test_pds_import_history_600 import account
from tests.test_pds_import_batches_600 import isolated, stage, reviewed, commit, part, action


def vendor_upload(request, notes=None, name='Source supplier', notes_header='Notes'):
    row={'Vendor Name':name,'Contact':'Source contact','Address':'100 Source Street, Example, CA 92025'}
    if notes is not None:
        row[notes_header]=notes
    stream=io.StringIO()
    writer=csv.DictWriter(stream,fieldnames=list(row));writer.writeheader();writer.writerow(row)
    staged=asyncio.run(suppliers.preview_import_file(request,UploadFile(
        file=io.BytesIO(stream.getvalue().encode()),filename='vendor-review.csv')))
    payload=suppliers.ImportBatch(kind='vendors',rows=staged['rows'],
        source_token=staged['source_token'],confirm_import=True)
    return payload


@pytest.mark.parametrize('notes_header',['Notes','Import Notes'])
def test_supplier_import_keeps_reviewed_notes_and_source_history(account,notes_header):
    request,_=account
    notes='QuickBooks vendor: Source supplier.\nCompany and separate shipping details: '+('source detail; '*70)
    assert 250<len(notes)<2000
    payload=vendor_upload(request,notes,notes_header=notes_header)
    assert suppliers.preview_import(payload,request)['new_count']==1
    result=suppliers.commit_import(payload,request)
    saved=suppliers._read(suppliers._supplier_path(request),[])
    assert len(saved)==1 and saved[0]['notes']==notes.strip()
    assert saved[0]['address']=='100 Source Street, Example, CA 92025'
    history=catalog.batch_detail(request,result['batch_id'])
    assert history['removal_supported'] and history['source']['filename']=='vendor-review.csv'
    # Same file retry does not duplicate the supplier or change source detail.
    assert suppliers.commit_import(payload,request)['duplicate'] is True
    assert suppliers._read(suppliers._supplier_path(request),[])==saved


@pytest.mark.parametrize('notes',[None,'','   '])
def test_supplier_import_without_notes_retains_legacy_behavior(account,notes):
    request,_=account;payload=vendor_upload(request,notes)
    suppliers.preview_import(payload,request);suppliers.commit_import(payload,request)
    assert suppliers._read(suppliers._supplier_path(request),[])[0]['notes']=='Imported from reviewed file'


def test_supplier_overlength_notes_stop_before_writing(account):
    request,_=account;payload=vendor_upload(request,'x'*2001)
    with pytest.raises(HTTPException) as exc:
        suppliers.preview_import(payload,request)
    assert exc.value.status_code==422
    assert suppliers._read(suppliers._supplier_path(request),[])==[]


def test_existing_supplier_is_not_overwritten_by_source_notes(account):
    request,_=account
    original={'id':'existing-supplier','name':'Source supplier','notes':'Keep office notes','phone':'555-0100'}
    suppliers._write(suppliers._supplier_path(request),[original])
    payload=vendor_upload(request,'Different uploaded notes')
    checked=suppliers.preview_import(payload,request)
    assert checked['duplicate_count']==1
    assert suppliers.commit_import(payload,request)['created']==0
    assert suppliers._read(suppliers._supplier_path(request),[])==[original]


def test_miscellaneous_charge_is_nonstock_unpriced_and_not_in_public_store(isolated):
    request,path,before=isolated
    row=part('Miscellaneous parts',manufacturer='Priority Door Systems',
        description='Fasteners, lubricant, shims, etc.',item_type='service')
    staged,_=stage(request,[row]);result,_=commit(request,staged)
    saved=json.loads(path.read_text())['items']
    charge=next(record for record in saved if record['part_number']=='Miscellaneous parts')
    assert charge['description']=='Fasteners, lubricant, shims, etc.'
    assert charge['item_type']=='service'
    assert charge['price']==charge['supplier_rate']==''
    assert charge['opening_quantity']==charge['starting_quantity']==0
    assert charge['id'] not in {record['id'] for record in storefront._raw_items(request)}
    assert saved[0]==before['items'][0]
    # Service import keeps the existing safe parts-batch archive/restore workflow.
    _,removed,_=action(request,result['batch_id'],'undo')
    assert removed['archived']==1
    _,restored,_=action(request,result['batch_id'],'restore')
    assert restored['restored']==1
    charge=next(record for record in json.loads(path.read_text())['items'] if record['id']==charge['id'])
    assert charge['item_type']=='service' and charge['description']=='Fasteners, lubricant, shims, etc.'


def test_ordinary_catalog_without_item_type_stays_a_stockable_part(isolated):
    request,path,_=isolated
    staged,_=stage(request,[part('ORDINARY')]);commit(request,staged)
    assert json.loads(path.read_text())['items'][-1]['item_type']=='part'


@pytest.mark.parametrize('item_type',['stock','charge','true','part/service'])
def test_unknown_item_type_is_rejected_during_review(isolated,item_type):
    request,path,before=isolated
    staged,_=stage(request,[part('BAD-TYPE',item_type=item_type)])
    checked=reviewed(request,staged)
    assert checked['counts']['invalid']==1
    assert json.loads(path.read_text())==before
