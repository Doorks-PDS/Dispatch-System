"""5.97 storefront split: existing PDS inventory and payment protections stay shared."""
import json
import uuid
from app.routers import pds_parts_store as store
from tests.test_pds_parts_store_592 import request,seed


def test_commercial_is_default_residential_opt_in(tmp_path,monkeypatch):
    rows,path=seed(monkeypatch,tmp_path)
    rows.append({'id':'res1','manufacturer':'Schlage','part_number':'F10 ACC 619',
                 'description':'Residential passage lever','item_type':'part','price':'89.00',
                 'category':'Levers & Knobs','store_segment':'residential'})
    rows.append({'id':'both1','manufacturer':'National Hardware','part_number':'N123',
                 'description':'Spring closing hinge','item_type':'part','price':'20.00',
                 'category':'Spring Hinges','store_segment':'both'})
    path.write_text(json.dumps({'items':rows}))
    req=request(tmp_path)
    commercial=store.catalog(req,segment='commercial')
    residential=store.catalog(req,segment='residential')
    assert 'p1' in {p['id'] for p in commercial['items']}
    assert 'res1' not in {p['id'] for p in commercial['items']}
    assert 'res1' in {p['id'] for p in residential['items']}
    assert 'p1' not in {p['id'] for p in residential['items']}
    assert 'both1' in {p['id'] for p in commercial['items']}
    assert 'both1' in {p['id'] for p in residential['items']}
    assert 'Levers & Knobs' in residential['categories']
    assert 'supplier_rate' not in residential['items'][0]
    assert 'stock_on_hand' not in residential['items'][0]
    assert 'core_charge' not in residential['items'][0]


def test_segment_validation(tmp_path,monkeypatch):
    import pytest
    from fastapi import HTTPException
    seed(monkeypatch,tmp_path)
    with pytest.raises(HTTPException) as e:store.catalog(request(tmp_path),segment='invalid')
    assert e.value.status_code==422


def test_new_segments_share_same_ledger(tmp_path,monkeypatch):
    from app.routers import data
    rows,path=seed(monkeypatch,tmp_path)
    rows[0]['store_segment']='both';path.write_text(json.dumps({'items':rows}))
    req=request(tmp_path,role=None)
    payload=store.OrderRequest(lines=[store.Line(id='p1',qty=2)],token=uuid.uuid4(),name='Buyer',email='buyer@example.com')
    result=store.request_order(req,payload)
    assert result['payment_received'] is False
    assert len(store._load(store._orders_path(req)))==1
