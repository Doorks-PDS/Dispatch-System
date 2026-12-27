"""Employee email identity review and To/CC selection, with no external sends."""
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
import json
import subprocess
import sys
import threading
from types import SimpleNamespace

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from app.routers import employees
from app.services import moses_pds_document_email as delivery
from app.services import pds_staff_email_613 as staff
from app.services import employees_store as employee_module
from test_moses_569_technician_review import context, mail_identity


class FileStore:
    def __init__(self, path, rows):
        self.path = path
        self.saved = 0
        path.write_text(json.dumps({'version': 1, 'metadata': {'keep': True}, 'items': rows}))

    def list(self):
        pytest.fail('Read-only directory must not use a store method that may backfill')

    def list_users(self):
        pytest.fail('Read-only directory must not use a store method that may backfill')

    def _save(self, payload):
        self.saved += 1
        self.path.write_text(json.dumps(payload))


def roster(tmp_path, rows, users=None, role='office_admin', platform='pds'):
    store = FileStore(tmp_path / 'employees.json', deepcopy(rows))
    if users is None:
        users = [dict(id='login-'+r['id'],name=r['name'],email=r.get('email',''),role=r.get('role','tech'),active=r.get('active',True)) for r in rows]
    logins = FileStore(tmp_path / 'users.json', deepcopy(list(users)))
    request = SimpleNamespace(state=SimpleNamespace(auth_user={'id': 'actor'}, auth_role=role),
        session={'active_platform': platform},
        app=SimpleNamespace(state=SimpleNamespace(employees_store=store, users_store=logins)))
    return request, store, logins


def test_nine_authorized_defaults_exact_aliases_and_read_only_preview(tmp_path):
    names = ['Jason Brewster', 'Dave Cresswell', 'Nicholas Serrano', 'Steven Carpenter',
             'Drew Watson', 'Aurelio Valvez', 'Victoria Williamson', 'Caleb Sample', 'Richard Ebert']
    rows = [{'id': str(i), 'name': name, 'email': '', 'role': 'tech', 'password': 'private'} for i, name in enumerate(names)]
    request, store, logins = roster(tmp_path, rows)
    before = (store.path.read_bytes(), logins.path.read_bytes())
    review = staff.directory(request, review=True)
    assert review['ready_count'] == 9
    assert review['items'] == []  # Suggestions are never automatically recipients.
    assert {row['email'] for row in review['suggestions']} == {
        'jason@prioritydoors.com', 'service@prioritydoors.com', 'estimates@prioritydoors.com',
        'steve@prioritydoors.com', 'drew@prioritydoors.com', 'aurelio@prioritydoors.com',
        'office@prioritydoors.com', 'caleb@prioritydoors.com', 'richard@prioritydoors.com'}
    assert 'password' not in json.dumps(review)
    assert before == (store.path.read_bytes(), logins.path.read_bytes())
    result = staff.apply_provided(request, review['fingerprint'])
    assert result['count'] == 9 and result['sent'] is False
    saved = json.loads(store.path.read_text())
    assert saved['metadata'] == {'keep': True}
    assert [row['name'] for row in saved['items']] == names
    assert all(row['password'] == 'private' for row in saved['items'])
    assert logins.path.read_bytes() == before[1] and logins.saved == 0
    after = staff.directory(request, review=True)
    assert after['ready_count'] == 0 and after['count'] == 9
    assert staff.apply_provided(request, after['fingerprint'])['count'] == 0
    assert store.saved == 1


def test_ambiguous_caleb_different_email_and_unstated_surname_are_preserved(tmp_path):
    rows = [
        {'id': 'j', 'name': 'Jason Brewster', 'email': 'other@example.com'},
        {'id': 'a', 'name': 'Aurelio Valdez', 'email': ''},
        {'id': 'c1', 'name': 'Caleb One', 'email': ''},
        {'id': 'c2', 'name': 'Caleb Two', 'email': ''},
        {'id': 'v', 'name': 'Victoria Williamson', 'email': '', 'active': False},
    ]
    request, store, _ = roster(tmp_path, rows)
    review = staff.directory(request, review=True)
    by_name = {row['name']: row for row in review['suggestions']}
    assert by_name['Jason Brewster']['state'] == 'different'
    assert by_name['Aurelio Valvez']['state'] == 'unmatched'
    assert by_name['Caleb']['state'] == 'ambiguous'
    assert by_name['Victoria Williamson']['state'] == 'review'
    assert staff.apply_provided(request, review['fingerprint'])['count'] == 0
    assert store.saved == 0
    assert json.loads(store.path.read_text())['items'] == rows


def test_unique_login_fallback_and_conflict_do_not_overwrite_login_identity(tmp_path):
    rows = [{'id': 'd', 'name': 'Dave Cresswell', 'email': ''},
            {'id': 'j', 'name': 'Jason Brewster', 'email': 'employee@example.com'}]
    users = [{'id': 'ud', 'name': 'David Cresswell', 'email': 'saved@example.com', 'password_hash': 'private'},
             {'id': 'uj', 'name': 'Jason Brewster', 'email': 'login@example.com'}]
    request, store, logins = roster(tmp_path, rows, users)
    before = logins.path.read_bytes()
    review = staff.directory(request, review=True)
    assert {row['email'] for row in review['items']} == {'saved@example.com', 'employee@example.com'}
    assert all(row['state'] == 'different' for row in review['suggestions'] if row['employee_id'] in ('d', 'j'))
    staff.update_email(request, 'd', 'service@prioritydoors.com', '')
    assert logins.path.read_bytes() == before
    assert json.loads(store.path.read_text())['items'][0]['name'] == 'Dave Cresswell'
    assert staff.directory(request)['items'][0]['email'] == 'service@prioritydoors.com'


def test_duplicate_names_do_not_pick_one_and_inactive_staff_are_not_suggested(tmp_path):
    rows = [{'id': 's1', 'name': 'Stephen Carpenter', 'email': ''},
            {'id': 's2', 'name': 'Steven Carpenter', 'email': ''},
            {'id': 'd', 'name': 'Drew Watson', 'email': 'drew@prioritydoors.com'}]
    request, _, _ = roster(tmp_path, rows, [{'id': 'u', 'name': 'Drew Watson', 'email': 'drew@prioritydoors.com', 'active': False}])
    review = staff.directory(request, review=True)
    assert next(row for row in review['suggestions'] if row['name'].startswith('Stephen'))['state'] == 'ambiguous'
    assert review['items'] == []


def test_stale_review_and_stale_field_block_writes(tmp_path):
    request, store, _ = roster(tmp_path, [{'id': 'j', 'name': 'Jason Brewster', 'email': ''}])
    fingerprint = staff.directory(request, review=True)['fingerprint']
    staff.update_email(request, 'j', 'saved@example.com', '')
    before = store.path.read_bytes()
    for operation in (lambda: staff.apply_provided(request, fingerprint),
                      lambda: staff.update_email(request, 'j', 'jason@prioritydoors.com', '')):
        with pytest.raises(HTTPException) as exc:
            operation()
        assert exc.value.status_code == 409
    assert store.path.read_bytes() == before


@pytest.mark.parametrize('address', ['Alice <jason@prioritydoors.com>', 'a@example.com\r\nBcc:evil@example.com',
                                      'a@example.com;b@example.com', 'invalid', 'a b@example.com'])
def test_employee_email_requires_one_exact_address(tmp_path, address):
    request, store, _ = roster(tmp_path, [{'id': 'j', 'name': 'Jason Brewster', 'email': ''}])
    with pytest.raises(HTTPException) as exc:
        staff.update_email(request, 'j', address, '')
    assert exc.value.status_code == 422 and store.saved == 0


@pytest.mark.parametrize('role,platform,status', [('tech', 'pds', 403), ('office', 'pds', 403),
                                              ('office_admin', 'sdc', 403)])
def test_admin_edit_and_workspace_boundaries(tmp_path, role, platform, status):
    request, store, _ = roster(tmp_path, [], role=role, platform=platform)
    for operation in (lambda: staff.directory(request, review=True),
                      lambda: staff.apply_provided(request, '0' * 64),
                      lambda: staff.update_email(request, 'j', 'jason@prioritydoors.com', '')):
        with pytest.raises(HTTPException) as exc:
            operation()
        assert exc.value.status_code == status
    assert store.saved == 0


def test_corrupt_employee_file_is_not_repaired_or_overwritten(tmp_path):
    request, store, _ = roster(tmp_path, [])
    store.path.write_text('{')
    for operation in (lambda: staff.directory(request),
                      lambda: staff.apply_provided(request, '0' * 64),
                      lambda: staff.update_email(request, 'j', 'jason@prioritydoors.com', '')):
        with pytest.raises(HTTPException) as exc:
            operation()
        assert exc.value.status_code == 503
    assert store.path.read_text() == '{' and store.saved == 0


@pytest.mark.parametrize('kind', ['estimate', 'invoice'])
def test_document_preview_and_office_proposal_offer_saved_staff_without_auto_cc(tmp_path, monkeypatch, kind):
    request, _, document = context(tmp_path, role='office', kind=kind)
    staff_dir = tmp_path / 'staff'; staff_dir.mkdir()
    holder, _, _ = roster(staff_dir, [
        {'id': 'j', 'name': 'Jason Brewster', 'email': 'jason@prioritydoors.com'},
        {'id': 'd', 'name': 'Drew Watson', 'email': 'drew@prioritydoors.com'},
        {'id': 'n', 'name': 'Nicholas Serrano', 'email': ''}])
    request.app.state.employees_store = holder.app.state.employees_store
    request.app.state.users_store = holder.app.state.users_store
    monkeypatch.setattr(delivery, 'identity', mail_identity)
    preview = delivery.preview(request, kind, document['number'])
    archive='estimates@prioritydoors.com' if kind=='estimate' else 'invoice@prioritydoors.com'
    assert preview['cc_recipients'] == [archive]
    assert preview['to_recipients'] == ['customer@example.com']
    assert {row['email'] for row in preview['available_staff_recipients']} == {'jason@prioritydoors.com', 'drew@prioritydoors.com'}
    assert preview['available_recipients'][0]['email'] == 'customer@example.com'
    result = delivery.propose(request, kind, document['number'], {
        'to': 'customer@example.com; JASON@prioritydoors.com',
        'cc': 'jason@prioritydoors.com; drew@prioritydoors.com; DREW@prioritydoors.com'})['proposal']
    assert result['to_recipients'] == ['customer@example.com', 'JASON@prioritydoors.com']
    assert result['cc_recipients'] == ['drew@prioritydoors.com',archive]
    assert not result['requires_office_review'] and result['state'] == 'pending'
    request.state.auth_role='tech'
    with pytest.raises(HTTPException) as exc:
        delivery.decide(request, result['id'], True)
    assert exc.value.status_code == 403
    with pytest.raises(HTTPException) as exc:
        delivery.propose(request, kind, document['number'], {'to': 'outsider@example.com'})
    assert exc.value.status_code == 403


def test_read_only_route_and_strict_admin_email_edit(tmp_path):
    holder, store, logins = roster(tmp_path, [{'id': 'j', 'name': 'Jason Brewster', 'email': ''}])
    app = FastAPI(); app.include_router(employees.router)
    app.state.employees_store = store; app.state.users_store = logins
    @app.middleware('http')
    async def auth(request, call_next):
        request.state.auth_user = {'id': 'actor'} if request.headers.get('x-test-role') else None
        request.state.auth_role = request.headers.get('x-test-role')
        request.scope['session'] = {'active_platform': request.headers.get('x-test-platform', 'pds')}
        return await call_next(request)
    with TestClient(app) as client:
        assert client.get('/employees/email-directory').status_code == 401
        assert client.get('/employees/email-directory', headers={'x-test-role': 'tech'}).status_code == 200
        assert client.get('/employees/email-directory/review', headers={'x-test-role': 'tech'}).status_code == 403
        headers = {'x-test-role': 'office_admin'}
        preview = client.get('/employees/email-directory/review', headers=headers).json()
        assert store.saved == 0
        assert client.put('/employees/email-directory/j', headers=headers,
            json={'email': 'jason@prioritydoors.com', 'expected_email': '', 'name': 'Changed'}).status_code == 422
        assert client.post('/employees/email-directory/apply-provided', headers=headers,
            json={'fingerprint': preview['fingerprint']}).json()['count'] == 1
        assert client.put('/employees/email-directory/j', headers={'x-test-role': 'tech'},
            json={'email': 'other@example.com', 'expected_email': 'jason@prioritydoors.com'}).status_code == 403
        assert client.get('/employees/email-directory', headers=headers | {'x-test-platform': 'sdc'}).status_code == 403
    assert json.loads(store.path.read_text())['items'][0]['name'] == 'Jason Brewster'


@pytest.mark.parametrize('operation', ['list', 'update', 'create', 'delete'])
def test_legacy_employee_transaction_and_email_edit_do_not_overwrite_each_other(tmp_path, monkeypatch, operation):
    monkeypatch.setattr(employee_module, 'bootstrap_data_file', lambda root, name: tmp_path / name)
    ordinary = employee_module.EmployeesStore(tmp_path)
    ordinary._save({'version': 1, 'metadata': {'keep': True}, 'items': [
        {'id': 'j', 'name': 'Jason Brewster', 'email': '', 'phone': 'old-phone',
         'password': 'keep-credential', 'scheduling_profile': {'keep': True}},
        {'id': 'remove-me', 'name': 'Another Employee', 'email': ''},
    ]})
    email_store = employee_module.EmployeesStore(tmp_path)  # A separate instance of the same file.
    request = SimpleNamespace(state=SimpleNamespace(auth_user={'id': 'actor'}, auth_role='office_admin'),
        session={'active_platform': 'pds'}, app=SimpleNamespace(state=SimpleNamespace(employees_store=email_store)))
    read_before_write, release_write, email_started, email_done = (threading.Event() for _ in range(4))
    original_write = employee_module._write_json

    def paused_write(path, payload):
        rows = payload['items']
        target = next(row for row in rows if row['id'] == 'j')
        final_legacy_write = (operation == 'list'
            or operation == 'update' and target['phone'] == 'new-phone'
            or operation == 'create' and any(row['name'] == 'Added Employee' for row in rows)
            or operation == 'delete' and not any(row['id'] == 'remove-me' for row in rows))
        if threading.current_thread().name == 'legacy-worker' and final_legacy_write and not read_before_write.is_set():
            read_before_write.set()
            assert release_write.wait(4), 'Concurrent transaction test did not release the legacy write'
        original_write(path, payload)

    if operation == 'list':
        # Ordinary reads no longer write. Exercise the concurrent read-repair
        # path with a restored, pre-consolidation employee directory.
        old = json.loads(ordinary.path.read_text())
        old["items"][0]["role"] = "lead"
        ordinary.path.write_text(json.dumps(old))
    monkeypatch.setattr(employee_module, '_write_json', paused_write)
    def legacy():
        threading.current_thread().name = 'legacy-worker'
        if operation == 'list':
            return ordinary.list()  # Existing read-repair writes are protected too.
        if operation == 'update':
            return ordinary.update('j', {'phone': 'new-phone'})
        if operation == 'create':
            return ordinary.create({'name': 'Added Employee'})
        return ordinary.delete('remove-me')

    def email():
        threading.current_thread().name = 'email-worker'
        email_started.set()
        try:
            return staff.update_email(request, 'j', 'jason@prioritydoors.com', '')
        finally:
            email_done.set()

    with ThreadPoolExecutor(max_workers=2) as pool:
        legacy_result = pool.submit(legacy)
        assert read_before_write.wait(4)
        email_result = pool.submit(email)
        assert email_started.wait(4)
        try:
            assert not email_done.wait(.05), 'Email write bypassed the existing employee transaction'
        finally:
            release_write.set()
        legacy_result.result(timeout=4)
        assert email_result.result(timeout=4)['ok']
    saved = json.loads(ordinary.path.read_text())
    person = next(row for row in saved['items'] if row['id'] == 'j')
    if operation == 'list':
        assert person['role'] == 'tech'
        assert saved['field_role_history_813'] == [{'id': 'j', 'role': 'lead'}]
    assert person['email'] == 'jason@prioritydoors.com'
    assert person['phone'] == ('new-phone' if operation == 'update' else 'old-phone')
    assert person['password'] == 'keep-credential' and person['scheduling_profile'] == {'keep': True}
    assert saved['metadata'] == {'keep': True}
    assert any(row['name'] == 'Added Employee' for row in saved['items']) == (operation == 'create')
    assert any(row['id'] == 'remove-me' for row in saved['items']) == (operation != 'delete')


def test_employee_transaction_uses_same_file_lock_across_processes(tmp_path):
    path = tmp_path / 'employees.json'
    path.write_text('{"version":1,"items":[]}')
    script = '''from pathlib import Path
import sys
from app.services.employees_store import employee_transaction
print("started", flush=True)
with employee_transaction(Path(sys.argv[1])):
    print("acquired", flush=True)
'''
    process = None
    try:
        with employee_module.employee_transaction(path):
            # Nested same-thread acquisition is intentional and must not deadlock.
            with employee_module.employee_transaction(path):
                process = subprocess.Popen([sys.executable, '-c', script, str(path)],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                assert process.stdout.readline().strip() == 'started'
                with pytest.raises(subprocess.TimeoutExpired):
                    process.communicate(timeout=.05)
        stdout, stderr = process.communicate(timeout=4)
        assert process.returncode == 0, stderr
        assert 'acquired' in stdout
    finally:
        if process is not None and process.poll() is None:
            process.kill()
            process.communicate(timeout=4)
