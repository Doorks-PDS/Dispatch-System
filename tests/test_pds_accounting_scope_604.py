"""Actual HTTP regression for PDS accounting after switching to SDC."""
from __future__ import annotations

import json

from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
import pytest
from starlette.middleware.sessions import SessionMiddleware

from app.routers import accounting, platforms


def snapshot(root):
    return {str(path.relative_to(root)): (path.read_bytes(), path.stat().st_mtime_ns)
            for path in root.rglob('*') if path.is_file()}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv('DOORKS_ACCOUNTING_PIN', '604-test-pin')
    app = FastAPI()
    app.state.data_dir = str(tmp_path)
    app.state.project_root = str(tmp_path)

    def require_key(key=None):
        raise HTTPException(401, 'Login required')

    app.state.require_key = require_key

    @app.middleware('http')
    async def auth(request: Request, call_next):
        role = request.headers.get('x-test-role', 'office_admin')
        request.state.auth_user = None if role == 'anonymous' else {'id': 'u1', 'name': 'Test staff'}
        request.state.auth_role = None if role == 'anonymous' else role
        return await call_next(request)

    app.add_middleware(SessionMiddleware, secret_key='isolated-pds-accounting-scope-604')
    app.include_router(platforms.router)
    app.include_router(accounting.router)

    @app.get('/__select__')
    def select(request: Request, platform: str = 'pds'):
        if platform == 'missing':
            request.session.pop('active_platform', None)
        else:
            request.session['active_platform'] = platform
        return dict(request.session)

    @app.get('/__context__')
    def context(request: Request):
        return dict(request.session)

    base = tmp_path / 'accounting'
    (base / 'attachments').mkdir(parents=True)
    (base / 'attachments' / 'original.png').write_bytes(b'\x89PNG\r\n\x1a\nprivate PDS fixture')
    for kind in ('receiving', 'receivables', 'statements'):
        row = {'id': 'pds-' + kind, 'notes': 'PDS private accounting fixture',
               'attachment': 'original.png', 'original_filename': 'original.png'}
        (base / (kind + '.json')).write_text(json.dumps([row]))
    with TestClient(app) as value:
        value.root = tmp_path
        value.get('/__select__')
        yield value


def unlock(client, role='office_admin'):
    response = client.post('/accounting/unlock', headers={'x-test-role': role},
                           json={'pin': '604-test-pin'})
    assert response.status_code == 200, response.text


def test_unlocked_pds_accounting_read_export_and_original_are_denied_in_sdc(client):
    unlock(client)
    assert client.post('/platforms/switch', json={'platform': 'sdc'}).status_code == 200
    before = snapshot(client.root)
    for kind in ('receiving', 'receivables', 'statements'):
        for suffix in ('', '/export.csv', '/pds-' + kind + '/file'):
            response = client.get('/accounting/' + kind + suffix)
            assert response.status_code == 403, (kind, suffix, response.text)
            assert 'PDS workspace' in response.json()['detail']
            assert 'private accounting fixture' not in response.text
    assert snapshot(client.root) == before
    # The independent PIN session is retained but only usable after selecting PDS.
    assert client.post('/platforms/switch', json={'platform': 'pds'}).status_code == 200
    assert client.get('/accounting/access').json()['unlocked'] is True
    assert client.get('/accounting/receiving').json()['items'][0]['id'] == 'pds-receiving'
    assert client.get('/accounting/receiving/pds-receiving/file').status_code == 200


def test_sdc_cannot_mutate_extract_attach_or_change_pds_pin_session(client):
    unlock(client)
    client.post('/platforms/switch', json={'platform': 'sdc'})
    before, session = snapshot(client.root), client.get('/__context__').json()
    for kind in ('receiving', 'receivables', 'statements'):
        requests = [
            ('POST', '/accounting/' + kind, {'json': {}}),
            ('PATCH', '/accounting/' + kind + '/pds-' + kind, {'json': {}}),
            ('DELETE', '/accounting/' + kind + '/pds-' + kind, {}),
            ('POST', '/accounting/' + kind + '/pds-' + kind + '/file',
             {'files': {'file': ('denied.pdf', b'%PDF-1.4 denied', 'application/pdf')}}),
            ('POST', '/accounting/' + kind + '/extract',
             {'files': {'file': ('denied.pdf', b'%PDF-1.4 denied', 'application/pdf')}}),
        ]
        for method, path, kwargs in requests:
            response = client.request(method, path, **kwargs)
            assert response.status_code == 403, (method, path, response.text)
            assert 'PDS workspace' in response.json()['detail']
    assert client.get('/accounting/access').status_code == 403
    assert client.post('/accounting/unlock', json={'pin': '604-test-pin'}).status_code == 403
    assert client.post('/accounting/lock').status_code == 403
    assert client.get('/__context__').json() == session
    assert snapshot(client.root) == before


@pytest.mark.parametrize('role', ['office', 'office_admin'])
def test_pds_office_roles_keep_pin_gated_read_and_write_access(client, role):
    headers = {'x-test-role': role}
    assert client.get('/accounting/access', headers=headers).json()['unlocked'] is False
    assert client.get('/accounting/receiving', headers=headers).status_code == 403
    assert client.post('/accounting/unlock', headers=headers, json={'pin': 'wrong'}).status_code == 403
    unlock(client, role)
    response = client.post('/accounting/receiving', headers=headers,
                           json={'supplier': 'Allowed PDS supplier', 'lines': [], 'notes': 'Saved in PDS'})
    assert response.status_code == 200, response.text
    assert client.get('/accounting/receiving', headers=headers).status_code == 200
    assert client.post('/accounting/lock', headers=headers).status_code == 200
    assert client.get('/accounting/receiving', headers=headers).status_code == 403


@pytest.mark.parametrize('role,expected', [('anonymous',401),('tech',403),('lead',403),('admin',403)])
def test_existing_login_and_role_checks_remain_in_force(client, role, expected):
    unlock(client)
    headers = {'x-test-role': role}
    before = snapshot(client.root)
    assert client.get('/accounting/receiving', headers=headers).status_code == expected
    assert client.post('/accounting/unlock', headers=headers, json={'pin': '604-test-pin'}).status_code == expected
    assert client.post('/accounting/receiving', headers=headers, json={}).status_code == expected
    assert snapshot(client.root) == before


@pytest.mark.parametrize('platform', ['sdc', 'doorks', 'missing', 'unexpected'])
def test_pds_selection_is_required_even_with_valid_pin_session(client, platform):
    unlock(client)
    client.get('/__select__', params={'platform': platform})
    before = snapshot(client.root)
    assert client.get('/accounting/receivables').status_code == 403
    assert client.post('/accounting/unlock', json={'pin': '604-test-pin'}).status_code == 403
    assert snapshot(client.root) == before
