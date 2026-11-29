"""5.600 durable parts batches, selective archive/restore and crash recovery.

Every test uses isolated temporary data. No live application is imported or run.
"""
import asyncio
import hashlib
import io
import json
import os
from pathlib import Path
import selectors
import subprocess
import sys

from fastapi import HTTPException, UploadFile
import pytest

from app.routers import data, pds_catalog_import as imp, pds_parts_store as public
from app.services.pds_catalog_guard import catalog_lock
from tests.test_pds_parts_store_592 import request


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv('DOORKS_DATA_DIR',str(tmp_path))
    path=tmp_path/'parts_catalog.json'
    before={'meta':{'retain':'catalog metadata'},'items':[
        {'id':'original-part','manufacturer':'Existing','part_number':'KEEP-1',
         'description':'Existing part','price':'75.00','supplier_rate':'40.00','item_type':'part'}]}
    path.write_text(json.dumps(before))
    monkeypatch.setattr(data,'_parts_path',lambda _:path)
    return request(tmp_path),path,before


def part(number='NEW-1',**extra):
    return {'manufacturer':'Test Hardware','part_number':number,'name':'Verified hardware '+number,
            'category':'Accessories & Hardware','store_segment':'commercial','price':'',
            'supplier_rate':'','starting_quantity':'0','store_inquiry_only':'true',**extra}


def stage(req,rows):
    raw=json.dumps(rows).encode()
    result=asyncio.run(imp.preview(req,UploadFile(file=io.BytesIO(raw),filename='review-parts.json'),'parts'))
    return result,raw


def reviewed(req,staged,selected=None,overrides=None):
    return imp.analyze(req,imp.Analyze(token=staged['token'],mapping=staged['mapping'],selected=selected,overrides=overrides or {}))


def commit(req,staged,selected=None,overrides=None):
    checked=reviewed(req,staged,selected,overrides)
    payload=imp.Commit(token=staged['token'],mapping=staged['mapping'],selected=selected,
                       overrides=overrides or {},review_token=checked['review_token'],confirm=True)
    return imp.commit(req,payload),payload


def imported(isolated,rows=None):
    req,path,before=isolated
    staged,raw=stage(req,rows or [part()])
    result,payload=commit(req,staged)
    return req,path,before,staged,raw,result,payload


def removal_preview(req,batch_id):
    detail=imp.batch_detail(req,batch_id)
    return imp.undo_preview(req,batch_id,imp.BatchReview(review_token=detail['review_token']))


def action(req,batch_id,kind):
    preview=removal_preview(req,batch_id) if kind=='undo' else imp.restore_preview(req,batch_id)
    payload=imp.BatchConfirm(preview_token=preview['preview_token'],confirm=True,confirmation_text=preview.get('confirmation_text',''))
    result=imp.undo_batch(req,batch_id,payload) if kind=='undo' else imp.restore_batch(req,batch_id,payload)
    return preview,result,payload


def test_review_then_durable_insert_only_batch_preserves_existing_and_metadata(isolated):
    rows=[part('KEEP-1',manufacturer='Existing',price='999'),part('NEW-1',price_source_url='https://example.com/model',
          price_kind='manufacturer_list',price_unit='FT.',price_source_date='2026-11-29',
          ship_profile='quote_only',ship_profile_basis='Long cut length',verification_status='exact_model_verified')]
    req,path,before,staged,raw,result,payload=imported(isolated,rows)
    assert result['added']==1 and result['skipped_existing']==1
    saved=json.loads(path.read_text())
    assert saved['meta']==before['meta'] and saved['items'][0]==before['items'][0]
    new=saved['items'][1]
    assert new['price_unit']=='foot' and new['price_source_url']=='https://example.com/model'
    assert new['starting_quantity']==new['opening_quantity']==0
    folder=Path(req.app.state.data_dir)/'pds_import_batches'/result['batch_id']
    manifest=json.loads((folder/'manifest.json').read_text())
    assert manifest['source']['filename']=='review-parts.json'
    assert manifest['source']['sha256']==hashlib.sha256(raw).hexdigest()
    assert (folder/'source.upload').read_bytes()==raw
    assert json.loads((folder/'before-import.json').read_text())==before
    assert manifest['created'][0]['id']==new['id'] and len(manifest['created'])==1
    assert imp.commit(req,payload)=={'duplicate':True,**result}
    assert len(imp.list_batches(req)['items'])==1


def test_all_rows_reviewable_and_explicit_selection_only(isolated):
    req,path,_=isolated
    staged,_=stage(req,[part('MODEL-'+str(i)) for i in range(151)])
    assert len(staged['rows'])==151
    result,_=commit(req,staged,selected=[2,149])
    assert result['selected']==result['added']==2
    assert {row['part_number'] for row in json.loads(path.read_text())['items']}=={'KEEP-1','MODEL-2','MODEL-149'}


def test_empty_selection_never_means_import_all(isolated):
    req,path,_=isolated;staged,_=stage(req,[part()]);before=path.read_bytes()
    checked=reviewed(req,staged,selected=[])
    assert checked['selected_total']==0
    with pytest.raises(HTTPException) as err:
        imp.commit(req,imp.Commit(token=staged['token'],mapping=staged['mapping'],selected=[],confirm=True,review_token=checked['review_token']))
    assert err.value.status_code==422 and path.read_bytes()==before


def test_commit_requires_current_review_and_changed_selection_is_rejected(isolated):
    req,path,_=isolated;staged,_=stage(req,[part('NEW-1'),part('NEW-2')]);before=path.read_bytes()
    payload=imp.Commit(token=staged['token'],mapping=staged['mapping'],confirm=True)
    with pytest.raises(HTTPException,match='Check Matches'):imp.commit(req,payload)
    checked=reviewed(req,staged,selected=[0])
    with pytest.raises(HTTPException,match='Check Matches'):
        imp.commit(req,imp.Commit(token=staged['token'],mapping=staged['mapping'],selected=[1],confirm=True,review_token=checked['review_token']))
    assert path.read_bytes()==before


def test_archives_only_created_rows_and_restore_reuses_original_ids(isolated):
    req,path,before,staged,raw,result,payload=imported(isolated,[part('NEW-1'),part('KEEP-1',manufacturer='Existing')])
    active=json.loads(path.read_text());created=active['items'][1]
    preview,undone,undo_payload=action(req,result['batch_id'],'undo')
    assert preview['counts']['eligible']==undone['archived']==1
    archived=json.loads(path.read_text())
    assert len(archived['items'])==2 and archived['items'][0]==before['items'][0]
    assert archived['items'][1]['id']==created['id'] and archived['items'][1]['catalog_archived'] is True
    assert public.catalog(req)['matching']==1
    assert data.list_parts(req)['items'][0]['id']=='original-part'
    assert len(data.list_parts(req)['items'])==1
    assert imp.undo_batch(req,result['batch_id'],undo_payload)=={'duplicate':True,**undone}
    _,restored,restore_payload=action(req,result['batch_id'],'restore')
    assert restored['restored']==1 and json.loads(path.read_text())==active
    assert public.catalog(req)['matching']==2
    assert imp.restore_batch(req,result['batch_id'],restore_payload)=={'duplicate':True,**restored}


def test_restage_recognizes_archived_existing_without_duplicate(isolated):
    req,path,_,_,_,result,_=imported(isolated)
    action(req,result['batch_id'],'undo');before=path.read_bytes()
    staged=imp.restage_batch(req,result['batch_id'])
    checked=reviewed(req,staged)
    assert checked['counts']=={'new':0,'existing':1,'duplicate_in_upload':0,'invalid':0}
    assert checked['rows'][0]['existing_archived'] is True
    repeated,_=commit(req,staged)
    assert repeated['added']==0 and repeated['skipped_existing']==1
    assert path.read_bytes()==before


@pytest.mark.parametrize('filename,document',[
    ('pds_parts_stock_events.json',lambda row:[{'part_id':row['id'],'delta':0}]),
    ('pds_van_stock.json',lambda row:{'template':{},'vans':{'tech':{'items':{row['id']:0}}},'events':[]}),
    ('business_workspaces/pds/parts_store/orders.json',lambda row:[{'lines':[{'id':row['id']}]}]),
    ('calendar_jobs.json',lambda row:{'items':[{'parts':[{'part_id':row['id']}]}]}),
    ('business_workspaces/pds/supplier_quotes/requests.json',lambda row:[{'line_items':[{'part_number':row['part_number']}]}]),
    ('business_workspaces/pds/purchase_orders.json',lambda row:[{'line_items':[{'description':'Install '+row['part_number']+' latch'}]}]),
    ('invoices.json',lambda row:{'items':[{'lines':[{'sku':row['part_number']}]}]}),
])
def test_inventory_and_operational_references_protect_used_parts(isolated,filename,document):
    req,path,_,_,_,result,_=imported(isolated,[part('NEW-REF'),part('NEW-FREE')])
    rows=json.loads(path.read_text())['items'];used=rows[1]
    reference=Path(req.app.state.data_dir)/filename;reference.parent.mkdir(parents=True,exist_ok=True)
    reference.write_text(json.dumps(document(used)))
    preview,undone,_=action(req,result['batch_id'],'undo')
    states={r['part_number']:r for r in preview['rows']}
    assert states['NEW-REF']['state']=='protected' and 'Referenced in' in states['NEW-REF']['reasons'][0]
    assert undone['archived']==1 and undone['protected']==1
    saved={r['part_number']:r for r in json.loads(path.read_text())['items']}
    assert 'catalog_archived' not in saved['NEW-REF'] and saved['NEW-FREE']['catalog_archived'] is True


def test_modified_missing_and_corrupt_reference_protect_rows(isolated):
    req,path,_,_,_,result,_=imported(isolated,[part('NEW-EDIT'),part('NEW-MISSING'),part('NEW-FREE')])
    current=json.loads(path.read_text());current['items'][1]['price']='12.00';del current['items'][2];path.write_text(json.dumps(current))
    preview=removal_preview(req,result['batch_id'])
    assert preview['counts']['protected']==1 and preview['counts']['missing']==1 and preview['counts']['eligible']==1
    (Path(req.app.state.data_dir)/'invoices.json').write_text('{broken')
    preview=removal_preview(req,result['batch_id'])
    assert preview['counts']['eligible']==0 and preview['counts']['protected']==2
    before=path.read_bytes()
    with pytest.raises(HTTPException,match='No eligible'):
        imp.undo_batch(req,result['batch_id'],imp.BatchConfirm(preview_token=preview['preview_token'],confirm=True,confirmation_text=preview.get('confirmation_text','')))
    assert path.read_bytes()==before


def test_invalid_ledger_shape_is_not_mistaken_for_no_stock_usage(isolated):
    req,path,_,_,_,result,_=imported(isolated)
    (Path(req.app.state.data_dir)/'pds_parts_stock_events.json').write_text('{"broken":"ledger shape"}')
    preview=removal_preview(req,result['batch_id'])
    assert preview['counts']['eligible']==0 and preview['counts']['protected']==1


@pytest.mark.parametrize('change',['edit','reference'])
def test_undo_rechecks_changes_after_preview(isolated,change):
    req,path,_,_,_,result,_=imported(isolated);preview=removal_preview(req,result['batch_id'])
    current=json.loads(path.read_text());row=current['items'][1]
    if change=='edit':row['description']='Edited after review';path.write_text(json.dumps(current))
    else:(Path(req.app.state.data_dir)/'orders.json').write_text(json.dumps([{'part_id':row['id']}]))
    before=path.read_bytes()
    with pytest.raises(HTTPException,match='changed after preview'):
        imp.undo_batch(req,result['batch_id'],imp.BatchConfirm(preview_token=preview['preview_token'],confirm=True,confirmation_text=preview.get('confirmation_text','')))
    assert path.read_bytes()==before


def test_changed_archive_is_protected_from_restore(isolated):
    req,path,_,_,_,result,_=imported(isolated);action(req,result['batch_id'],'undo')
    current=json.loads(path.read_text());current['items'][1]['notes']='Edited archive';path.write_text(json.dumps(current))
    checked=imp.restore_preview(req,result['batch_id'])
    assert checked['counts']['protected']==1 and checked['counts']['eligible']==0


def test_legacy_csv_part_number_and_free_text_ids_protect_references(isolated):
    req,path,_,_,_,result,_=imported(isolated,[part('CSV-PART'),part('NOTE-PART')])
    rows=json.loads(path.read_text())['items']
    root=Path(req.app.state.data_dir)
    (root/'invoice_lines.csv').write_text('Part Number,Quantity\nCSV-PART,1\n')
    (root/'jobs.json').write_text(json.dumps([{'notes':'Previously installed part '+rows[2]['id']+' on this job'}]))
    checked=removal_preview(req,result['batch_id'])
    assert checked['counts']['protected']==2 and checked['counts']['eligible']==0


def test_missing_original_upload_requires_upload_again_without_catalog_write(isolated):
    req,path,_=isolated;staged,_=stage(req,[part()]);checked=reviewed(req,staged);before=path.read_bytes()
    (Path(req.app.state.data_dir)/'pds_import_staging'/(staged['token']+'.upload')).unlink()
    with pytest.raises(HTTPException,match='upload the source file again'):
        imp.commit(req,imp.Commit(token=staged['token'],mapping=staged['mapping'],confirm=True,review_token=checked['review_token']))
    assert path.read_bytes()==before


@pytest.mark.parametrize('damage',['missing_manifest','tampered_manifest','missing_backup'])
def test_missing_or_damaged_proof_never_archives_anything(isolated,damage):
    req,path,_,_,_,result,_=imported(isolated);before=path.read_bytes()
    folder=Path(req.app.state.data_dir)/'pds_import_batches'/result['batch_id']
    if damage=='missing_manifest':(folder/'manifest.json').unlink()
    elif damage=='missing_backup':(folder/'before-import.json').unlink()
    else:
        manifest=json.loads((folder/'manifest.json').read_text());manifest['created'][0]['id']='original-part'
        (folder/'manifest.json').write_text(json.dumps(manifest))
    with pytest.raises(HTTPException):removal_preview(req,result['batch_id'])
    assert path.read_bytes()==before


def test_crash_after_catalog_write_recovers_without_duplicate(isolated,monkeypatch):
    req,path,_=isolated;staged,_=stage(req,[part()]);checked=reviewed(req,staged)
    payload=imp.Commit(token=staged['token'],mapping=staged['mapping'],review_token=checked['review_token'],confirm=True)
    real_write=imp._write;crashed=False
    def crash(target,value):
        nonlocal crashed
        real_write(target,value)
        if Path(target)==path and not crashed:crashed=True;raise OSError('simulated crash after durable replace')
    monkeypatch.setattr(imp,'_write',crash)
    with pytest.raises(HTTPException) as error:imp.commit(req,payload)
    assert error.value.status_code==503
    saved=path.read_bytes();recovered=imp.commit(req,payload)
    assert recovered['recovered'] and recovered['added']==1 and path.read_bytes()==saved
    assert removal_preview(req,recovered['batch_id'])['counts']['eligible']==1


def test_crash_before_catalog_write_requires_new_review(isolated,monkeypatch):
    req,path,_=isolated;staged,_=stage(req,[part()]);checked=reviewed(req,staged);before=path.read_bytes()
    payload=imp.Commit(token=staged['token'],mapping=staged['mapping'],review_token=checked['review_token'],confirm=True)
    real_write=imp._write
    def crash(target,value):
        if Path(target)==path:raise OSError('simulated crash before catalog replace')
        real_write(target,value)
    monkeypatch.setattr(imp,'_write',crash)
    with pytest.raises(HTTPException):imp.commit(req,payload)
    monkeypatch.setattr(imp,'_write',real_write)
    with pytest.raises(HTTPException,match='made no catalog change'):imp.commit(req,payload)
    assert path.read_bytes()==before
    result,_=commit(req,staged)
    assert result['added']==1


@pytest.mark.parametrize('kind',['undo','restore'])
def test_archive_or_restore_crash_after_write_is_recovered(isolated,monkeypatch,kind):
    req,path,_,_,_,result,_=imported(isolated)
    if kind=='restore':action(req,result['batch_id'],'undo')
    preview=removal_preview(req,result['batch_id']) if kind=='undo' else imp.restore_preview(req,result['batch_id'])
    payload=imp.BatchConfirm(preview_token=preview['preview_token'],confirm=True,confirmation_text=preview.get('confirmation_text',''))
    function=imp.undo_batch if kind=='undo' else imp.restore_batch
    real_write=imp._write;crashed=False
    def crash(target,value):
        nonlocal crashed
        real_write(target,value)
        if Path(target)==path and not crashed:crashed=True;raise OSError('simulated crash after archive/restore')
    monkeypatch.setattr(imp,'_write',crash)
    with pytest.raises(HTTPException):function(req,result['batch_id'],payload)
    before=path.read_bytes();recovered=function(req,result['batch_id'],payload)
    assert recovered['duplicate'] and path.read_bytes()==before
    assert recovered['archived' if kind=='undo' else 'restored']==1


@pytest.mark.parametrize('role,platform,status',[(None,'pds',401),('office','pds',403),('tech','pds',403),('office_admin','sdc',403)])
def test_batch_admin_authorization_is_role_and_platform_bound(isolated,role,platform,status):
    req,path,_,_,_,result,_=imported(isolated);bad=request(Path(req.app.state.data_dir),role,platform);before=path.read_bytes()
    for call in (lambda:imp.list_batches(bad),lambda:imp.batch_detail(bad,result['batch_id']),
                 lambda:imp.undo_preview(bad,result['batch_id']),lambda:imp.restore_preview(bad,result['batch_id']),
                 lambda:imp.restage_batch(bad,result['batch_id'])):
        with pytest.raises(HTTPException) as error:call()
        assert error.value.status_code==status
    assert path.read_bytes()==before


def test_private_pricing_metadata_stays_out_of_public_endpoint(isolated):
    rows=[part('MLRK1-VD',manufacturer='Command Access',price='631.00',supplier_rate='315.00',
               list_price_reference='631.00',price_basis='user_provided',price_unit='EA.',
               price_source_url='https://example.com/private-evidence',price_source_date='2026-11-29',
               notes='Internal supplier cost 315',ship_profile='power_hardware')]
    req,path,_,_,_,result,_=imported(isolated,rows)
    saved=json.loads(path.read_text())['items'][1]
    assert saved['supplier_rate']=='315.00' and saved['list_price_reference']=='631.00'
    visible=next(row for row in public.catalog(request(Path(req.app.state.data_dir),None))['items'] if row['part_number']=='MLRK1-VD')
    assert visible['price_unit']=='each'
    for field in ('supplier_rate','price_source_url','price_source_date','price_kind','notes','list_price_reference'):
        assert field not in visible


@pytest.mark.parametrize('field,value',[('price_unit','meter?'),('ship_profile','hardwrae_small'),('price_source_url','http://unsafe.example')])
def test_invalid_new_metadata_is_reviewable_and_cannot_commit(isolated,field,value):
    req,path,_=isolated;staged,_=stage(req,[part(**{field:value})]);before=path.read_bytes()
    checked=reviewed(req,staged)
    assert checked['counts']['invalid']==1
    result=imp.commit(req,imp.Commit(token=staged['token'],mapping=staged['mapping'],confirm=True,review_token=checked['review_token']))
    assert result['ready'] is False and path.read_bytes()==before


def test_real_http_upload_selection_archive_restore_and_restage(isolated):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    req,path,_=isolated
    app=FastAPI();app.state.data_dir=str(path.parent)
    app.state.project_root=str(Path(imp.__file__).resolve().parents[2])
    @app.middleware('http')
    async def identity(request,call_next):
        signed=request.headers.get('x-test-admin')=='yes'
        request.state.auth_user={'id':'http-admin'} if signed else None
        request.state.auth_role='office_admin' if signed else None
        request.scope['session']={'active_platform':request.headers.get('x-test-platform','pds')}
        return await call_next(request)
    app.include_router(imp.router);app.include_router(public.router)
    admin={'x-test-admin':'yes'}
    with TestClient(app) as client:
        assert client.get('/pds/import/batches').status_code==401
        assert client.get('/pds/import/batches',headers={**admin,'x-test-platform':'sdc'}).status_code==403
        page=client.get('/pds/import',headers=admin)
        assert page.status_code==200 and 'Import history' in page.text and 'Remove upload' in page.text and 'localStorage' not in page.text
        blob=json.dumps([part('HTTP-'+str(i)) for i in range(215)]).encode()
        response=client.post('/pds/import/preview',headers=admin,files={'file':('http-parts.json',blob,'application/json')})
        assert response.status_code==200
        staged=response.json();assert staged['total']==len(staged['rows'])==215
        body={'token':staged['token'],'mapping':staged['mapping'],'selected':[149]}
        checked=client.post('/pds/import/analyze',headers=admin,json=body).json()
        assert checked['selected_counts']['new']==1 and checked['counts']['new']==215
        result=client.post('/pds/import/commit',headers=admin,json={**body,'review_token':checked['review_token'],'confirm':True}).json()
        assert result['added']==1
        created=json.loads(path.read_text())['items'][1];part_id=created['id']
        batch='/pds/import/batches/'+result['batch_id']
        assert client.post(batch+'/undo-preview').status_code==401
        assert client.post(batch+'/undo-preview',headers=admin).status_code==409
        detail=client.get(batch,headers=admin).json()
        preview=client.post(batch+'/undo-preview',headers=admin,json={'review_token':detail['review_token']}).json()
        assert client.post(batch+'/undo',headers=admin,json={'preview_token':preview['preview_token'],'confirm':True}).status_code==422
        assert client.post(batch+'/undo',headers=admin,json={'preview_token':preview['preview_token'],'confirm':True,'confirmation_text':'REMOVE WRONG'}).status_code==422
        undone=client.post(batch+'/undo',headers=admin,json={'preview_token':preview['preview_token'],'confirm':True,'confirmation_text':preview['confirmation_text']}).json()
        assert undone['archived']==1
        assert client.get('/pds-parts/api/catalog').json()['matching']==1
        preview=client.post(batch+'/restore-preview',headers=admin).json()
        restored=client.post(batch+'/restore',headers=admin,json={'preview_token':preview['preview_token'],'confirm':True}).json()
        assert restored['restored']==1 and json.loads(path.read_text())['items'][1]['id']==part_id
        assert client.get('/pds-parts/api/catalog').json()['matching']==2
        source=client.post(batch+'/restage',headers=admin).json()
        checked=client.post('/pds/import/analyze',headers=admin,json={'token':source['token'],'mapping':source['mapping']}).json()
        assert checked['counts']=={'new':214,'existing':1,'duplicate_in_upload':0,'invalid':0}


def test_upload_history_snapshots_authenticated_identity_and_source(isolated):
    req,path,_=isolated
    req.state.auth_user={'id':'admin1','name':'Jason Example','email':'jason@example.test',
                         'username':'jason','password_hash':'must-not-be-copied'}
    staged,raw=stage(req,[part()])
    # A later profile rename must not rewrite the original uploader snapshot.
    req.state.auth_user={'id':'admin1','name':'Renamed Admin','email':'new@example.test'}
    result,_=commit(req,staged)
    history=imp.list_batches(req)['items'][0]
    assert history['kind']=='parts' and history['removal_supported'] and history['can_undo']
    assert history['uploader']=={'id':'admin1','display_name':'Jason Example','email':'jason@example.test'}
    assert history['uploaded_at'] and history['created_at']
    assert history['source']=={'filename':'review-parts.json','sha256':hashlib.sha256(raw).hexdigest(),'bytes':len(raw),'rows':1}
    assert history['result']['selected']==history['result']['added']==1
    assert history['result']['skipped_existing']==0
    detail=imp.batch_detail(req,result['batch_id'])
    assert detail['review_token'] and 'password_hash' not in json.dumps(detail)


def test_legacy_history_identity_is_not_invented_from_current_viewer(isolated):
    req,_,_,_,_,result,_=imported(isolated)
    manifest_path,manifest=imp._manifest(req,result['batch_id'])
    manifest.pop('uploader');manifest.pop('uploaded_at');imp._save_manifest(manifest_path,manifest)
    req.state.auth_user={'id':'different-admin','name':'Other Viewer','email':'viewer@example.test'}
    history=imp.list_batches(req)['items'][0]
    assert history['uploader']=={'id':'admin1','display_name':'','email':''}
    assert history['uploaded_at']==''


def test_legacy_history_only_marker_blocks_even_valid_parts_provenance(isolated):
    req,path,_,_,_,result,_=imported(isolated);batch=result['batch_id']
    manifest_path,manifest=imp._manifest(req,batch)
    manifest['history_only']=True;imp._save_manifest(manifest_path,manifest)
    before=path.read_bytes()
    history=imp.list_batches(req)['items'][0];detail=imp.batch_detail(req,batch)
    assert history['kind']=='parts' and history['history_only'] and detail['review_token']==''
    assert not any(history[field] for field in ('removal_supported','can_undo','can_restore','can_restage'))
    assert detail['created'][0]['state']=='recorded'
    for call in (lambda:imp.undo_preview(req,batch,imp.BatchReview(review_token='a'*32)),
                 lambda:imp.restore_preview(req,batch),lambda:imp.restage_batch(req,batch),
                 lambda:imp.undo_batch(req,batch,imp.BatchConfirm(preview_token='b'*32,confirm=True,confirmation_text='REMOVE '+batch[:8])),
                 lambda:imp.restore_batch(req,batch,imp.BatchConfirm(preview_token='b'*32,confirm=True))):
        with pytest.raises(HTTPException,match='history only'):call()
    assert path.read_bytes()==before


def test_removal_requires_detail_then_preview_then_exact_typed_confirmation(isolated):
    req,path,_,_,_,result,_=imported(isolated);batch=result['batch_id'];before=path.read_bytes()
    with pytest.raises(HTTPException,match='Step 1'):
        imp.undo_preview(req,batch)
    with pytest.raises(HTTPException,match='Step 1'):
        imp.undo_preview(req,batch,imp.BatchReview(review_token='0'*32))
    detail=imp.batch_detail(req,batch)
    preview=imp.undo_preview(req,batch,imp.BatchReview(review_token=detail['review_token']))
    assert preview['confirmation_text']=='REMOVE '+batch[:8]
    # Step 1's token is single-use; it cannot start a second removal preview.
    with pytest.raises(HTTPException,match='Step 1'):
        imp.undo_preview(req,batch,imp.BatchReview(review_token=detail['review_token']))
    for typed in ('','REMOVE','REMOVE 00000000',preview['confirmation_text'].lower(),preview['confirmation_text']+' '):
        with pytest.raises(HTTPException) as error:
            imp.undo_batch(req,batch,imp.BatchConfirm(preview_token=preview['preview_token'],confirm=True,confirmation_text=typed))
        assert error.value.status_code==422 and path.read_bytes()==before
    with pytest.raises(HTTPException,match='Explicit'):
        imp.undo_batch(req,batch,imp.BatchConfirm(preview_token=preview['preview_token'],confirmation_text=preview['confirmation_text']))
    with pytest.raises(HTTPException,match='Preview'):
        imp.undo_batch(req,batch,imp.BatchConfirm(preview_token='f'*32,confirm=True,confirmation_text=preview['confirmation_text']))
    assert path.read_bytes()==before
    done=imp.undo_batch(req,batch,imp.BatchConfirm(preview_token=preview['preview_token'],confirm=True,confirmation_text=preview['confirmation_text']))
    assert done['archived']==1


def test_detail_and_removal_tokens_are_owner_and_batch_bound(isolated):
    req,path,_,_,_,first,_=imported(isolated)
    staged,_=stage(req,[part('SECOND')]);second,_=commit(req,staged)
    detail=imp.batch_detail(req,first['batch_id']);before=path.read_bytes()
    with pytest.raises(HTTPException,match='Step 1'):
        imp.undo_preview(req,second['batch_id'],imp.BatchReview(review_token=detail['review_token']))
    other=request(Path(req.app.state.data_dir));other.state.auth_user={'id':'other-admin'}
    with pytest.raises(HTTPException,match='Step 1'):
        imp.undo_preview(other,first['batch_id'],imp.BatchReview(review_token=detail['review_token']))
    preview=imp.undo_preview(req,first['batch_id'],imp.BatchReview(review_token=detail['review_token']))
    payload=imp.BatchConfirm(preview_token=preview['preview_token'],confirm=True,confirmation_text=preview['confirmation_text'])
    with pytest.raises(HTTPException,match='Preview'):
        imp.undo_batch(other,first['batch_id'],payload)
    assert path.read_bytes()==before
    imp.undo_batch(req,first['batch_id'],payload);after=path.read_bytes()
    with pytest.raises(HTTPException) as error:
        imp.undo_batch(other,first['batch_id'],payload)
    assert error.value.status_code==403 and path.read_bytes()==after


def test_expired_detail_review_requires_reopening_history(isolated,monkeypatch):
    req,path,_,_,_,result,_=imported(isolated)
    detail=imp.batch_detail(req,result['batch_id']);before=path.read_bytes()
    later=imp.time.time()+imp.DETAIL_REVIEW_SECONDS+1
    monkeypatch.setattr(imp.time,'time',lambda:later)
    with pytest.raises(HTTPException,match='Step 1'):
        imp.undo_preview(req,result['batch_id'],imp.BatchReview(review_token=detail['review_token']))
    assert path.read_bytes()==before


def test_removal_and_restore_record_authenticated_actor_snapshots(isolated):
    req,_,_,_,_,result,_=imported(isolated)
    req.state.auth_user={'id':'removing-admin','name':'Removal Admin','email':'remove@example.test'}
    action(req,result['batch_id'],'undo')
    req.state.auth_user={'id':'restoring-admin','name':'Restore Admin','email':'restore@example.test'}
    action(req,result['batch_id'],'restore')
    detail=imp.batch_detail(req,result['batch_id'])
    actions={op['action']:op for op in detail['operations']}
    assert actions['undo']['actor']=={'id':'removing-admin','display_name':'Removal Admin','email':'remove@example.test'}
    assert actions['restore']['actor']=={'id':'restoring-admin','display_name':'Restore Admin','email':'restore@example.test'}
    assert actions['undo']['confirmation_text']=='REMOVE '+result['batch_id'][:8]
    assert detail['uploader']['id']=='admin1'


def stage_customers(req,rows):
    raw=json.dumps(rows).encode()
    staged=asyncio.run(imp.preview(req,UploadFile(file=io.BytesIO(raw),filename='customer-upload.json'),'customers'))
    return staged,raw


def customer_store(req):
    from app.services.crm_store import CRMStore
    req.app.state.crm_store=CRMStore(Path(req.app.state.project_root))
    return req.app.state.crm_store


def test_customer_upload_has_durable_history_but_no_batch_removal(isolated):
    req,path,_=isolated;store=customer_store(req)
    original=store.create_customer({'company_name':'Existing Company','email':'old@example.test','notes':'Keep local notes'})
    before_parts=path.read_bytes()
    req.state.auth_user={'id':'admin1','name':'Upload Admin','email':'upload@example.test'}
    staged,raw=stage_customers(req,[{'company_name':'Existing Company','email':'old@example.test','notes':'Do not overwrite'},
                                    {'company_name':'New Company','email':'new@example.test'}])
    result,payload=commit(req,staged)
    assert result['kind']=='customers' and result['added']==1 and result['skipped_existing']==1 and result['selected']==2
    batch=result['batch_id'];detail=imp.batch_detail(req,batch)
    assert detail['uploader']=={'id':'admin1','display_name':'Upload Admin','email':'upload@example.test'}
    assert detail['kind']=='customers' and detail['uploaded_at'] and detail['review_token']==''
    assert not any(detail[k] for k in ('removal_supported','can_undo','can_restore','can_restage'))
    assert detail['removal_note'].startswith('History only.')
    assert detail['created'][0]['company_name']=='New Company'
    folder=Path(req.app.state.data_dir)/'pds_import_batches'/batch
    assert (folder/'source.upload').read_bytes()==raw
    assert json.loads((folder/'before-import.json').read_text())=={'items':[original]}
    assert next(row for row in store.list_customers() if row['id']==original['id'])==original
    assert imp.commit(req,payload)=={'duplicate':True,**result}
    for call in (lambda:imp.undo_preview(req,batch,imp.BatchReview(review_token='a'*32)),
                 lambda:imp.restore_preview(req,batch),lambda:imp.restage_batch(req,batch),
                 lambda:imp.undo_batch(req,batch,imp.BatchConfirm(preview_token='b'*32,confirm=True,confirmation_text='REMOVE '+batch[:8])),
                 lambda:imp.restore_batch(req,batch,imp.BatchConfirm(preview_token='b'*32,confirm=True))):
        with pytest.raises(HTTPException,match='history only'):call()
    assert len(store.list_customers())==2 and path.read_bytes()==before_parts
    assert imp.list_batches(req)['items'][0]['kind']=='customers'


def test_interrupted_customer_upload_records_uncertainty_and_never_replays(isolated,monkeypatch):
    req,path,_=isolated;store=customer_store(req);before_parts=path.read_bytes()
    staged,_=stage_customers(req,[{'company_name':'First Company'},{'company_name':'Second Company'}])
    checked=reviewed(req,staged)
    payload=imp.Commit(token=staged['token'],mapping=staged['mapping'],review_token=checked['review_token'],confirm=True)
    real=store.create_customer
    def fail_after_second_write(value):
        created=real(value)
        if value['company_name']=='Second Company':raise OSError('Interrupted after CRM write, before returned ID')
        return created
    monkeypatch.setattr(store,'create_customer',fail_after_second_write)
    with pytest.raises(HTTPException) as error:imp.commit(req,payload)
    assert error.value.status_code==503
    history=imp.list_batches(req)['items'][0]
    assert history['kind']=='customers' and history['state']=='needs_review'
    assert history['result']['added']==1 and history['result']['selected']==2
    assert 'confirmed additions' in history['recovery_issue']
    assert len(store.list_customers())==2
    with pytest.raises(HTTPException):imp.commit(req,payload)
    assert len(store.list_customers())==2 and path.read_bytes()==before_parts


def test_shared_lock_serializes_another_worker_using_real_part_crud(isolated):
    req,path,_=isolated
    repo=Path(data.__file__).resolve().parents[2]
    script="""import os,sys
from pathlib import Path
from app.routers import data
from tests.test_pds_parts_store_592 import request
root=Path(sys.argv[1]);os.environ['DOORKS_DATA_DIR']=str(root)
print('attempt',flush=True)
data.create_part(request(root),data.PartPayload(manufacturer='Worker',part_number='LOCK-TEST',description='Concurrent writer'))
print('complete',flush=True)
"""
    inherited_pythonpath=os.environ.get('PYTHONPATH','')
    env={**os.environ,'PYTHONPATH':str(repo)+(os.pathsep+inherited_pythonpath if inherited_pythonpath else '')}
    # Keep the parent's working directory so inherited relative entries retain
    # their meaning; the repository itself is already prepended absolutely.
    proc=None
    def child_failure(reason):
        if proc.poll() is None:proc.kill()
        stdout,stderr=proc.communicate(timeout=5)
        pytest.fail(f'{reason}; child exit={proc.returncode}; stdout={stdout!r}; stderr={stderr!r}')
    try:
        with catalog_lock(path):
            with catalog_lock(path):  # Reentrant in the same thread.
                proc=subprocess.Popen([sys.executable,'-c',script,str(path.parent)],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,env=env)
                with selectors.DefaultSelector() as ready:
                    ready.register(proc.stdout,selectors.EVENT_READ)
                    if not ready.select(timeout=20):child_failure('Writer subprocess did not reach its lock attempt')
                marker=proc.stdout.readline().strip()
                if marker!='attempt':child_failure(f'Writer subprocess failed before lock attempt; first output={marker!r}')
                with pytest.raises(subprocess.TimeoutExpired):proc.communicate(timeout=.3)
                assert len(json.loads(path.read_text())['items'])==1
        try:stdout,stderr=proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:child_failure('Writer subprocess did not complete after the catalog lock was released')
        assert proc.returncode==0,f'Writer subprocess exit={proc.returncode}; stdout={stdout!r}; stderr={stderr!r}'
        assert 'complete' in stdout,f'Writer completion marker missing; stdout={stdout!r}; stderr={stderr!r}'
        assert {r['part_number'] for r in json.loads(path.read_text())['items']}=={'KEEP-1','LOCK-TEST'}
    finally:
        if proc is not None:
            if proc.poll() is None:proc.kill()
            proc.communicate(timeout=5)
