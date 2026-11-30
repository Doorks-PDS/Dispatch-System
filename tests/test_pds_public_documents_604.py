"""Public document links use reviewed source only and exact current part identity."""
from copy import deepcopy
import json
from pathlib import Path
import sqlite3

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from app.routers import data, pds_parts_store as storefront
from app.services import pds_public_documents as documents


def document(identifier='manual-1', **changes):
    return {'id': identifier, 'title': 'MLRK1-AR installation instructions',
            'manufacturer': 'Command Access', 'document_type': 'installation_manual',
            'source_url': 'https://manuals.example.test/' + identifier + '.pdf',
            'page_count': 4, 'checked_date': '2026-11-30', 'public_reviewed': True,
            'revision': 'F', 'publication_date': '',
            **changes}


def link(identifier='manual-1', **changes):
    return {'document_id': identifier, 'manufacturer': 'Command Access',
            'part_number': 'MLRK1-AR', 'relation': 'exact_part', 'pages': [1, 3],
            'applicability': 'For the listed kit and compatible device models.', **changes}


@pytest.fixture
def store(tmp_path, monkeypatch):
    project = tmp_path / 'project'
    project.mkdir()
    manifest = project/'app/resources'/documents.MANIFEST_NAME
    manifest.parent.mkdir(parents=True)
    publication = {'schema_version': 1, 'approved_source_hosts': ['manuals.example.test'],
                   'documents': [document()], 'links': [link()]}
    manifest.write_text(json.dumps(publication))
    catalog = tmp_path/'data/parts_catalog.json'
    catalog.parent.mkdir()
    parts = [
        {'id': 'public-kit', 'manufacturer': 'Command Access', 'part_number': 'MLRK1-AR',
         'description': 'Latch retraction kit', 'store_segment': 'commercial', 'price': '631',
         'supplier_rate': '315', 'internal_notes': 'Private buying information',
         'technical_document_ids': ['private-upload'], 'documents': [{'title': 'Secret bill'}]},
        {'id': 'wrong-brand', 'manufacturer': 'Other Manufacturer', 'part_number': 'MLRK1-AR',
         'description': 'Different part', 'store_segment': 'commercial'},
        {'id': 'wrong-sku', 'manufacturer': 'Command Access', 'part_number': 'MLRK1-AR-REX',
         'description': 'Different ordered kit', 'store_segment': 'commercial'},
        {'id': 'residential', 'manufacturer': 'Command Access', 'part_number': 'MLRK1-AR',
         'description': 'Residential fixture', 'store_segment': 'residential'},
        {'id': 'both', 'manufacturer': 'Command Access', 'part_number': 'MLRK1-AR',
         'description': 'Both storefronts fixture', 'store_segment': 'both'},
        {'id': 'archived', 'manufacturer': 'Command Access', 'part_number': 'MLRK1-AR',
         'description': 'Archived fixture', 'catalog_archived': True},
        {'id': 'service', 'manufacturer': 'Command Access', 'part_number': 'MLRK1-AR',
         'description': 'Internal charge', 'item_type': 'service'},
    ]
    catalog.write_text(json.dumps({'items': parts}))
    monkeypatch.setattr(data, '_parts_path', lambda _: catalog)
    app = FastAPI()
    app.state.project_root = project
    app.state.data_dir = catalog.parent
    app.include_router(storefront.router)
    client = TestClient(app)
    def publish(**changes):
        current = deepcopy(publication)
        current.update(changes)
        manifest.write_text(json.dumps(current))
    yield client, publication, publish, manifest, catalog
    client.close()


def get(client, identifier='public-kit', segment='commercial'):
    return client.get('/pds-parts/api/catalog/' + identifier + '/documents', params={'segment': segment})


def test_public_http_returns_only_reviewed_allowlisted_metadata(store):
    client, publication, publish, manifest, catalog = store
    doc = document(local_path='/private/bill.pdf', supplier_rate=315, uploaded_by='Private Employee',
                   evidence='Private approval note', pages=[{'text': 'Full extracted private contents'}])
    publish(documents=[doc])
    before = {path: path.read_bytes() for path in (manifest, catalog)}
    response = get(client)
    assert response.status_code == 200
    assert response.headers['cache-control'] == 'no-store'
    result = response.json()
    assert result['part_id'] == 'public-kit' and result['available'] is True
    assert len(result['documents']) == 1
    card = result['documents'][0]
    assert card['source_url'] == 'https://manuals.example.test/manual-1.pdf#page=1'
    assert card['pages'] == [1, 3] and card['relation_label'] == 'Part reference'
    assert set(card) == {'id', 'title', 'manufacturer', 'document_type', 'type_label', 'source_url',
                         'revision', 'publication_date', 'relation', 'relation_label', 'pages', 'applicability'}
    for secret in ('315', '/private', 'Private', 'uploaded_by', 'evidence', 'Secret bill', 'technical_document_ids'):
        assert secret not in response.text
    assert before == {path: path.read_bytes() for path in (manifest, catalog)}


@pytest.mark.parametrize('identifier', ['wrong-brand', 'wrong-sku'])
def test_similar_identifiers_never_borrow_another_parts_documents(store, identifier):
    client, *_ = store
    assert get(client, identifier).json()['documents'] == []


def test_only_case_and_whitespace_normalization_is_allowed(store):
    client, publication, publish, *_ = store
    publish(links=[link(manufacturer='  COMMAND   ACCESS ', part_number=' mlrk1-ar ')])
    assert len(get(client).json()['documents']) == 1
    publish(links=[link(manufacturer='Command-Access')])
    assert get(client).json()['documents'] == []
    publish(links=[link(part_number='MLRK1AR')])
    assert get(client).json()['documents'] == []


@pytest.mark.parametrize('identifier,segment', [
    ('missing', 'commercial'), ('archived', 'commercial'), ('service', 'commercial'),
    ('public-kit', 'residential'), ('residential', 'commercial'),
])
def test_not_public_in_selected_store_returns_404_without_document_disclosure(store, identifier, segment):
    client, *_ = store
    response = get(client, identifier, segment)
    assert response.status_code == 404 and 'manual-1' not in response.text


def test_both_segments_resolve_same_reviewed_document_and_invalid_segment_rejected(store):
    client, *_ = store
    for segment in ('commercial', 'residential'):
        assert len(get(client, 'both', segment).json()['documents']) == 1
    assert len(get(client, 'residential', 'residential').json()['documents']) == 1
    assert get(client, segment='sdc').status_code == 422
    assert get(client, segment='all').status_code == 422


def test_ambiguous_current_catalog_identity_does_not_choose_an_arbitrary_part(store):
    client, _, _, _, catalog = store
    contents = json.loads(catalog.read_text())
    contents['items'].append({**contents['items'][0], 'manufacturer': 'Unrelated'})
    catalog.write_text(json.dumps(contents))
    assert get(client).status_code == 404


@pytest.mark.parametrize('url', [
    'javascript:alert(1)', '//manuals.example.test/manual.pdf', '/pds/technical-documents/api/private-upload',
    'http://manuals.example.test/manual.pdf', 'https://other.example.test/manual.pdf',
    'https://manuals.example.test.evil.test/manual.pdf', 'https://user:secret@manuals.example.test/manual.pdf',
    'https://manuals.example.test:9443/manual.pdf', 'https://manuals.example.test/manual.pdf?token=private',
    'https://manuals.example.test/manual.pdf#page=400', 'https://manuals.example.test/secret%0afile.pdf',
    'https://manuals.example.test\\@other.example.test/manual.pdf', 'https://127.0.0.1/manual.pdf',
    'https://[::1]/manual.pdf',
])
def test_unsafe_or_unreviewed_link_destinations_are_never_returned(store, url):
    client, _, publish, *_ = store
    publish(documents=[document(source_url=url)])
    assert get(client).json()['documents'] == []


@pytest.mark.parametrize('change', [
    {'public_reviewed': False}, {'public_reviewed': 'true'}, {'checked_date': 'not-a-date'},
    {'page_count': 0}, {'page_count': True}, {'document_type': 'private_bill'},
    {'document_type': []}, {'title': ['unsafe']}, {'revision': {'private': 'data'}},
])
def test_unpublished_or_malformed_documents_are_omitted(store, change):
    client, _, publish, *_ = store
    publish(documents=[document(**change)])
    assert get(client).json()['documents'] == []


@pytest.mark.parametrize('change', [
    {'pages': [0]}, {'pages': [5]}, {'pages': [True]}, {'pages': []}, {'pages': '1'},
    {'relation': 'unknown'}, {'relation': []}, {'document_id': []},
    {'applicability': 'x' * 501},
])
def test_unverified_page_bounds_or_relationships_are_omitted(store, change):
    client, _, publish, *_ = store
    publish(links=[link(**change)])
    assert get(client).json()['documents'] == []


def test_unique_best_five_prioritize_specific_references_and_label_family(store):
    client, _, publish, *_ = store
    docs = [document('doc-' + str(n), title='Reference ' + str(n), document_type=kind)
            for n, kind in enumerate(['technical_catalog', 'datasheet', 'service_manual', 'instruction_sheet',
                                      'installation_manual', 'parts_breakdown', 'wiring_diagram', 'template'])]
    links = [link(d['id'], relation='exact_part' if n > 0 else 'family_reference') for n, d in enumerate(docs)]
    links.append(link('doc-4', relation='family_reference'))
    publish(documents=docs, links=links)
    result = get(client).json()['documents']
    assert len(result) == 5 and len({d['id'] for d in result}) == 5
    assert [d['id'] for d in result[:2]] == ['doc-4', 'doc-3']
    assert 'doc-0' not in {d['id'] for d in result}
    publish(documents=docs[:1], links=[links[0]])
    assert get(client).json()['documents'][0]['relation_label'] == 'Product family reference'


def test_duplicate_document_id_is_ambiguous_and_not_published(store):
    client, _, publish, *_ = store
    publish(documents=[document(), document(title='Conflicting reference')])
    assert get(client).json()['documents'] == []


@pytest.mark.parametrize('failure', ['missing', 'corrupt', 'symlink', 'oversized', 'wrong_schema'])
def test_missing_or_invalid_publication_does_not_break_part_catalog(store, failure):
    client, _, publish, manifest, _ = store
    if failure == 'missing':
        manifest.unlink()
    elif failure == 'corrupt':
        manifest.write_text('not-json')
    elif failure == 'symlink':
        copied = manifest.with_suffix('.private.json')
        manifest.rename(copied)
        manifest.symlink_to(copied)
    elif failure == 'oversized':
        manifest.write_bytes(b' ' * (documents.MAX_MANIFEST_BYTES + 1))
    else:
        publish(schema_version=True)
    result = get(client)
    assert result.status_code == 200 and result.json()['available'] is False
    assert result.json()['documents'] == []
    assert client.get('/pds-parts/api/catalog').status_code == 200


def test_no_private_library_database_upload_or_cross_workspace_data_is_opened(store, monkeypatch):
    client, _, _, manifest, catalog = store
    private = catalog.parent/'pds_technical_library'
    private.mkdir()
    (private/'index.sqlite3').write_bytes(b'PRIVATE DATABASE MUST NOT OPEN')
    (private/'hostile-upload.pdf').write_bytes(b'%PDF-1.4 Secret customer invoice')
    sdc = catalog.parent/'document_vault/sdc'
    sdc.mkdir(parents=True)
    (sdc/'records.json').write_text('[{"part_number":"MLRK1-AR","title":"Private SDC bill"}]')
    def no_database(*args, **kwargs):
        raise AssertionError('The public path must not open any private database')
    monkeypatch.setattr(sqlite3, 'connect', no_database)
    real_open = Path.open
    def restricted_open(path, *args, **kwargs):
        assert path in (manifest, catalog), 'Unexpected private file access: ' + str(path)
        return real_open(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'open', restricted_open)
    response = get(client)
    assert response.status_code == 200 and len(response.json()['documents']) == 1
    assert 'Secret' not in response.text and 'Private' not in response.text


def test_unimported_or_removed_part_cannot_publish_docs_from_manifest_alone(store):
    client, _, _, _, catalog = store
    catalog.write_text('{"items": []}')
    assert get(client).status_code == 404


def test_document_lookup_does_not_change_checkout_or_prices(store):
    client, *_ = store
    before = client.get('/pds-parts/api/catalog').json()
    assert get(client).status_code == 200
    after = client.get('/pds-parts/api/catalog').json()
    assert after == before
    part = next(row for row in after['items'] if row['id'] == 'public-kit')
    assert part['price_cents'] == 63100 and 'supplier_rate' not in part
