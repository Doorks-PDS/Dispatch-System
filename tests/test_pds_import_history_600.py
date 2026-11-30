"""Main Data Import: source-bound, durable, read-only legacy import receipts."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import copy
import csv
import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import threading
from types import SimpleNamespace

from fastapi import FastAPI, HTTPException, UploadFile
import pytest

from app.routers import data, pds_catalog_import as history, pds_purchase_orders as po
from app.services import pds_catalog_guard as guard
from app.services.address_store import AddressStore
from app.services.crm_store import CRMStore


CASES = {
    'vendors': {'Vendor Name':'Supplier One','Phone':'555-1000'},
    'contacts': {'Contact Name':'Contact One','Company Name':'A Company','Email':'one@example.test'},
    'addresses': {'Service Address':'100 Main Street','City':'Escondido','State':'CA'},
    'service_vendors': {'Vendor Name':'Service One','Trade':'Glass'},
    'parts': {'SKU':'PART-ONE','Description':'Ordinary repair part','Cost':'12.25'},
    'customers': {'Company Name':'Customer One','Email':'one@example.test'},
}


@pytest.fixture
def account(tmp_path,monkeypatch):
    monkeypatch.setenv('DOORKS_DATA_DIR',str(tmp_path))
    catalog=tmp_path/'parts_catalog.json'
    catalog.write_text(json.dumps({'items':[],'metadata':{'keep':True}}))
    monkeypatch.setattr(data,'_parts_path',lambda request:catalog)
    req=SimpleNamespace(state=SimpleNamespace(auth_user={'id':'admin-1','name':'Upload Admin','email':'admin@example.test'},auth_role='office_admin'),
        session={'active_platform':'pds'},app=SimpleNamespace(state=SimpleNamespace(data_dir=str(tmp_path),project_root=str(tmp_path),
        crm_store=CRMStore(tmp_path),address_store=AddressStore(tmp_path))))
    return req,catalog


def upload(req,kind='vendors',repeat=False):
    row=CASES[kind];stream=io.StringIO();writer=csv.DictWriter(stream,fieldnames=list(row));writer.writeheader();writer.writerow(row)
    if repeat:writer.writerow(row)
    raw=stream.getvalue().encode()
    result=asyncio.run(po.preview_import_file(req,UploadFile(file=io.BytesIO(raw),filename=kind+'-upload.csv')))
    batch=po.ImportBatch(kind=kind,rows=result['rows'],source_token=result['source_token'],confirm_import=True)
    return result,batch,raw


def saved_rows(req,kind):
    if kind=='vendors':return po._read(po._supplier_path(req),[])
    if kind=='service_vendors':return po._read(po._service_vendor_path(req),[])
    if kind=='parts':return json.loads(data._parts_path(req).read_text())['items']
    if kind=='customers':return req.app.state.crm_store.list_customers()
    if kind=='contacts':return req.app.state.crm_store.list_contacts()
    return req.app.state.address_store._load_items()


@pytest.mark.parametrize('kind',list(CASES))
def test_real_file_import_keeps_verified_source_and_read_only_created_ids(account,kind):
    req,catalog=account;before_catalog=catalog.read_bytes()
    staged,batch,raw=upload(req,kind,repeat=True)
    assert saved_rows(req,kind)==[]
    assert po.preview_import(batch,req)['duplicate_count']==1
    req.state.auth_user={'id':'admin-1','name':'Renamed Admin','email':'new@example.test'}
    result=po.commit_import(batch,req)
    assert result['created']==1 and result['skipped']==1 and result['history_only']==(kind!='vendors')
    detail=history.batch_detail(req,result['batch_id'])
    assert detail['uploader']=={'id':'admin-1','display_name':'Upload Admin','email':'admin@example.test'}
    assert detail['uploaded_at'] and detail['source']['filename']==kind+'-upload.csv'
    assert detail['source']['sha256']==hashlib.sha256(raw).hexdigest()
    assert detail['source']['bytes']==len(raw) and detail['source']['rows']==2
    assert detail['result']['added']==1 and detail['result']['selected']==2
    assert {r['id'] for r in detail['created']}=={r['id'] for r in saved_rows(req,kind)}
    assert detail['created'][0]['description'] and bool(detail['review_token'])==(kind=='vendors')
    assert detail['removal_supported']==detail['can_undo']==(kind=='vendors')
    assert not detail['can_restore'] and not detail['can_restage']
    assert next(r for r in history.list_batches(req)['items'] if r['batch_id']==result['batch_id'])['history_only']==(kind!='vendors')
    folder=Path(req.app.state.data_dir)/'pds_import_batches'/result['batch_id']
    assert (folder/'source.upload').read_bytes()==raw
    assert json.loads((folder/'before-import.json').read_text())['items']==[]
    if kind!='vendors':
        for call in (
            lambda:history.undo_preview(req,result['batch_id'],history.BatchReview(review_token='a'*32)),
            lambda:history.restore_preview(req,result['batch_id']),
            lambda:history.restage_batch(req,result['batch_id']),
            lambda:history.undo_batch(req,result['batch_id'],history.BatchConfirm(preview_token='b'*32,confirm=True,confirmation_text='REMOVE '+result['batch_id'][:8])),
            lambda:history.restore_batch(req,result['batch_id'],history.BatchConfirm(preview_token='b'*32,confirm=True)),
        ):
            with pytest.raises(HTTPException) as error:call()
            assert error.value.status_code==409

    before=copy.deepcopy(saved_rows(req,kind))
    assert po.commit_import(batch,req)=={'duplicate':True,**result}
    assert saved_rows(req,kind)==before
    if kind!='parts':assert catalog.read_bytes()==before_catalog


def test_source_token_cannot_cross_owner_workspace_rows_or_destination(account):
    req,_=account;_,batch,_=upload(req)
    with pytest.raises(HTTPException,match='Preview matches'):po.commit_import(batch,req)
    po.preview_import(batch,req)
    original=copy.deepcopy(req.state.auth_user)
    req.state.auth_user={'id':'another-admin'}
    with pytest.raises(HTTPException) as error:po.commit_import(batch,req)
    assert error.value.status_code==403
    req.state.auth_user=original;req.session['active_platform']='sdc'
    with pytest.raises(HTTPException) as error:po.commit_import(batch,req)
    assert error.value.status_code==403
    req.session['active_platform']='pds'
    changed=batch.model_copy(deep=True);changed.rows[0]['Vendor Name']='Forged source'
    with pytest.raises(HTTPException,match='Rows changed'):po.commit_import(changed,req)
    changed=batch.model_copy(deep=True);changed.kind='service_vendors'
    with pytest.raises(HTTPException,match='Preview matches'):po.commit_import(changed,req)
    assert saved_rows(req,'vendors')==saved_rows(req,'service_vendors')==[]
    assert history.list_batches(req)['items']==[]


def test_tampered_original_source_and_missing_authorization_do_not_write(account):
    req,_=account;_,batch,_=upload(req);po.preview_import(batch,req)
    po._import_source_path(req,batch.source_token).with_suffix('.upload').write_bytes(b'changed')
    with pytest.raises(HTTPException,match='Saved import source'):po.commit_import(batch,req)
    req.state.auth_role='office'
    with pytest.raises(HTTPException) as error:po.preview_import(batch,req)
    assert error.value.status_code==403 and saved_rows(req,'vendors')==[]


@pytest.mark.parametrize('malformed',[
    b'[{"id":"existing-part"}]',
    b'{"items":{"existing-part":true}}',
    b'{"items":[null]}',
])
def test_legacy_parts_stops_on_malformed_catalog_without_overwriting(account,malformed):
    req,catalog=account;_,batch,_=upload(req,'parts');po.preview_import(batch,req)
    source_path=po._import_source_path(req,batch.source_token);source_before=source_path.read_bytes()
    catalog.write_bytes(malformed)
    manual=po.ImportBatch(kind='parts',rows=batch.rows,confirm_import=True)
    for call in (lambda:po.preview_import(batch,req),lambda:po.commit_import(batch,req),lambda:po.commit_import(manual,req)):
        with pytest.raises(HTTPException) as error:call()
        assert error.value.status_code==503
        assert catalog.read_bytes()==malformed
        assert source_path.read_bytes()==source_before
    assert history.list_batches(req)['items']==[]


def test_tokenless_legacy_call_has_honest_manual_source_not_a_fabricated_file(account):
    req,_=account;payload=po.ImportBatch(kind='vendors',rows=[CASES['vendors']],confirm_import=True)
    result=po.commit_import(payload,req);detail=history.batch_detail(req,result['batch_id'])
    source=detail['source']
    assert source['filename']==source['sha256']==detail['uploaded_at']==''
    assert source['label']=='Manual or pasted data' and len(source['input_sha256'])==64
    assert source['input_sha256']==po._import_rows_digest(payload.rows)
    assert not (Path(req.app.state.data_dir)/'pds_import_batches'/result['batch_id']/'source.upload').exists()
    assert po.commit_import(payload,req)['created']==0
    assert len(saved_rows(req,'vendors'))==1


def test_uncertain_destination_write_does_not_claim_planned_ids_as_confirmed(account,monkeypatch):
    req,_=account;_,batch,_=upload(req);po.preview_import(batch,req)
    target=po._supplier_path(req);real_write=po._write
    def interrupted(path,value):
        real_write(path,value)
        if path==target:raise OSError('after destination write')
    monkeypatch.setattr(po,'_write',interrupted)
    with pytest.raises(HTTPException) as error:po.commit_import(batch,req)
    assert error.value.status_code==503 and len(saved_rows(req,'vendors'))==1
    item=history.list_batches(req)['items'][0];detail=history.batch_detail(req,item['batch_id'])
    assert item['state']=='needs_review' and item['result']['added']==0 and detail['created']==[]
    assert 'not confirmed' in item['recovery_issue']
    _,manifest=history._manifest(req,item['batch_id'])
    assert len(manifest['planned_created'])==1 and len(saved_rows(req,'vendors'))==1
    with pytest.raises(HTTPException,match='will not be replayed'):po.commit_import(batch,req)
    assert len(saved_rows(req,'vendors'))==1


def test_receipt_intent_must_be_durable_before_destination_write(account,monkeypatch):
    req,_=account;_,batch,_=upload(req);po.preview_import(batch,req)
    def fail(*args,**kwargs):raise OSError('receipt storage unavailable')
    monkeypatch.setattr(history,'_save_manifest',fail)
    with pytest.raises(HTTPException) as error:po.commit_import(batch,req)
    assert error.value.status_code==503 and saved_rows(req,'vendors')==[]


def test_history_reader_cannot_mark_a_running_legacy_import_interrupted(account,monkeypatch):
    req,_=account;_,batch,_=upload(req);po.preview_import(batch,req)
    at_write=threading.Event();release=threading.Event();at_lock=threading.Event();read_status=threading.Event()
    real_write=po._write;real_lock=guard.catalog_lock;real_status=history._read_only_history_status
    target=po._supplier_path(req)
    def paused_write(path,value):
        if path==target:at_write.set();assert release.wait(5)
        real_write(path,value)
    @contextmanager
    def observed_lock(path):
        if threading.current_thread().name.startswith('history-reader'):at_lock.set()
        with real_lock(path):yield
    def observed_status(*args):read_status.set();return real_status(*args)
    monkeypatch.setattr(po,'_write',paused_write)
    monkeypatch.setattr(history,'catalog_lock',observed_lock)
    monkeypatch.setattr(history,'_read_only_history_status',observed_status)
    with ThreadPoolExecutor(max_workers=1) as writer,ThreadPoolExecutor(max_workers=1,thread_name_prefix='history-reader') as reader:
        write=writer.submit(po.commit_import,batch,req)
        try:
            assert at_write.wait(3)
            read=reader.submit(history.list_batches,req)
            assert at_lock.wait(3) and not read_status.is_set()
        finally:release.set()
        result=write.result(timeout=5);items=read.result(timeout=5)['items']
    assert items[0]['state']=='completed' and items[0]['batch_id']==result['batch_id']


def test_actual_http_file_preview_source_token_round_trip(account):
    from fastapi.testclient import TestClient
    req,_=account;app=FastAPI();app.include_router(po.router);app.include_router(history.router)
    for key,value in vars(req.app.state).items():setattr(app.state,key,value)
    @app.middleware('http')
    async def authenticated(request,call_next):
        request.scope['session']={'active_platform':'pds'}
        request.state.auth_user={'id':'http-admin','name':'HTTP Admin'}
        request.state.auth_role='office_admin'
        return await call_next(request)
    with TestClient(app) as client:
        raw=b'Vendor Name,Phone\nHTTP Supplier,555-2222\n'
        staged=client.post('/pds-purchase-orders/import/file-preview',files={'file':('suppliers.csv',raw,'text/csv')})
        assert staged.status_code==200,staged.text
        body={'kind':'vendors','rows':staged.json()['rows'],'source_token':staged.json()['source_token']}
        assert client.post('/pds-purchase-orders/import/preview',json=body).status_code==200
        result=client.post('/pds-purchase-orders/import/commit',json={**body,'confirm_import':True})
        assert result.status_code==200,result.text
        detail=client.get('/pds/import/batches/'+result.json()['batch_id']).json()
        assert detail['source']['filename']=='suppliers.csv' and detail['uploader']['id']=='http-admin'
        assert detail['removal_supported'] and not detail['history_only'] and detail['result']['added']==1


def test_main_import_entry_uses_embedded_review_and_retains_source_token():
    root=Path(__file__).resolve().parents[1];text=(root/'static/app.js').read_text()
    start=text.index('function renderDataUploadView()');end=text.index('function renderSaddlebackView()',start)
    main=text[start:end]
    assert '/pds/import?embedded=1' in main
    assert 'source_token' in main and '/pds-purchase-orders/import/preview' in main
    assert '/pds-purchase-orders/import/commit' in main
    assert 'postMessage' in main and 'location.origin' in main
    # Validate the complete changed entrypoint, not a hand-reimplemented copy.
    node=shutil.which('node')
    if node:
        subprocess.run([node,'-e',"new (require('node:vm').Script)(process.argv[1]);",main],check=True,capture_output=True,text=True)
