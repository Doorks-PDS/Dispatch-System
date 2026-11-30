"""Imported product titles stay distinct from descriptions and survive batch history."""
import json

from app.routers import data, pds_catalog_import as imp
from tests.test_pds_import_batches_600 import action, imported, isolated, part, removal_preview


def test_distinct_name_survives_commit_archive_and_restore(isolated):
    row = part('TITLE-606', name='36-inch clear anodized exit device',
               description='Mechanical device with standard rods; verify opening preparation.')
    req, path, before, _, _, result, _ = imported(isolated, [row])
    committed = json.loads(path.read_text())
    created = committed['items'][1]
    assert created['name'] == row['name']
    assert created['description'] == row['description']
    assert created['name'] != created['description']
    assert committed['items'][0] == before['items'][0]

    preview, undone, _ = action(req, result['batch_id'], 'undo')
    archived = json.loads(path.read_text())['items'][1]
    assert preview['counts']['eligible'] == undone['archived'] == 1
    assert archived['catalog_archived'] is True
    assert archived['id'] == created['id']
    assert archived['name'] == row['name'] and archived['description'] == row['description']

    _, restored, _ = action(req, result['batch_id'], 'restore')
    assert restored['restored'] == 1
    assert json.loads(path.read_text()) == committed
    restaged = imp.restage_batch(req, result['batch_id'])
    assert restaged['rows'][0]['name'] == row['name']
    assert restaged['rows'][0]['description'] == row['description']


def test_description_only_import_preserves_blank_name(isolated):
    row = part('UNTITLED-606', description='Description supplied without a separate product title.')
    del row['name']
    _, path, _, _, _, _, _ = imported(isolated, [row])
    saved = json.loads(path.read_text())['items'][1]
    assert saved['name'] == ''
    assert saved['description'] == row['description']


def test_changed_imported_name_protects_part_from_batch_archive(isolated):
    req, path, _, _, _, result, _ = imported(isolated, [part('EDIT-TITLE-606',
        name='Original title', description='Original separate description')])
    saved = json.loads(path.read_text())
    saved['items'][1]['name'] = 'Reviewed title after import'
    path.write_text(json.dumps(saved))
    before = path.read_bytes()
    preview = removal_preview(req, result['batch_id'])
    assert preview['counts']['protected'] == 1
    assert preview['counts']['eligible'] == 0
    assert path.read_bytes() == before


def test_existing_part_editor_preserves_imported_title_metadata(isolated):
    req, path, _, _, _, _, _ = imported(isolated, [part('EDIT-DESCRIPTION-606',
        name='Original separate product title', description='Original editable description',
        price='80.00', price_kind='manufacturer_list', price_unit='kit',
        ship_profile='quote_only', source_url='https://example.test/official-catalog')])
    created = json.loads(path.read_text())['items'][1]
    payload = data.PartPayload(**created)
    payload.description = 'Updated description through the existing parts editor'
    data.update_part(req, created['id'], payload)
    saved = json.loads(path.read_text())['items'][1]
    assert saved['name'] == created['name']
    assert saved['description'] == payload.description
    for field in imp.REFERENCE_FIELDS:
        assert saved[field] == created[field]
    assert saved['price'] == created['price'] and saved['id'] == created['id']
