"""Shipping profiles are explicit estimates; measured data and quote gates win."""
from __future__ import annotations

import copy
import json
import re
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest
from fastapi import HTTPException
from app.routers import data as pds_data
from app.routers import pds_parts_store as store
from test_pds_parts_shipping import request


@pytest.fixture
def shop(tmp_path, monkeypatch):
    rows = [
        {'id': 'arm', 'part_number': '3010-S', 'description': 'Top arm assembly',
         'category': 'Door Closers', 'price': '48.00', 'price_unit': 'each',
         'supplier_rate': '9.50', 'supplier': 'Private Supplier',
         'price_source_url': 'https://private.example/cost', 'price_verification_status': 'Internal reference'},
        {'id': 'kit', 'part_number': 'MLRK1-VD', 'description': 'Motorized latch retraction kit for exit device',
         'manufacturer': 'Command Access', 'category': 'Exit Devices', 'price': '600.00', 'price_unit': 'kit'},
        {'id': 'measured', 'description': 'Manual hinge', 'price': '20.00',
         'ship_weight_lb': '1.2', 'ship_length_in': '8', 'ship_width_in': '6', 'ship_height_in': '4'},
        {'id': 'auto', 'description': 'Swing door operator motor', 'category': 'Door Closers', 'price': '150.00',
         'ship_profile': 'hardware_small'},
        {'id': 'core', 'description': 'Door closer with returnable core', 'price': '80.00',
         'core_return_required': True, 'ship_profile': 'closer'},
        {'id': 'long', 'description': '83-inch continuous hinge', 'category': 'Hinges & Pivots',
         'price': '120.00', 'ship_profile': 'hardware_small'},
        {'id': 'unknown', 'description': 'Custom fabricated item', 'price': '50.00'},
    ]
    path = tmp_path / 'parts_catalog.json'
    def save():
        path.write_text(json.dumps({'items': rows}))
    save()
    monkeypatch.setattr(pds_data, '_parts_path', lambda _: path)
    for key in ('PDS_PARTS_STORE_PAYMENTS_ENABLED', 'PDS_PARTS_STORE_LEGACY_SANDBOX_SHIPPING'):
        monkeypatch.delenv(key, raising=False)
    return rows, path, save, request(tmp_path, role=None)


def quote(req, part='arm', qty=1, zip='92025', extra=()):
    lines=[store.Line(id=part, qty=qty), *[store.Line(id=key, qty=n) for key, n in extra]]
    return store.cart_quote(req, store.Cart(lines=lines, token=uuid.uuid4(), postal_code=zip))


def test_3010s_gets_estimate_without_fabricating_part_measurements(shop):
    rows, path, _, req = shop
    before = path.read_bytes()
    result = quote(req)
    estimate = result['shipping_estimate']
    assert result['shipping_cents'] > 0
    assert estimate['origin_zip'] == '92025'
    assert estimate['package_basis'] == 'profile' and estimate['uses_estimated_packaging']
    assert estimate['package_sources'][0]['profile'] == 'closer_arm'
    assert estimate['package_sources'][0]['part_number'] == '3010-S'
    assert 'standard packaging estimates' in estimate['basis_note']
    assert result['payment_available'] is False and result['checkout_mode'] == 'off'
    assert path.read_bytes() == before
    assert all(not rows[0].get(field) for field in store.SHIP_FIELDS)


def test_quantity_and_zip_change_profile_estimate(shop):
    _, _, _, req = shop
    one = quote(req)['shipping_estimate']
    three = quote(req, qty=3)['shipping_estimate']
    east = quote(req, zip='10001')['shipping_estimate']
    assert three['package_count'] == 3
    assert three['billable_weight_lb'] == one['billable_weight_lb'] * 3
    assert three['shipping_cents'] > one['shipping_cents']
    assert east['shipping_cents'] > one['shipping_cents']
    assert one['zone'] == 'local' and east['zone'] == 'east'
    assert quote(req, zip='00901')['shipping_cents'] is None


@pytest.mark.parametrize('number,description', [
    ('VR165 x 32D', 'Electric strike for vertical rod roller latches'),
    ('VR166 x 32D', 'Electric strike for vertical rod Pullman latches'),
])
def test_profiled_rci_vertical_rod_strike_is_a_compact_part(shop, number, description):
    rows, _, save, req = shop
    rows.append({'id':'rci-strike','manufacturer':'RCI','part_number':number,
                 'name':description,'description':description,
                 'category':'Locks & Latches','price':'100.00','ship_profile':'power_hardware'})
    save()
    result = quote(req, 'rci-strike')['shipping_estimate']
    assert not result['quote_required'] and result['uses_estimated_packaging']
    assert result['package_sources'][0]['profile'] == 'power_hardware'
    assert result['billable_weight_lb'] == 7


@pytest.mark.parametrize('description', [
    'Replacement top rod for an exit device used with an electric strike',
    'Replacement vertical rod for an electric strike opening; length to confirm',
    'Vertical rod exit device supplied with electric strike',
    'Electric strike kit with top rod; rod length to confirm',
    'Electric strike with vertical rod kit; rod length to confirm',
])
def test_strike_compatibility_does_not_unblock_unknown_rods_or_devices(shop, description):
    rows, _, save, req = shop
    rows.append({'id':'rod-check','description':description,'category':'Exit Devices',
                 'price':'100.00','ship_profile':'power_hardware'})
    save()
    result = quote(req, 'rod-check')['shipping_estimate']
    assert result['quote_required'] and result['shipping_cents'] is None


def test_measured_packages_override_profiles_and_dimensional_weight_applies(shop):
    rows, _, save, req = shop
    rows[0].update(ship_profile='closer', ship_weight_lb='1', ship_length_in='24',
                   ship_width_in='18', ship_height_in='18')
    save()
    result = quote(req)['shipping_estimate']
    assert result['package_basis'] == 'measured'
    assert result['billable_weight_lb'] == 56  # 24 × 18 × 18 / 139, rounded up
    assert result['uses_estimated_packaging'] is False
    assert result['package_sources'][0]['profile'] == ''
    assert 'recorded package measurements' in result['basis_note']


def test_partial_measured_weight_is_retained_and_basis_stays_estimated(shop):
    rows, _, save, req = shop
    rows[0]['ship_weight_lb'] = '20'
    save()
    result = quote(req)['shipping_estimate']
    assert result['billable_weight_lb'] == 20
    assert result['package_basis'] == 'profile' and result['uses_estimated_packaging']


def test_mixed_measured_and_profile_order_preserves_both_bases(shop):
    _, _, _, req = shop
    arm = quote(req)['shipping_estimate']['billable_weight_lb']
    estimate = quote(req, extra=(('measured', 2),))['shipping_estimate']
    assert estimate['package_basis'] == 'mixed'
    assert estimate['package_count'] == 3
    assert estimate['billable_weight_lb'] == arm + 4
    assert [p['basis'] for p in estimate['package_sources']] == ['profile', 'measured']


@pytest.mark.parametrize('changes', [
    {'ship_weight_lb': '0'}, {'ship_weight_lb': 0}, {'ship_height_in': '-1'},
    {'ship_weight_lb': 'NaN'}, {'ship_width_in': 'not measured'},
    {'ship_profile': 'quote_only'}, {'ship_profile': 'unknown-profile'},
    {'ship_weight_lb': '71'},
    {'ship_weight_lb': '1', 'ship_length_in': '8', 'ship_width_in': '55', 'ship_height_in': '8'},
])
def test_invalid_or_oversize_package_cannot_hide_behind_profile(shop, changes):
    rows, _, save, req = shop
    rows[0].update(changes)
    save()
    estimate=quote(req)['shipping_estimate']
    assert estimate['quote_required'] and estimate['shipping_cents'] is None


def test_long_and_unknown_parts_require_quote_without_packing(shop):
    _, _, _, req = shop
    assert 'Long or custom-length' in quote(req, 'long')['shipping_estimate']['reason']
    assert quote(req, 'unknown')['shipping_estimate']['quote_required']


@pytest.mark.parametrize('description,profile,unit,can_estimate', [
    ('NGP 36-inch automatic door bottom', 'exit_device', 'each', True),
    ('NGP 36" automatic door bottom', 'exit_device', 'each', True),
    ('NGP automatic door bottom', 'exit_device', 'each', False),
    ('NGP 36-inch automatic door bottom', '', 'each', False),
    ('NGP 36-inch automatic door bottom, custom length', 'exit_device', 'each', False),
    ('NGP 36-inch seal sold per foot', 'exit_device', 'foot', False),
    ('83-inch continuous hinge', 'exit_device', 'each', False),
])
def test_explicit_profile_for_fixed_short_long_hardware(shop, description, profile, unit, can_estimate):
    rows, _, save, req=shop
    rows[0].update(description=description,category='Thresholds & Seals',ship_profile=profile,price_unit=unit)
    save()
    estimate=quote(req)['shipping_estimate']
    assert estimate['quote_required'] is not can_estimate
    if can_estimate:
        assert estimate['uses_estimated_packaging'] and estimate['package_sources'][0]['profile']=='exit_device'


@pytest.mark.parametrize('part', ['auto', 'core'])
def test_core_and_automatic_components_block_even_mixed_cart(shop, part):
    _, _, _, req = shop
    with pytest.raises(HTTPException) as err:
        quote(req, extra=((part, 1),))
    assert err.value.status_code == 409
    # Shipping helper also enforces the gate even if called outside cart pricing.
    assert store._shipping_estimate(req, [{'id': part, 'qty': 1}], '92025')['quote_required']


@pytest.mark.parametrize('item', [
    {'description': 'Motorized latch retraction kit', 'part_number': 'MLRK1-AR'},
    {'description': 'Motorized exit device'},
    {'description': 'Motorized mortise lock'},
    {'description': 'Electric strike with motor controller'},
    {'description': 'Request-to-exit motion sensor'},
    {'description': 'Security motion sensor'},
    {'description': 'Access control power supply'},
    {'description': 'Automatic door bottom'},
])
def test_ordinary_power_hardware_and_door_bottom_are_not_operators(item):
    assert store._auto_door_part(item) is False
    assert store._category(item) != 'Automatic Doors'


@pytest.mark.parametrize('item', [
    {'description': 'Automatic door power supply'},
    {'description': 'Door operator with request-to-exit interface'},
    {'description': 'Door motor and drive assembly'},
    {'description': 'Controller', 'category': 'Automatic Doors'},
])
def test_real_automation_evidence_still_wins(item):
    assert store._auto_door_part(item) is True


def test_mlrk_hardware_is_orderable_with_estimated_shipping(shop):
    _, _, _, req = shop
    result = quote(req, 'kit')
    assert result['shipping_cents'] > 0
    assert result['shipping_estimate']['package_sources'][0]['profile'] == 'power_hardware'
    assert result['lines'][0]['price_unit'] == 'kit'


def test_old_rate_file_gains_profiles_without_changing_existing_rates(shop, tmp_path):
    _, _, _, req = shop
    settings=copy.deepcopy(store.DEFAULT_SHIPPING)
    settings.pop('package_profiles')
    settings['regions']['local']['base_cents']=1875
    path=store._shipping_settings_path(req)
    raw=json.dumps(settings)
    path.write_text(raw)
    loaded=store.get_shipping_settings(request(tmp_path))
    assert loaded['package_profiles'] == store.DEFAULT_PACKAGE_PROFILES
    assert loaded['regions']['local']['base_cents'] == 1875
    assert path.read_text() == raw


def test_staff_can_edit_profiles_and_rates_but_public_cannot(shop, tmp_path):
    _, _, _, req=shop
    path=store._shipping_settings_path(req)
    values=copy.deepcopy(store.DEFAULT_SHIPPING)
    for forbidden in (req, request(tmp_path,role='technician'), request(tmp_path,platform='sdc')):
        with pytest.raises(HTTPException): store.get_shipping_settings(forbidden)
        with pytest.raises(HTTPException): store.save_shipping_settings(forbidden, values)
    assert not path.exists()
    original=quote(req)['shipping_cents']
    values['package_profiles']['closer_arm']['weight_lb']=30
    values['regions']['local']['base_cents']+=123
    store.save_shipping_settings(request(tmp_path), values)
    assert quote(req)['shipping_cents'] > original
    assert quote(req)['shipping_estimate']['billable_weight_lb'] == 30
    saved=path.read_bytes()
    values['package_profiles']['closer_arm']['length_in']=0
    with pytest.raises(HTTPException) as err:store.save_shipping_settings(request(tmp_path), values)
    assert err.value.status_code == 422 and path.read_bytes() == saved


def test_public_price_unit_allowlist_privacy_and_archived_visibility(shop):
    rows, _, save, req=shop
    rows[1]['catalog_archived']=True
    rows[2]['price_unit']='<script>private()</script>'
    rows[0]['core_return_required']='false'
    save()
    items={r['id']:r for r in store.catalog(req)['items']}
    assert 'kit' not in items
    assert items['arm']['price_unit']=='each' and items['measured']['price_unit']==''
    assert items['arm']['core_review'] is False
    with pytest.raises(HTTPException):quote(req,'kit')
    response=json.dumps({'catalog':items,'quote':quote(req)})
    for private in ('supplier_rate','Private Supplier','price_source_url','private.example','price_verification_status','ship_length_in','package_profiles'):
        assert private not in response
    rows[1].pop('catalog_archived')
    save()
    assert quote(req,'kit')['shipping_cents'] is not None


def test_order_preserves_estimated_basis_and_actual_carrier_cost_stays_separate(shop, tmp_path):
    _, _, _, req=shop
    payload=store.OrderRequest(lines=[store.Line(id='arm',qty=2)],token=uuid.uuid4(),name='Buyer',email='buyer@example.com',postal_code='92025')
    store.request_order(req,payload)
    order=store._load(store._orders_path(req))[0]
    estimate=order['shipping_estimate_cents']
    assert order['shipping_estimate']['uses_estimated_packaging']
    assert order['shipping_cents'] is None and order['actual_shipping_cents'] is None
    store.update_order(order['id'],store.OrderUpdate(status='contacted',carrier='Selected by PDS',actual_shipping_usd='14.25'),request(tmp_path))
    saved=store._load(store._orders_path(req))[0]
    assert saved['shipping_estimate_cents']==estimate
    assert saved['actual_shipping_cents']==1425 and saved['carrier']=='Selected by PDS'
    assert not saved['paid_at']


def test_exact_41_cent_part_displays_and_multiplies_without_rounding(shop):
    rows, _, save, req=shop
    rows[0].update(manufacturer='Johnson Hardware',part_number='1513',price='0.41')
    save()
    item=next(r for r in store.catalog(req)['items'] if r['id']=='arm')
    assert item['price_cents']==41
    result=quote(req,qty=3)
    assert result['lines'][0]['price_cents']==41 and result['subtotal_cents']==123
    assert store._cents('0.01')==1
    for invalid in ('0','-0.01','0.411','NaN','Infinity','100000.01'):
        assert store._cents(invalid) is None


def test_minimum_is_checked_on_total_before_stripe_session(shop,tmp_path,monkeypatch):
    rows, _, save, req=shop
    rows[0]['price']='0.41'
    save()
    values=copy.deepcopy(store.DEFAULT_SHIPPING)
    values['handling_cents']=0
    for rate in values['regions'].values():rate.update(base_cents=0,per_lb_cents=0)
    store.save_shipping_settings(request(tmp_path),values)
    for key,value in {'PDS_PARTS_STORE_PAYMENTS_ENABLED':'true','STRIPE_SECRET_KEY':'sk_test_dummy',
                      'PDS_PARTS_STORE_SHIPPING_USD':'0','PDS_PARTS_STORE_PUBLIC_ORIGIN':'https://pds.example.com',
                      'PDS_PARTS_STORE_STRIPE_WEBHOOK_SECRET':'whsec_test'}.items():monkeypatch.setenv(key,value)
    calls=[]
    def provider(key,order,origin,shipping):
        calls.append((order['subtotal_cents'],shipping))
        return {'id':'cs_test_abcdefghijklmnopqrstuvwxyz','url':'https://checkout.stripe.com/c/pay/cs_test_small',
                'mode':'payment','currency':'usd','amount_subtotal':order['subtotal_cents']}
    monkeypatch.setattr(store,'_stripe_session',provider)
    assert quote(req)['payment_available'] is False
    with pytest.raises(HTTPException) as err:
        store.checkout(req,store.Cart(lines=[store.Line(id='arm',qty=1)],token=uuid.uuid4(),postal_code='92025'))
    assert err.value.status_code==409 and not calls
    assert not store._orders_path(req).exists()
    assert quote(req,qty=2)['payment_available'] is True
    store.checkout(req,store.Cart(lines=[store.Line(id='arm',qty=2)],token=uuid.uuid4(),postal_code='92025'))
    assert calls==[(82,0)]
    values['handling_cents']=9
    store.save_shipping_settings(request(tmp_path),values)
    assert quote(req)['payment_available'] is True  # 41 cents + 9 cents shipping


def test_storefront_units_and_staff_editor_javascript():
    node=shutil.which('node')
    if not node:pytest.skip('Node is not available')
    root=Path(__file__).resolve().parents[1]
    scripts=[]
    for name in ('pds_parts_store.html','pds_parts_residential.html','pds_parts_orders.html'):
        html=(root/'static'/name).read_text()
        scripts.extend(re.findall(r'<script[^>]*>(.*?)</script>',html,re.S))
        if name!='pds_parts_orders.html':
            helpers='\n'.join(re.search(r'function '+function+r'\([^\n]+',html).group(0) for function in ('priceUnit','unitPrice'))
            test="const cash=n=>'$'+(n/100).toFixed(2);\n"+helpers+"\nconst assert=require('node:assert/strict');assert.equal(unitPrice({price_cents:1234,price_unit:'foot'}),'$12.34 / ft');assert.equal(unitPrice({price_cents:1234,price_unit:'pair'}),'$12.34 / pair');assert.equal(unitPrice({price_cents:41,price_unit:'each'}),'$0.41 ea');assert.equal(priceUnit({price_unit:'constructor'}),'');"
            subprocess.run([node,'-e',test],check=True,capture_output=True,text=True)
            assert 'shipping_estimate?.basis_note' in html
        else:
            assert 'shippingProfileFields' in html and 'data.package_profiles' in html
            assert 'not verified manufacturer dimensions' in html
    subprocess.run([node,'-e',"const vm=require('node:vm');for(const s of JSON.parse(process.argv[1]))new vm.Script(s);",json.dumps(scripts)],check=True,capture_output=True,text=True)
