"""Moses 5.96: PDS ground-shipping estimation, staff rate cards, and review gates."""
from __future__ import annotations
import json
import uuid
from pathlib import Path
from types import SimpleNamespace
import pytest
from fastapi import HTTPException
from app.routers import data as pds_data
from app.routers import pds_parts_store as store


def request(tmp, role='office_admin', platform='pds'):
    return SimpleNamespace(state=SimpleNamespace(auth_role=role, auth_user={'id':'office'} if role else None),
      session={'active_platform':platform},app=SimpleNamespace(state=SimpleNamespace(data_dir=str(tmp),project_root=str(tmp))))


def parts(tmp, monkeypatch):
    path=tmp/'parts_catalog.json'
    row={'id':'regular','part_number':'EP-1','manufacturer':'PDS','description':'Commercial door endplate',
      'price':'24.00','supplier_rate':'3.00','ship_weight_lb':'1.20','ship_length_in':'8',
      'ship_width_in':'6','ship_height_in':'4','item_type':'part'}
    rows=[row,{'id':'unmeasured','part_number':'NO-WEIGHT','description':'Manual door hinge','price':'17.00'},
       {'id':'unknown','part_number':'CUSTOM','description':'Custom fabricated item','price':'17.00'},
       {'id':'motor','part_number':'AUTO MOTOR','description':'Automatic door motor','price':'125.00',
        'ship_weight_lb':'3','ship_length_in':'12','ship_width_in':'8','ship_height_in':'8'}]
    path.write_text(json.dumps({'items':rows}))
    monkeypatch.setattr(pds_data,'_parts_path',lambda _:path)
    return rows,path


def cart(part='regular',qty=1,zip='92025'):
    return store.Cart(lines=[store.Line(id=part,qty=qty)],token=uuid.uuid4(),name='Buyer',email='buyer@example.com',postal_code=zip)


def test_region_quantity_and_weight(tmp_path,monkeypatch):
    parts(tmp_path,monkeypatch);monkeypatch.delenv('PDS_PARTS_STORE_LEGACY_SANDBOX_SHIPPING',raising=False)
    r=request(tmp_path,role=None)
    near=store.cart_quote(r,cart(zip='92025'))
    two=store.cart_quote(r,cart(qty=2,zip='92025'))
    east=store.cart_quote(r,cart(zip='10001'))
    assert near['shipping_cents'] is not None
    assert near['shipping_estimate']['origin_zip']=='92025'
    assert near['shipping_estimate']['billable_weight_lb']==2
    assert two['shipping_estimate']['package_count']==2
    assert two['shipping_estimate']['billable_weight_lb']==4
    assert two['shipping_cents']>near['shipping_cents']
    assert east['shipping_cents']>near['shipping_cents']
    assert 'supplier_rate' not in str(near)


def test_standard_profile_and_unknown_or_remote_quote(tmp_path,monkeypatch):
    parts(tmp_path,monkeypatch)
    r=request(tmp_path,role=None)
    estimate=store.cart_quote(r,cart('unmeasured'))['shipping_estimate']
    assert estimate['quote_required'] is False
    assert estimate['uses_estimated_packaging'] is True
    assert store.cart_quote(r,cart('unknown'))['shipping_estimate']['quote_required']
    assert store.cart_quote(r,cart(zip='99501'))['shipping_cents'] is None
    assert store.cart_quote(r,cart(zip='ABCDE'))['shipping_cents'] is None
    assert store.cart_quote(r,cart(zip=''))['shipping_cents'] is None
    with pytest.raises(HTTPException) as exc: store.checkout(r,cart('unmeasured'))
    assert exc.value.status_code == 503  # card checkout deliberately off


def test_dim_weight_overrides_actual_and_oversize_manual(tmp_path,monkeypatch):
    rows,path=parts(tmp_path,monkeypatch);r=request(tmp_path,role=None)
    rows[0].update(ship_weight_lb='1',ship_length_in='24',ship_width_in='18',ship_height_in='18')
    path.write_text(json.dumps({'items':rows}))
    assert store.cart_quote(r,cart())['shipping_estimate']['billable_weight_lb']==56
    rows[0]['ship_length_in']='55';path.write_text(json.dumps({'items':rows}))
    assert store.cart_quote(r,cart())['shipping_estimate']['quote_required']


def test_core_parts_still_cannot_enter_shipping_checkout(tmp_path,monkeypatch):
    parts(tmp_path,monkeypatch);r=request(tmp_path,role=None)
    with pytest.raises(HTTPException) as exc:store.cart_quote(r,cart('motor'))
    assert exc.value.status_code == 409


def test_shipping_settings_staff_only_and_persistent(tmp_path,monkeypatch):
    parts(tmp_path,monkeypatch)
    public=request(tmp_path,role=None)
    with pytest.raises(HTTPException):store.get_shipping_settings(public)
    r=request(tmp_path)
    rates=store.get_shipping_settings(r)
    assert rates['origin_zip']=='92025'
    rates['regions']['local']['base_cents']+=500
    store.save_shipping_settings(r,rates)
    assert store.get_shipping_settings(r)['regions']['local']['base_cents']==rates['regions']['local']['base_cents']
    assert store.cart_quote(public,cart())['shipping_cents']==store.DEFAULT_SHIPPING['regions']['local']['base_cents']+500+250+250
    rates['origin_zip']='00000'
    with pytest.raises(HTTPException):store.save_shipping_settings(r,rates)


def test_requested_order_remembers_estimate_and_actual_staff_cost(tmp_path,monkeypatch):
    parts(tmp_path,monkeypatch);r=request(tmp_path,role=None)
    payload=store.OrderRequest(lines=[store.Line(id='regular',qty=3)],token=uuid.uuid4(),name='Buyer',
                              email='buyer@example.com',postal_code='92101')
    result=store.request_order(r,payload)
    assert result['payment_received'] is False
    row=store._load(store._orders_path(r))[0]
    assert row['shipping_cents'] is None and row['shipping_estimate_cents'] is not None
    assert row['shipping_estimate']['package_count']==3
    saved=store.update_order(row['id'],store.OrderUpdate(status='contacted',actual_shipping_usd='21.45',carrier='UPS'),request(tmp_path))
    assert saved['paid'] is False
    revised=store._load(store._orders_path(r))[0]
    assert revised['actual_shipping_cents']==2145
    assert revised['shipping_estimate_cents']==row['shipping_estimate_cents']
    with pytest.raises(HTTPException):store.update_order(row['id'],store.OrderUpdate(status='shipped'),request(tmp_path))
    with pytest.raises(HTTPException):store.update_order(row['id'],store.OrderUpdate(status='contacted',actual_shipping_usd='n/a'),request(tmp_path))
    assert store._load(store._orders_path(r))[0]['actual_shipping_cents']==2145


def test_checkout_uses_server_estimate_for_stripe(tmp_path,monkeypatch):
    parts(tmp_path,monkeypatch)
    monkeypatch.setenv('PDS_PARTS_STORE_PAYMENTS_ENABLED','true')
    monkeypatch.setenv('STRIPE_SECRET_KEY','sk_test_dummy')
    monkeypatch.setenv('PDS_PARTS_STORE_SHIPPING_USD','12.00')
    monkeypatch.setenv('PDS_PARTS_STORE_PUBLIC_ORIGIN','https://pds.example.com')
    monkeypatch.setenv('PDS_PARTS_STORE_STRIPE_WEBHOOK_SECRET','whsec_example')
    monkeypatch.delenv('PDS_PARTS_STORE_LEGACY_SANDBOX_SHIPPING',raising=False)
    observed={}
    def fake_stripe(key,record,origin,shipping):
        observed['shipping']=shipping
        return {'id':'cs_test_abcdefghijklmnopqrstuvwxyz','url':'https://checkout.stripe.com/c/pay/cs_test_abc',
                'mode':'payment','currency':'usd','amount_subtotal':record['subtotal_cents']}
    monkeypatch.setattr(store,'_stripe_session',fake_stripe)
    r=request(tmp_path,role=None)
    estimate=store.cart_quote(r,cart('regular',2,'92025'))
    paid=store.checkout(r,cart('regular',2,'92025'))
    assert paid['checkout_url'].startswith('https://checkout.stripe.com/')
    assert observed['shipping']==estimate['shipping_cents']
    with pytest.raises(HTTPException) as exc:store.checkout(r,cart('unknown',1,'92025'))
    assert exc.value.status_code==409
    row=store._load(store._orders_path(r))[0]
    assert row['shipping_cents']==estimate['shipping_cents']
    assert row['actual_shipping_cents'] is None


def test_public_catalog_does_not_expose_internal_shipping_size(tmp_path,monkeypatch):
    parts(tmp_path,monkeypatch)
    item=store.catalog(request(tmp_path,role=None))['items'][0]
    assert 'ship_weight_lb' not in item and 'ship_length_in' not in item and 'supplier_rate' not in item


def test_ui_has_no_live_rate_promises():
    root=Path(__file__).resolve().parents[1]
    store_html=(root/'static/pds_parts_store.html').read_text()
    order_html=(root/'static/pds_parts_orders.html').read_text()
    sales_html=(root/'static/sdc_sales_reports.html').read_text()
    assert 'postal_code:contact().postal_code' in store_html
    assert 'quote.payment_available' in store_html
    assert '/pds-parts/api/shipping-settings' in order_html
    assert 'actual_shipping_usd' in order_html and 'actual_shipping_usd' in sales_html
