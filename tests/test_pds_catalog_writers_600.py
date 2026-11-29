"""Legacy PO/Moses writers participate in the same catalog transaction lock."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import copy
import json
from pathlib import Path
import threading
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from app.routers import data, moses_drafts as moses, pds_purchase_orders as po
from app.services import pds_catalog_guard as guard


@pytest.fixture
def catalog(tmp_path, monkeypatch):
    path=tmp_path/'parts_catalog.json'
    original={'items':[
        {'id':'existing-id','part_number':'KEEP','price':'19.99','supplier_rate':'3.50','custom':{'preserve':True}},
        {'id':'archived-id','part_number':'ARCHIVED','catalog_archived':True,'catalog_archive_batch_id':'batch-old'},
    ],'schema_version':3,'batch_metadata':{'previous':'preserve'},'revision':1}
    guard.atomic_json(path,original)
    monkeypatch.setattr(data,'_parts_path',lambda request:path)
    req=SimpleNamespace(state=SimpleNamespace(auth_user={'id':'office','name':'Office'},auth_role='office_admin'),
        session={'active_platform':'pds'},app=SimpleNamespace(state=SimpleNamespace(data_dir=str(tmp_path),calendar_store=object())))
    return path,original,req


def create(kind,request,number):
    if kind=='po':
        return po.commit_import(po.ImportBatch(kind='parts',rows=[{'SKU':number,'Description':'Manual repair hardware','Cost':'$5.25'}],confirm_import=True),request)
    return moses.moses_create_catalog_part(moses.MosesNewPart(part_number=number,description='Manual repair hardware',price='12.34',confirm_create=True),request)


@pytest.mark.parametrize('kind',['po','moses'])
def test_duplicate_detection_waits_for_shared_catalog_transaction(catalog,monkeypatch,kind):
    path,original,req=catalog
    attempted=threading.Event()
    real_lock=guard.catalog_lock
    @contextmanager
    def observed_lock(target):
        attempted.set()
        with real_lock(target):yield
    monkeypatch.setattr(guard,'catalog_lock',observed_lock)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with real_lock(path):
            future=pool.submit(create,kind,req,'RACE-PART')
            assert attempted.wait(3), 'Writer did not join the shared catalog lock'
            # Simulate a concurrent import/archive committing before this writer.
            latest=copy.deepcopy(original)
            latest['items'].append({'id':'concurrent-id','part_number':'RACE-PART','price':'77.00'})
            latest['items'][0]['catalog_archived']=True
            latest['batch_metadata']['concurrent']='batch-new'
            latest['revision']=2
            guard.atomic_json(path,latest)
        if kind=='po':
            result=future.result(timeout=5)
            assert result['created']==0 and result['skipped']==1
        else:
            with pytest.raises(HTTPException) as err:future.result(timeout=5)
            assert err.value.status_code==409
    assert json.loads(path.read_text())==latest


@pytest.mark.parametrize('first_kind',['po','moses'])
def test_po_and_moses_append_without_losing_each_others_rows(catalog,monkeypatch,first_kind):
    path,original,req=catalog
    first_at_write=threading.Event();release_first=threading.Event()
    second_at_lock=threading.Event();second_read=threading.Event()
    real_lock,real_write,real_read=guard.catalog_lock,guard.atomic_json,Path.read_text
    @contextmanager
    def observed_lock(target):
        if threading.current_thread().name.startswith('second'):second_at_lock.set()
        with real_lock(target):yield
    def paused_write(target,value):
        if Path(target)==path and threading.current_thread().name.startswith('first'):
            first_at_write.set()
            assert release_first.wait(5), 'Timed out releasing first writer'
        return real_write(target,value)
    def observed_read(target,*args,**kwargs):
        if target==path and threading.current_thread().name.startswith('second'):second_read.set()
        return real_read(target,*args,**kwargs)
    monkeypatch.setattr(guard,'catalog_lock',observed_lock)
    monkeypatch.setattr(guard,'atomic_json',paused_write)
    monkeypatch.setattr(Path,'read_text',observed_read)
    second_kind='moses' if first_kind=='po' else 'po'
    with ThreadPoolExecutor(max_workers=1,thread_name_prefix='first') as first_pool, ThreadPoolExecutor(max_workers=1,thread_name_prefix='second') as second_pool:
        first=first_pool.submit(create,first_kind,req,'FIRST')
        try:
            assert first_at_write.wait(3), 'Writer did not use the shared atomic write'
            second=second_pool.submit(create,second_kind,req,'SECOND')
            assert second_at_lock.wait(3)
            assert not second_read.is_set(), 'Second writer read a stale catalog before obtaining its lock'
        finally:
            release_first.set()
        first.result(timeout=5);second.result(timeout=5)
    saved=json.loads(path.read_text())
    assert saved['items'][:2]==original['items']
    assert {row['part_number'] for row in saved['items']}=={'KEEP','ARCHIVED','FIRST','SECOND'}
    assert {key:value for key,value in saved.items() if key!='items'}=={key:value for key,value in original.items() if key!='items'}


@pytest.mark.parametrize('kind',['po','moses'])
def test_atomic_replace_failure_preserves_complete_catalog(catalog,monkeypatch,kind):
    path,_,req=catalog
    before=path.read_bytes();replace=guard.os.replace
    def fail_catalog_replace(source,destination):
        if Path(destination)==path:raise OSError('injected catalog replace failure')
        return replace(source,destination)
    monkeypatch.setattr(guard.os,'replace',fail_catalog_replace)
    if kind=='po':
        with pytest.raises(HTTPException) as error:create(kind,req,'NEW-PART')
        assert error.value.status_code==503  # Durable import receipt requires review.
    else:
        with pytest.raises(OSError,match='injected'):create(kind,req,'NEW-PART')
    assert path.read_bytes()==before
    assert not list(path.parent.glob('.parts_catalog.json.*'))


@pytest.mark.parametrize('kind',['po','moses'])
def test_duplicate_archived_identity_and_authorization_are_preserved(catalog,kind):
    path,_,req=catalog
    before=path.read_bytes()
    if kind=='po':assert create(kind,req,'ARCHIVED')['created']==0
    else:
        with pytest.raises(HTTPException) as err:create(kind,req,'ARCHIVED')
        assert err.value.status_code==409
    req.state.auth_role='tech'
    with pytest.raises(HTTPException) as err:create(kind,req,'UNAUTHORIZED')
    assert err.value.status_code==403
    assert path.read_bytes()==before


def test_vendor_import_keeps_existing_non_catalog_path(catalog,monkeypatch):
    path,_,req=catalog
    before=path.read_bytes()
    real_write=guard.atomic_json
    def no_catalog_write(target,value):
        if Path(target)==path:raise AssertionError('Supplier import must not write the parts catalog')
        return real_write(target,value)
    # The shared lock now also serializes history recovery. Supplier records
    # still use their original destination and must never modify catalog rows.
    monkeypatch.setattr(guard,'atomic_json',no_catalog_write)
    payload=po.ImportBatch(kind='vendors',rows=[{'Vendor Name':'A supplier','Phone':'555-1000'}],confirm_import=True)
    assert po.commit_import(payload,req)['created']==1
    assert po.commit_import(payload,req)['created']==0
    assert path.read_bytes()==before
