"""Catalog edits preserve imported evidence, and archived rows stay out of use."""
import json
import pytest
from fastapi import HTTPException

from app.routers import data
from tests.test_pds_parts_store_592 import request, seed


def test_create_and_legacy_edit_preserve_price_and_shipping_evidence(tmp_path, monkeypatch):
    _, path = seed(monkeypatch, tmp_path)
    req = request(tmp_path)
    made = data.create_part(req, data.PartPayload(
        manufacturer='Test', part_number='ARM-1', description='Replacement closer arm',
        price='87.00', supplier_rate='31.00', price_unit='ea.',
        price_source_url='https://manufacturer.example/pricebook.pdf',
        price_source_date='2026-11-29', price_kind='manufacturer_list',
        verification_status='exact_model_and_finish', ship_profile='closer_arm',
        ship_profile_basis='PDS editable estimate; measurements not supplied',
    ))['item']
    assert made['price_unit'] == 'each'
    assert made['ship_weight_lb'] == ''
    edited = data.update_part(req, made['id'], data.PartPayload(
        manufacturer='Test', part_number='ARM-1', description='Replacement closer arm',
        price='90.00', supplier_rate='31.00',
    ))['item']
    assert edited['price'] == '90.00'
    for key in data._PART_REFERENCE_FIELDS:
        assert edited[key] == made[key]
    listed = data.list_parts(req, x_api_key=None, q='ARM-1')['items'][0]
    assert listed['ship_profile'] == 'closer_arm'
    assert listed['price_source_url'].startswith('https://manufacturer.example/')
    assert json.loads(path.read_text())['items'][-1] == edited


@pytest.mark.parametrize('field,value', [
    ('price_unit', 'whole-door-possibly'), ('ship_profile', 'clsoer_arm'),
    ('price_source_url', 'javascript:alert(1)'),
])
def test_invalid_unit_profile_or_source_rejected_without_writing(tmp_path, monkeypatch, field, value):
    _, path = seed(monkeypatch, tmp_path)
    before = path.read_bytes()
    with pytest.raises(HTTPException):
        data.create_part(request(tmp_path), data.PartPayload(**{field: value}))
    assert path.read_bytes() == before


def test_archived_record_retained_but_hidden_and_stock_edit_blocked(tmp_path, monkeypatch):
    rows, path = seed(monkeypatch, tmp_path)
    rows[0]['catalog_archived'] = True
    rows[0]['catalog_archive_batch_id'] = 'example-batch'
    path.write_text(json.dumps({'items': rows}))
    req = request(tmp_path)
    assert 'p1' not in {row['id'] for row in data.list_parts(req, x_api_key=None)['items']}
    before = path.read_bytes()
    with pytest.raises(HTTPException) as error:
        data.update_part(req, 'p1', data.PartPayload(description='Accidental edit'))
    assert error.value.status_code == 409
    with pytest.raises(HTTPException) as error:
        data.adjust_pds_part_stock('p1', data.PdsStockAdjustment(delta=1, reason='Stock count'), req)
    assert error.value.status_code == 409
    assert path.read_bytes() == before


def test_crud_preserves_root_metadata_and_corrupt_catalog_is_never_replaced(tmp_path, monkeypatch):
    rows, path = seed(monkeypatch, tmp_path)
    path.write_text(json.dumps({'items': rows, 'version_note': 'Keep this existing catalog metadata'}))
    req = request(tmp_path)
    made = data.create_part(req, data.PartPayload(part_number='NEW', description='Ordinary repair part'))['item']
    assert json.loads(path.read_text())['version_note'] == 'Keep this existing catalog metadata'
    data.update_part(req, made['id'], data.PartPayload(part_number='NEW', description='Edited repair part'))
    assert json.loads(path.read_text())['version_note'] == 'Keep this existing catalog metadata'
    data.delete_part(req, made['id'])
    assert json.loads(path.read_text())['version_note'] == 'Keep this existing catalog metadata'
    path.write_text('{broken catalog')
    before = path.read_bytes()
    with pytest.raises(HTTPException) as error:
        data.create_part(req, data.PartPayload(part_number='DANGER'))
    assert error.value.status_code == 503
    assert path.read_bytes() == before

