"""Supplier uploads: reversible history-only entry point, source proof and writer races."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import copy
import io
import json
from pathlib import Path
import threading

from fastapi import HTTPException, UploadFile
import pytest

from app.routers import data, pds_catalog_import as history, pds_purchase_orders as po
from app.routers import pds_supplier_quotes as quotes
from app.routers import accounting, accounting_ledger as ledger, receipts
from app.services import pds_supplier_archive as archive
from app.services import pds_qbo_master_links as links
from tests.test_pds_import_history_600 import account


def imported(request,names=('Supplier One',)):
    raw=('Vendor Name,Notes\n'+''.join(name+',Source detail\n' for name in names)).encode()
    staged=asyncio.run(po.preview_import_file(request,UploadFile(file=io.BytesIO(raw),filename='suppliers.csv')))
    batch=po.ImportBatch(kind='vendors',rows=staged['rows'],source_token=staged['source_token'],confirm_import=True)
    po.preview_import(batch,request)
    result=po.commit_import(batch,request)
    return result['batch_id'],po._read(po._supplier_path(request),[])


def preview(request,batch,action='undo'):
    if action=='restore':return history.restore_preview(request,batch)
    detail=history.batch_detail(request,batch)
    return history.undo_preview(request,batch,history.BatchReview(review_token=detail['review_token']))


def confirm(request,batch,plan,action='undo'):
    payload=history.BatchConfirm(preview_token=plan['preview_token'],confirm=True,confirmation_text=plan.get('confirmation_text',''))
    return (history.undo_batch if action=='undo' else history.restore_batch)(request,batch,payload)


def order(request,supplier):
    return po.create_order(po.POInput(data={'supplier_id':supplier['id'],'vendor':supplier['name'],
        'description':'Hardware for stock','status':'Draft','quantity':1,'unit_cost':10}),request)


def write_relative(request,relative,value):
    target=Path(request.app.state.data_dir)/relative;target.parent.mkdir(parents=True,exist_ok=True)
    target.write_text(json.dumps(value));return target


def test_supplier_three_steps_archive_original_records_and_restore_exactly(account):
    request,catalog=account;catalog_before=catalog.read_bytes()
    batch,original=imported(request,('Supplier One','Supplier Two'))
    with pytest.raises(HTTPException,match='Step 1'):
        history.undo_preview(request,batch,history.BatchReview(review_token=''))
    plan=preview(request,batch)
    assert plan['kind']=='vendors' and plan['counts']['eligible']==2
    with pytest.raises(HTTPException,match='Step 3'):
        history.undo_batch(request,batch,history.BatchConfirm(preview_token=plan['preview_token'],confirm=True,confirmation_text='REMOVE'))
    assert po._read(po._supplier_path(request),[])==original
    result=confirm(request,batch,plan)
    assert result['archived']==2 and result['affected_ids']==sorted(row['id'] for row in original)
    saved=po._read(po._supplier_path(request),[])
    assert len(saved)==2 and all(archive.is_archived(row) for row in saved)
    assert po.list_suppliers(request)['items']==[] and catalog.read_bytes()==catalog_before
    for row,old in zip(saved,original):
        assert {k:v for k,v in row.items() if k not in archive.ARCHIVE_FIELDS}==old
    assert confirm(request,batch,plan)['duplicate'] is True
    restore=preview(request,batch,'restore');assert restore['counts']['eligible']==2
    assert confirm(request,batch,restore,'restore')['restored']==2
    assert po._read(po._supplier_path(request),[])==original
    assert history.batch_detail(request,batch)['can_restage'] is False


def test_preexisting_edited_and_used_suppliers_are_protected(account):
    request,_=account
    existing={'id':'existing-supplier','name':'Already saved','notes':'Keep office record'}
    po._write(po._supplier_path(request),[existing])
    batch,saved=imported(request,('Already saved','Edited supplier','Used supplier','Unused supplier'))
    rows={row['name']:row for row in saved}
    po.update_supplier(rows['Edited supplier']['id'],po.POInput(data={**rows['Edited supplier'],'notes':'Office correction'}),request)
    purchase=order(request,rows['Used supplier'])
    before=copy.deepcopy(po._read(po._supplier_path(request),[]))
    plan=preview(request,batch)
    assert plan['counts']['eligible']==1 and plan['counts']['protected']==2
    assert existing['id'] not in {row['id'] for row in plan['rows']}
    result=confirm(request,batch,plan)
    assert result['archived']==1 and result['protected']==2
    after=po._read(po._supplier_path(request),[])
    for row,old in zip(after,before):
        if row['name']!='Unused supplier':assert row==old
    assert po._read(po._paths(request)[0],[])==[purchase]


@pytest.mark.parametrize('relative,build',[
    ('pds_supplier_quotes/requests.json',lambda s:[{'supplier_id':s['id']}]),
    ('pds_purchase_orders/records.json',lambda s:[{'vendor':s['name']}]),
    ('parts_catalog.json',lambda s:{'items':[{'id':'part','supplier':s['name']}]}),
    ('receipts/receipts.json',lambda s:[{'vendor':s['name']}]),
    ('accounting/receiving.json',lambda s:[{'supplier':s['name']}]),
    ('accounting_ledger/pds/bills.json',lambda s:[{'supplier':s['name']}]),
    ('accounting_ledger/pds/payments.json',lambda s:[{'party':s['name'],'direction':'sent'}]),
    ('pds_qbo_master_links.json',lambda s:{'items':{'suppliers:'+s['id']:{'pds_id':s['id']}}}),
])
def test_supplier_usage_preserves_existing_links(account,relative,build):
    request,_=account;batch,rows=imported(request)
    target=write_relative(request,relative,build(rows[0]));before=target.read_bytes()
    plan=preview(request,batch)
    assert plan['counts']['eligible']==0 and plan['counts']['protected']==1
    assert any(relative in reason for reason in plan['rows'][0]['reasons'])
    with pytest.raises(HTTPException):confirm(request,batch,plan)
    assert target.read_bytes()==before and not archive.is_archived(po._read(po._supplier_path(request),[])[0])


@pytest.mark.parametrize('content',['not JSON','{"wrong_shape": []}'])
def test_unreadable_or_wrong_shape_usage_blocks_archive(account,content):
    request,_=account;batch,_=imported(request)
    target=write_relative(request,'pds_purchase_orders/records.json',[]);target.write_text(content)
    plan=preview(request,batch)
    assert plan['counts']['protected']==1 and plan['counts']['eligible']==0
    assert 'Cannot verify supplier usage' in plan['rows'][0]['reasons'][0]


def test_other_workspace_names_do_not_block_pds_supplier_archive(account):
    request,_=account;batch,rows=imported(request)
    write_relative(request,'business_workspaces/sdc/purchase_orders.json',[{'vendor':rows[0]['name']}])
    write_relative(request,'accounting_ledger/sdc/bills.json',[{'supplier':rows[0]['name']}])
    write_relative(request,'document_vault/sdc/records.json',[{'vendor':rows[0]['name']}])
    assert preview(request,batch)['counts']['eligible']==1


def test_supplier_usage_directory_symlink_cannot_silently_skip_references(account,tmp_path):
    request,_=account;batch,_=imported(request)
    target=tmp_path/'linked-content';target.mkdir()
    (tmp_path/'pds_purchase_orders').symlink_to(target,target_is_directory=True)
    plan=preview(request,batch)
    assert plan['counts']['eligible']==0 and plan['counts']['protected']==1
    assert 'linked directory requires review' in plan['rows'][0]['reasons'][0]


def test_reference_created_after_preview_requires_new_preview(account):
    request,_=account;batch,rows=imported(request);plan=preview(request,batch)
    order(request,rows[0])
    with pytest.raises(HTTPException,match='changed after preview'):confirm(request,batch,plan)
    assert preview(request,batch)['counts']['protected']==1


def test_expired_or_other_owner_preview_cannot_archive(account):
    request,_=account;batch,_=imported(request);plan=preview(request,batch)
    original=copy.deepcopy(request.state.auth_user);request.state.auth_user={'id':'different-admin','name':'Different Admin'}
    with pytest.raises(HTTPException):confirm(request,batch,plan)
    request.state.auth_user=original
    path,doc=history._manifest(request,batch);doc['action_preview']['created_epoch']=0;history._save_manifest(path,doc)
    with pytest.raises(HTTPException,match='expired'):confirm(request,batch,plan)
    assert not archive.is_archived(po._read(po._supplier_path(request),[])[0])


@pytest.mark.parametrize('role,platform',[('tech','pds'),('office','pds'),('office_admin','sdc')])
def test_only_pds_office_admin_can_archive(account,role,platform):
    request,_=account;batch,_=imported(request)
    request.state.auth_role=role;request.session['active_platform']=platform
    with pytest.raises(HTTPException) as exc:preview(request,batch)
    assert exc.value.status_code==403


def test_archived_suppliers_cannot_get_new_po_rfq_or_catalog_references(account):
    request,_=account;batch,rows=imported(request);supplier=rows[0]
    confirm(request,batch,preview(request,batch))
    for operation in (
        lambda:order(request,supplier),
        lambda:quotes.create_quote(quotes.QuoteDraft(supplier_id=supplier['id'],description='Hardware request'),request),
        lambda:quotes.create_quote(quotes.QuoteDraft(supplier_name=supplier['name'],description='Hardware request'),request),
        lambda:data.create_part(request,data.PartPayload(manufacturer='Maker',part_number='P1',description='Test part',supplier=supplier['name'])),
        lambda:po.create_supplier(po.POInput(data={'name':supplier['name']}),request),
    ):
        with pytest.raises(HTTPException):operation()
    assert po._read(po._paths(request)[0],[])==[]
    assert quotes._read(quotes._folder(request)/'requests.json')==[]
    confirm(request,batch,preview(request,batch,'restore'),'restore')
    assert order(request,supplier)['supplier_id']==supplier['id']
    assert quotes.create_quote(quotes.QuoteDraft(supplier_id=supplier['id'],description='Hardware request'),request)['item']['supplier_id']==supplier['id']


@pytest.mark.parametrize('operation',['edit','status','delete'])
def test_archived_supplier_can_only_be_restored_from_history(account,operation):
    request,_=account;batch,rows=imported(request);supplier=rows[0];confirm(request,batch,preview(request,batch))
    original=po._supplier_path(request).read_bytes()
    with pytest.raises(HTTPException) as exc:
        if operation=='edit':po.update_supplier(supplier['id'],po.POInput(data=supplier),request)
        elif operation=='status':po.set_supplier_status(supplier['id'],{'active':True},request)
        else:po.delete_supplier(supplier['id'],request)
    assert exc.value.status_code==409 and po._supplier_path(request).read_bytes()==original


def test_changed_archived_record_is_protected_from_restore(account):
    request,_=account;batch,_=imported(request);confirm(request,batch,preview(request,batch))
    rows=po._read(po._supplier_path(request),[]);rows[0]['notes']='Later edit outside normal UI';po._write(po._supplier_path(request),rows)
    plan=preview(request,batch,'restore')
    assert plan['counts']['protected']==1 and plan['counts']['eligible']==0
    with pytest.raises(HTTPException):confirm(request,batch,plan,'restore')


def test_archive_recovery_recognizes_applied_supplier_write(account,monkeypatch):
    request,_=account;batch,original=imported(request);plan=preview(request,batch)
    real=history._complete_pending
    def interrupted(*args,**kwargs):raise OSError('Simulated interruption after destination save')
    monkeypatch.setattr(history,'_complete_pending',interrupted)
    with pytest.raises(HTTPException) as exc:confirm(request,batch,plan)
    assert exc.value.status_code==503
    assert archive.is_archived(po._read(po._supplier_path(request),[])[0])
    monkeypatch.setattr(history,'_complete_pending',real)
    detail=history.batch_detail(request,batch)
    assert detail['can_restore'] and detail['operations'][-1]['recovered']
    assert confirm(request,batch,plan)['duplicate'] is True
    confirm(request,batch,preview(request,batch,'restore'),'restore')
    assert po._read(po._supplier_path(request),[])==original


def test_archive_holds_reference_writer_lock_until_supplier_state_changes(account,monkeypatch):
    request,_=account;batch,rows=imported(request);plan=preview(request,batch)
    entered=threading.Event();release=threading.Event();real=archive.references
    def pause(*args):
        result=real(*args);entered.set();assert release.wait(5);return result
    monkeypatch.setattr(archive,'references',pause)
    with ThreadPoolExecutor(max_workers=2) as pool:
        removing=pool.submit(confirm,request,batch,plan)
        assert entered.wait(5)
        writing=pool.submit(order,request,rows[0])
        assert not writing.done()
        release.set()
        assert removing.result(5)['archived']==1
        with pytest.raises(HTTPException):writing.result(5)
    assert po._read(po._paths(request)[0],[])==[]


def test_supplier_edit_after_preview_prevents_bulk_overwrite(account):
    request,_=account;batch,rows=imported(request);plan=preview(request,batch)
    po.update_supplier(rows[0]['id'],po.POInput(data={**rows[0],'notes':'Keep this correction'}),request)
    with pytest.raises(HTTPException,match='changed after preview'):confirm(request,batch,plan)
    assert po._read(po._supplier_path(request),[])[0]['notes']=='Keep this correction'


def json_body(request,value):
    async def read():return value
    request.json=read


def receipt(request,vendor):
    return asyncio.run(receipts.create_receipt(request,date='2026-11-30',employee='Office Admin',vendor=vendor,
        amount=12,card_last4='',receipt_number='',notes='',category='Parts & Materials',document_type='Receipt',
        job_number='',customer='',stock_reference='',po_number='',
        file=UploadFile(file=io.BytesIO(b'receipt attachment'),filename='receipt.pdf'),x_api_key=None))


def test_archived_supplier_blocks_new_accounting_receipts_and_ledger_entries(account):
    request,_=account;batch,rows=imported(request);name=rows[0]['name']
    request.session['accounting_pin_user']=request.state.auth_user['id']
    confirm(request,batch,preview(request,batch))
    json_body(request,{'supplier':name,'lines':[]})
    with pytest.raises(HTTPException,match='Restore the upload'):asyncio.run(accounting.create('receiving',request))
    with pytest.raises(HTTPException,match='Restore the upload'):receipt(request,name)
    with pytest.raises(HTTPException,match='Restore the upload'):
        ledger.create('pds','bills',request,ledger.Payload(data={'supplier':name,'bill_number':'B1','amount':'12'}))
    with pytest.raises(HTTPException,match='Restore the upload'):
        ledger.create('pds','payments',request,ledger.Payload(data={'direction':'sent','method':'Check','reference_id':'B1','party':name,'amount':'12'}))
    assert not list((Path(request.app.state.data_dir)/'receipts').iterdir())
    # The same display name in the separate SDC workspace remains usable.
    request.session['active_platform']='sdc'
    assert ledger.create('sdc','bills',request,ledger.Payload(data={'supplier':name,'bill_number':'B1','amount':'12'}))['item']['supplier']==name
    request.session['active_platform']='pds'
    confirm(request,batch,preview(request,batch,'restore'),'restore')
    assert receipt(request,name)['item']['vendor']==name
    assert asyncio.run(accounting.create('receiving',request))['item']['supplier']==name
    assert ledger.create('pds','bills',request,ledger.Payload(data={'supplier':name,'bill_number':'B1','amount':'12'}))['item']['supplier']==name


def test_other_saved_records_cannot_be_edited_to_reference_archived_supplier(account):
    request,_=account;batch,rows=imported(request);request.session['accounting_pin_user']=request.state.auth_user['id']
    saved_receipt=receipt(request,'Unrelated supplier')['item']
    json_body(request,{'supplier':'Unrelated supplier','lines':[]})
    saved_receiving=asyncio.run(accounting.create('receiving',request))['item']
    saved_bill=ledger.create('pds','bills',request,ledger.Payload(data={'supplier':'Unrelated supplier','bill_number':'B1','amount':'12'}))['item']
    confirm(request,batch,preview(request,batch))
    json_body(request,{'vendor':rows[0]['name']})
    with pytest.raises(HTTPException):asyncio.run(receipts.edit_receipt(request,saved_receipt['id']))
    json_body(request,{'supplier':rows[0]['name']})
    with pytest.raises(HTTPException):asyncio.run(accounting.update('receiving',saved_receiving['id'],request))
    with pytest.raises(HTTPException):ledger.update_bill('pds',saved_bill['id'],request,ledger.Payload(data={'supplier':rows[0]['name']}))
    assert receipts._load(receipts._paths(request)[1])==[saved_receipt]
    assert accounting.read(accounting.paths(request),'receiving')==[saved_receiving]
    assert ledger.load(ledger.path(request,'pds','bills'))==[saved_bill]


@pytest.mark.parametrize('platform',['sdc','doorks'])
def test_legacy_physical_pds_stores_keep_reference_guard_across_ui_workspaces(account,platform):
    request,_=account;batch,rows=imported(request);supplier=rows[0]
    request.session['accounting_pin_user']=request.state.auth_user['id']
    confirm(request,batch,preview(request,batch))
    request.session['active_platform']=platform
    json_body(request,{'supplier':supplier['name'],'lines':[]})
    # PDS accounting now rejects a different selected workspace before reaching
    # the supplier-reference guard, even if its old PIN session is unlocked.
    with pytest.raises(HTTPException,match='Switch to the PDS workspace') as denied:
        asyncio.run(accounting.create('receiving',request))
    assert denied.value.status_code==403
    with pytest.raises(HTTPException,match='Select the PDS workspace') as denied:
        receipt(request,supplier['name'])
    assert denied.value.status_code==403
    with pytest.raises(HTTPException,match='Restore the upload'):
        data.create_part(request,data.PartPayload(manufacturer='Maker',part_number='P1',description='Test part',supplier=supplier['name']))
    assert accounting.read(accounting.paths(request),'receiving')==[]
    assert receipts._load(receipts._paths(request)[1])==[]
    assert json.loads(data._parts_path(request).read_text())['items']==[]


def test_quickbooks_approval_rechecks_supplier_after_provider_read(account,monkeypatch):
    request,_=account;batch,rows=imported(request);supplier=rows[0];plan=preview(request,batch)
    monkeypatch.setattr(links.qb,'_admin',lambda *a,**k:None)
    monkeypatch.setattr(links,'_company',lambda *a:('123','sandbox','test-token'))
    calls=[]
    def provider_reply(*args,**kwargs):
        calls.append(True)
        confirm(request,batch,plan)
        return io.BytesIO(json.dumps({'QueryResponse':{'Vendor':[{'Id':'456','DisplayName':supplier['name'],'Active':True}]}}).encode())
    monkeypatch.setattr(links,'urlopen',provider_reply)
    with pytest.raises(HTTPException,match='Supplier changed'):
        links.approve(request,'suppliers',supplier['id'],'456',confirm=True)
    assert calls==[True] and not links._path(request).exists()
    with pytest.raises(HTTPException,match='Active unique'):
        links.approve(request,'suppliers',supplier['id'],'456',confirm=True)
    assert calls==[True]  # Already archived suppliers never trigger a provider request.


def test_restore_protects_new_reference_written_outside_normal_routes(account):
    request,_=account;batch,rows=imported(request);confirm(request,batch,preview(request,batch))
    write_relative(request,'pds_purchase_orders/records.json',[{'supplier_id':rows[0]['id']}])
    plan=preview(request,batch,'restore')
    assert plan['counts']['protected']==1 and plan['counts']['eligible']==0
    with pytest.raises(HTTPException):confirm(request,batch,plan,'restore')


@pytest.mark.parametrize('action',['undo','restore'])
def test_supplier_name_collisions_protect_both_archive_and_restore(account,action):
    request,_=account;batch,rows=imported(request)
    if action=='restore':confirm(request,batch,preview(request,batch))
    saved=po._read(po._supplier_path(request),[])
    saved.append({'id':'other-supplier','name':'  supplier   ONE  ','notes':'Separate identity'})
    po._write(po._supplier_path(request),saved)
    plan=preview(request,batch,action)
    assert plan['counts']['protected']==1 and plan['counts']['eligible']==0
    assert 'matches another saved supplier' in plan['rows'][0]['reasons'][0]
    with pytest.raises(HTTPException):confirm(request,batch,plan,action)
    assert po._read(po._supplier_path(request),[])==saved


def test_archive_recovery_before_destination_write_never_claims_success(account,monkeypatch):
    request,_=account;batch,rows=imported(request);plan=preview(request,batch)
    real=history._write
    def fail_destination(path,value):
        if path==po._supplier_path(request):raise OSError('Simulated write interruption')
        return real(path,value)
    monkeypatch.setattr(history,'_write',fail_destination)
    with pytest.raises(HTTPException) as exc:confirm(request,batch,plan)
    assert exc.value.status_code==503 and po._read(po._supplier_path(request),[])==rows
    monkeypatch.setattr(history,'_write',real)
    detail=history.batch_detail(request,batch)
    assert detail['operations'][-1]['status']=='not_applied' and detail['operations'][-1]['recovered']
    with pytest.raises(HTTPException,match='made no change'):confirm(request,batch,plan)
    assert confirm(request,batch,preview(request,batch))['archived']==1
