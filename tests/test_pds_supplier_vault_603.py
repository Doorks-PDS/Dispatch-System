"""Supplier archive protection covers document uploads without crossing into SDC."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import io
from pathlib import Path
import threading

from fastapi import HTTPException, UploadFile
import pytest

from app.routers import document_vault as vault
from app.services import pds_supplier_archive as archive
from tests.test_pds_import_history_600 import account
from tests.test_pds_supplier_batches_603 import imported, preview, confirm


def upload(request,name,*,platform='pds',extracted=''):
    return asyncio.run(vault.create(
        platform,request,document_type='vendor_bill',vendor=name,
        document_number='BILL-001',document_date='2026-11-30',po_number='',
        job_number='',notes='Office bill reference',extracted_json=extracted,
        library_scope='accounting',source_order_id='',
        file=UploadFile(file=io.BytesIO(b'%PDF-1.4\nDocument fixture\n'),filename='bill.pdf')))


@pytest.mark.parametrize('reference',['vendor','extracted'])
def test_archived_supplier_cannot_receive_new_pds_vault_reference(account,reference):
    request,_=account;batch,suppliers=imported(request)
    confirm(request,batch,preview(request,batch))
    name=suppliers[0]['name']
    with pytest.raises(HTTPException) as exc:
        upload(request,name if reference=='vendor' else '',
               extracted='' if reference=='vendor' else '{"supplier_id":"'+suppliers[0]['id']+'"}')
    assert exc.value.status_code==409
    folder=Path(request.app.state.data_dir)/'document_vault'/'pds'
    assert not (folder/'records.json').exists()
    assert not (folder/'attachments').exists()


def test_existing_pds_vault_reference_protects_supplier_and_document(account):
    request,_=account;batch,suppliers=imported(request)
    saved=upload(request,suppliers[0]['name'])['item']
    folder=Path(request.app.state.data_dir)/'document_vault'/'pds'
    before={path.relative_to(folder):path.read_bytes() for path in folder.rglob('*') if path.is_file()}
    plan=preview(request,batch)
    assert plan['counts']['protected']==1 and plan['counts']['eligible']==0
    assert 'Referenced in document_vault/pds/records.json' in plan['rows'][0]['reasons']
    with pytest.raises(HTTPException):confirm(request,batch,plan)
    assert {path.relative_to(folder):path.read_bytes() for path in folder.rglob('*') if path.is_file()}==before
    assert vault.read(folder/'records.json')[0]['id']==saved['id']


def test_sdc_vault_remains_independent_of_archived_pds_supplier(account):
    request,_=account;batch,suppliers=imported(request)
    confirm(request,batch,preview(request,batch))
    request.session['active_platform']='sdc'
    saved=upload(request,suppliers[0]['name'],platform='sdc')['item']
    assert saved['vendor']==suppliers[0]['name']
    folder=Path(request.app.state.data_dir)/'document_vault'/'sdc'
    before={path.relative_to(folder):path.read_bytes() for path in folder.rglob('*') if path.is_file()}
    request.session['active_platform']='pds'
    plan=preview(request,batch,'restore')
    assert plan['counts']['eligible']==1
    assert confirm(request,batch,plan,'restore')['restored']==1
    assert {path.relative_to(folder):path.read_bytes() for path in folder.rglob('*') if path.is_file()}==before


def test_supplier_archive_serializes_a_concurrent_vault_upload(account,monkeypatch):
    request,_=account;batch,suppliers=imported(request);plan=preview(request,batch)
    checked=threading.Event();release=threading.Event();started=threading.Event()
    real=archive.references
    def pause(*args):
        result=real(*args);checked.set();assert release.wait(5);return result
    monkeypatch.setattr(archive,'references',pause)
    def write_document():
        started.set();return upload(request,suppliers[0]['name'])
    with ThreadPoolExecutor(max_workers=2) as pool:
        removing=pool.submit(confirm,request,batch,plan)
        assert checked.wait(5)
        writing=pool.submit(write_document)
        assert started.wait(5) and not writing.done()
        release.set()
        assert removing.result(5)['archived']==1
        with pytest.raises(HTTPException) as exc:writing.result(5)
        assert exc.value.status_code==409
    folder=Path(request.app.state.data_dir)/'document_vault'/'pds'
    assert not (folder/'records.json').exists() and not (folder/'attachments').exists()
