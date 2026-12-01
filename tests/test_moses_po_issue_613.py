"""Only reviewed Moses PO submissions receive durable issuance idempotency.

These tests use actual draft/source builders and temporary production-shaped
files. No network transport or supplier notification is invoked.
"""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
import multiprocessing as mp
from pathlib import Path
from types import SimpleNamespace

from fastapi import HTTPException
from pydantic import ValidationError
import pytest

from app.routers import pds_purchase_orders as po
from app.services import moses_pds_document_drafts_613 as drafts


def _request(root, *, role='office_admin', workspace='pds', actor='admin-1'):
    def forbidden_list():
        raise AssertionError('Moses issuance must not trigger CalendarStore read-time migrations')
    return SimpleNamespace(
        state=SimpleNamespace(auth_user={'id': actor, 'name': 'Office Admin'}, auth_role=role,
                              moses_user_inputs=[]),
        session={'active_platform': workspace},
        app=SimpleNamespace(state=SimpleNamespace(data_dir=root, project_root=root,
            calendar_store=SimpleNamespace(path=Path(root) / 'calendar_jobs.json', list_jobs=forbidden_list))))


def _write(root, relative, document):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document))
    return path


@pytest.fixture
def system(tmp_path, monkeypatch):
    monkeypatch.setenv('DOORKS_DATA_DIR', str(tmp_path))
    _write(tmp_path, 'calendar_jobs.json', {'jobs': [{
        'id': 'job-1', 'job_number': '1126-76', 'customer': 'Saved Customer',
        'address': '100 Saved Street', 'status': 'Dispatch', 'po_number': 'CUSTOMER-PO-KEEP',
    }]})
    _write(tmp_path, 'pds_suppliers/records.json', [{'id': 'home', 'name': 'Home Depot', 'address': '100 Supplier Road'}])
    _write(tmp_path, 'parts_catalog.json', {'items': []})
    request = _request(tmp_path)
    draft = drafts.prepare(request, 'purchase_order', 'job-1', {
        'supplier_id': 'home', 'scope': 'Miscellaneous parts',
    })['draft']
    data = {
        'supplier_id': 'home', 'vendor': 'Human label is resolved to saved supplier',
        'vendor_address': '100 Supplier Road', 'ship_to': 'Pickup at Home Depot',
        'job_id': 'job-1', 'work_order': '1126-76', 'work_order_number': '1126-76',
        'customer': 'Saved Customer', 'date': '2026-12-01', 'status': 'Draft',
        'item_type': 'Miscellaneous parts', 'description': 'fasteners, lubricant, shims, etc.',
        'line_items': json.dumps([{'item': 'Miscellaneous parts', 'description': 'fasteners, lubricant, shims, etc.', 'quantity': 1, 'rate': 75}]),
        'quantity': '1', 'unit_cost': '75', 'tax': '0', 'shipping': '0', 'total': '75',
    }
    payload = {'data': data, 'moses_draft_id': draft['id'], 'moses_draft_version': draft['version']}
    return tmp_path, draft, payload


def _issue(system, *, payload=None, request=None):
    root, _, original = system
    return po.create_order(po.POInput(**deepcopy(payload or original)), request or _request(root))


def _records(root):
    path = root / 'pds_purchase_orders/records.json'
    return json.loads(path.read_text()) if path.exists() else []


def test_first_submission_persists_one_po_and_files_draft_without_changing_job(system):
    root, draft, _ = system
    before = (root / 'calendar_jobs.json').read_bytes()
    saved = _issue(system)
    assert saved['po_number'] == 'PO-00001' and saved['job_id'] == 'job-1'
    assert saved['vendor'] == 'Home Depot' and saved['created_by_id'] == 'admin-1'
    assert saved['moses_replayed'] is False
    assert saved['moses_draft_id'] == draft['id'] and saved['moses_draft_version'] == 1
    assert len(saved['moses_payload_sha256']) == 64
    assert len(_records(root)) == 1
    filed = drafts.get_draft(_request(root), draft['id'])['draft']
    assert filed['state'] == 'filed' and filed['version'] == 2
    assert filed['saved_document']['id'] == saved['id'] and filed['saved_document']['verified']
    assert drafts.list_drafts(_request(root))['count'] == 0
    assert (root / 'calendar_jobs.json').read_bytes() == before
    assert not (root / 'moses_pds' / 'po_email_proposals.json').exists()


def test_lost_response_retry_returns_same_po_with_original_draft_version(system):
    root, _, _ = system
    first = _issue(system)  # Treat response as lost to the client.
    before = (root / 'pds_purchase_orders/records.json').read_bytes()
    replay = _issue(system)
    assert replay['id'] == first['id'] and replay['po_number'] == first['po_number']
    assert replay['moses_replayed'] is True
    assert (root / 'pds_purchase_orders/records.json').read_bytes() == before
    assert json.loads((root / 'pds_purchase_orders/sequence.json').read_text()) == {'last': 1}


def test_concurrent_submissions_reuse_one_number_and_one_record(system):
    root, _, _ = system
    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(lambda _: _issue(system), range(10)))
    assert len({row['id'] for row in results}) == 1
    assert sum(row['moses_replayed'] is False for row in results) == 1
    assert len(_records(root)) == 1


def _worker(root, payload, ready, output):
    ready.wait(10)
    try:
        row = po.create_order(po.POInput(**payload), _request(root))
        output.put(('ok', row['id'], row['po_number']))
    except Exception as exc:
        output.put(('error', type(exc).__name__, str(exc)))


def test_different_workers_cannot_issue_twice(system):
    root, _, payload = system
    context = mp.get_context('fork')
    ready, output = context.Event(), context.Queue()
    workers = [context.Process(target=_worker, args=(root, payload, ready, output)) for _ in range(3)]
    for worker in workers:
        worker.start()
    ready.set()
    try:
        results = [output.get(timeout=10) for _ in workers]
    finally:
        for worker in workers:
            worker.join(10)
            if worker.is_alive():
                worker.terminate(); worker.join()
    assert all(row[0] == 'ok' for row in results), results
    assert len({row[1] for row in results}) == 1 and len(_records(root)) == 1
    assert all(worker.exitcode == 0 for worker in workers)


def test_failure_after_po_write_recovers_draft_receipt_without_a_second_po(system, monkeypatch):
    root, draft, _ = system
    original = drafts._write
    fail = True

    def interrupted(path, rows):
        nonlocal fail
        if fail and any(row['state'] == 'filed' for row in rows):
            fail = False
            raise OSError('Simulated draft receipt disk failure after PO persistence')
        return original(path, rows)

    monkeypatch.setattr(drafts, '_write', interrupted)
    with pytest.raises(HTTPException) as error:
        _issue(system)
    assert error.value.status_code == 503 and 'PO-00001 was saved' in error.value.detail
    assert len(_records(root)) == 1
    assert drafts.get_draft(_request(root), draft['id'])['draft']['state'] == 'draft'
    recovered = _issue(system)
    assert recovered['moses_replayed'] and recovered['po_number'] == 'PO-00001'
    assert len(_records(root)) == 1
    assert drafts.get_draft(_request(root), draft['id'])['draft']['state'] == 'filed'


@pytest.mark.parametrize('changed', ['payload', 'version', 'job'])
def test_replay_cannot_change_reviewed_values_or_allocate_new_number(system, changed):
    root, _, payload = system
    _issue(system)
    attempt = deepcopy(payload)
    if changed == 'payload':
        attempt['data']['notes'] = 'An altered submission must be an edit to the saved PO'
    elif changed == 'version':
        attempt['moses_draft_version'] = 2
    else:
        attempt['data']['job_id'] = 'different-job'
    with pytest.raises(HTTPException) as error:
        _issue(system, payload=attempt)
    assert error.value.status_code == 409 and len(_records(root)) == 1


@pytest.mark.parametrize('change', ['new_version', 'archived', 'wrong_type', 'job_changed', 'supplier_changed'])
def test_stale_or_incompatible_draft_cannot_issue(system, change):
    root, draft, _ = system
    if change == 'new_version':
        drafts.update_draft(_request(root), draft['id'], 1, {'notes': 'Updated draft'})
    elif change == 'archived':
        drafts.archive_draft(_request(root), draft['id'], 1)
    elif change == 'wrong_type':
        rows = drafts._read(drafts._path(_request(root))); rows[0]['document_type'] = 'estimate'
        drafts._write(drafts._path(_request(root)), rows)
    elif change == 'job_changed':
        document = json.loads((root / 'calendar_jobs.json').read_text())
        document['jobs'][0]['address'] = 'Changed address'
        _write(root, 'calendar_jobs.json', document)
    else:
        suppliers = json.loads((root / 'pds_suppliers/records.json').read_text())
        suppliers[0]['address'] = 'Changed supplier address'
        _write(root, 'pds_suppliers/records.json', suppliers)
    with pytest.raises(HTTPException) as error:
        _issue(system)
    assert error.value.status_code == 409
    assert not (root / 'pds_purchase_orders/sequence.json').exists() and not _records(root)


@pytest.mark.parametrize('data_change', [
    {'supplier_id': ''}, {'ship_to': ''}, {'tax': ''}, {'shipping': None}, {'total': '74'},
    {'work_order': 'OTHER-JOB'}, {'customer': 'Wrong Customer'}, {'status': 'Received'},
    {'line_items': json.dumps([{'item': 'Miscellaneous parts', 'quantity': 1, 'rate': None}])},
    {'line_items': json.dumps([{'item': 'Miscellaneous parts', 'quantity': 0, 'rate': 75}])},
    {'line_items': json.dumps([{'item': 'Miscellaneous parts', 'quantity': True, 'rate': 75}])},
    {'line_items': json.dumps([{'item': 'Miscellaneous parts', 'quantity': 1, 'rate': float('nan')}])},
])
def test_reviewed_form_validation_precedes_number_allocation(system, data_change):
    root, _, payload = system
    attempt = deepcopy(payload); attempt['data'].update(data_change)
    with pytest.raises(HTTPException) as error:
        _issue(system, payload=attempt)
    assert error.value.status_code in (409, 422)
    assert not (root / 'pds_purchase_orders/sequence.json').exists() and not _records(root)


def test_explicit_zero_cost_is_accepted_but_not_invented(system):
    root, _, payload = system
    attempt = deepcopy(payload)
    attempt['data'].update(unit_cost='0', total='0', line_items=json.dumps([{'item': 'Warranty part', 'quantity': 1, 'rate': 0}]))
    saved = _issue(system, payload=attempt)
    assert saved['total'] == '0' and json.loads(saved['line_items'])[0]['rate'] == 0


@pytest.mark.parametrize('role,workspace', [('office', 'pds'), ('tech', 'pds'), ('office_admin', 'sdc')])
def test_moses_issue_is_only_pds_office_admin(system, role, workspace):
    root, _, _ = system
    with pytest.raises(HTTPException) as error:
        _issue(system, request=_request(root, role=role, workspace=workspace))
    assert error.value.status_code == 403 and not _records(root)


def test_incomplete_or_invalid_issuance_identifiers_reject(system):
    root, _, payload = system
    for field in ('moses_draft_id', 'moses_draft_version'):
        attempt = deepcopy(payload); attempt.pop(field)
        with pytest.raises(HTTPException) as error:
            _issue(system, payload=attempt)
        assert error.value.status_code == 422
    for version in (True, '1', 0, -1):
        with pytest.raises(ValidationError):
            po.POInput(data=payload['data'], moses_draft_id=payload['moses_draft_id'], moses_draft_version=version)
    assert not _records(root)


def test_deleted_issued_po_is_never_recreated_from_filed_draft(system):
    root, _, _ = system
    _issue(system)
    _write(root, 'pds_purchase_orders/records.json', [])
    with pytest.raises(HTTPException) as error:
        _issue(system)
    assert error.value.status_code == 409 and not _records(root)
    assert json.loads((root / 'pds_purchase_orders/sequence.json').read_text()) == {'last': 1}


def test_corrupt_existing_po_store_is_not_replaced(system):
    root, _, _ = system
    path = root / 'pds_purchase_orders/records.json'; path.parent.mkdir(); path.write_text('{broken')
    with pytest.raises(HTTPException) as error:
        _issue(system)
    assert error.value.status_code == 503 and path.read_text() == '{broken'
    assert not (root / 'pds_purchase_orders/sequence.json').exists()


def test_manual_po_creation_still_creates_separate_orders_without_moses_metadata(system):
    root, _, payload = system
    # The existing manual writer uses its own job verification contract.
    request = _request(root, role='office')
    request.app.state.calendar_store.list_jobs = lambda: json.loads((root / 'calendar_jobs.json').read_text())['jobs']
    first = po.create_order(po.POInput(data=payload['data']), request)
    second = po.create_order(po.POInput(data=payload['data']), request)
    assert first['id'] != second['id'] and first['po_number'] != second['po_number']
    assert not any(key.startswith('moses_') for key in first)
    assert len(_records(root)) == 2
