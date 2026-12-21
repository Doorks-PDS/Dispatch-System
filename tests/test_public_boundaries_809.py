"""Access policy for the public shop, learner library, PDS office and SDC.

Only the storefront, course player shells and catalog are public. A learner
sign-in grants access to that learner's library. Staff sign-in and the selected
workspace determine business access. The two sessions are independent.
"""
from http.cookies import SimpleCookie
import importlib.util
from pathlib import Path
import secrets
import shutil
import sys
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.services import staff_sessions
from test_atlas_training_787 import API, client as sample_courses, post


@pytest.fixture
def site(tmp_path, monkeypatch, sample_courses):
    """Load real routers and middleware over disposable accounts and fictional course material."""
    source = Path(__file__).resolve().parents[1]
    shell = tmp_path / 'isolated_app'
    shell.mkdir()
    shutil.copyfile(source / 'main.py', shell / 'main.py')
    for name in ('static', 'templates'):
        (shell / name).symlink_to(source / name, target_is_directory=True)
    monkeypatch.setenv('DOORKS_DATA_DIR', str(tmp_path))
    monkeypatch.setenv('DOORKS_SESSION_SECRET', secrets.token_urlsafe(48))
    monkeypatch.setenv('DOORKS_HTTPS_ONLY', 'true')
    for name in ('RENDER', 'DOORKS_BOOTSTRAP_ADMIN_PASSWORD', 'DOORKS_BOOTSTRAP_ADMIN_PIN',
                 'DOORKS_ASSISTANT_OWNER_ID', 'DOORKS_OFFICE_KEY', 'DOORKS_TECH_KEY', 'PDS_OFFICE_REPORT_PIN'):
        monkeypatch.delenv(name, raising=False)
    spec = importlib.util.spec_from_file_location('_access_policy_809', shell / 'main.py')
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    assert Path(module.app.state.data_dir).resolve() == tmp_path.resolve()
    # In-process transport without starting the production background workers.
    browser = TestClient(module.app, base_url='https://fixture.test')
    try:
        yield browser, module.app.state.users_store
    finally:
        browser.close()


def staff_password(site, role):
    browser, users = site
    pin = str(secrets.randbelow(9000) + 1000)
    password = secrets.token_urlsafe(24)
    users.create_user(username='sample-staff', name='Fixture Staff', email='', role=role, password=password, pin=pin)
    pending = browser.post('/auth/login', json={'username':'sample-staff', 'password':password})
    assert pending.is_success and pending.json()['requires_pin']
    assert not browser.get('/auth/me').json()['logged_in']
    return pin


def check_staff_denied(browser):
    for route, status in (
        ('/platforms/current',401), ('/pds/technical-documents',401),
        ('/auth/users',403), ('/pds-moses-center/access',403),
        ('/pds-office-reports/access',403), ('/doorks-assistant/atlas/chats',401),
        ('/workspaces/sdc/purchase_orders',401), ('/api/software/inquiries',401),
        ('/api/software/learning-settings',401),
    ):
        assert browser.get(route).status_code == status, route


def cookie_policy(response, name, path):
    cookie = SimpleCookie()
    for header in response.headers.get_list('set-cookie'):
        cookie.load(header)
    item = cookie[name]
    assert item['secure'] and item['httponly']
    assert item['samesite'].lower() == 'lax' and item['path'] == path


def test_public_catalog_and_learner_session_do_not_grant_staff_access(site, monkeypatch):
    browser, _ = site
    for route in ('/ui', '/software', '/software/custom', '/software/contact', '/software/learning',
                  '/learning', '/learning/course/AI101', '/api/software/packages', API+'/catalog'):
        assert browser.get(route).is_success, route
    check_staff_denied(browser)
    for route in ('/me', '/courses/AI101'):
        result = browser.get(API+route)
        assert result.status_code == 401 and 'no-store' in result.headers['cache-control']
    test_pass = secrets.token_urlsafe(24)
    monkeypatch.setenv('ATLAS_TRAINING_TEST_PASS', test_pass)
    enrollment = post(browser, '/register', {'name':'Fixture Learner','testPass':test_pass})
    assert enrollment.is_success
    cookie_policy(enrollment, 'atlas_learner_test', API)
    profile = browser.get(API+'/me')
    assert profile.is_success and profile.json()['courses'] == []
    assert 'no-store' in profile.headers['cache-control']
    assert browser.get(API+'/courses/AI101').status_code == 403
    check_staff_denied(browser)


@pytest.mark.parametrize('role', ['tech','hybrid','lead','office'])
def test_non_admin_staff_stay_in_pds_without_sdc_or_admin_grants(site, role):
    browser, _ = site
    pin = staff_password(site, role)
    check_staff_denied(browser)
    assert browser.post('/auth/login-pin', json={'pin':pin}).is_success
    assert browser.get('/pds/technical-documents').is_success
    assert browser.get('/platforms/current').json()['available'] == ['pds']
    report = browser.get('/pds-office-reports/access')
    if role == 'office':
        assert report.is_success and report.json() == {'unlocked':False}
    else:
        assert report.status_code == 403
    assert browser.post('/platforms/switch', json={'platform':'sdc'}).status_code == 403
    for route in ('/auth/users', '/pds-moses-center/access', '/workspaces/sdc/purchase_orders',
                  '/api/software/inquiries', '/api/software/learning-settings', '/doorks-assistant/atlas/chats'):
        assert browser.get(route).status_code == 403, route
    assert browser.get(API+'/me').status_code == 401


def test_admin_workspace_switch_and_logout_recheck_access(site):
    browser, _ = site
    pin = staff_password(site, 'office_admin')
    check_staff_denied(browser)
    signed_in = browser.post('/auth/login-pin', json={'pin':pin})
    assert signed_in.is_success
    cookie_policy(signed_in, 'session', '/')
    assert browser.get('/pds-moses-center/access').json() == {'unlocked':True}
    assert browser.get('/pds-office-reports/access').json() == {'unlocked':False}
    sdc = ('/workspaces/sdc/purchase_orders','/api/software/inquiries','/api/software/learning-settings')
    for route in sdc:
        assert browser.get(route).status_code == 403, route
    assert browser.post('/platforms/switch', json={'platform':'sdc'}).is_success
    for route in sdc:
        assert browser.get(route).is_success, route
    assert browser.get(API+'/me').status_code == 401
    for route in ('/pds-moses-center/access','/pds-office-reports/access','/pds/technical-documents'):
        assert browser.get(route).status_code == 403, route
    assert browser.post('/auth/logout').is_success
    check_staff_denied(browser)
    assert browser.get('/software/learning').is_success


def test_idle_lock_is_applied_before_private_views_even_after_browsing_catalog(site, monkeypatch):
    browser, _ = site
    clock = [int(time.time())]
    monkeypatch.setattr(staff_sessions, 'time', SimpleNamespace(time=lambda:clock[0]))
    pin = staff_password(site, 'office_admin')
    assert browser.post('/auth/login-pin', json={'pin':pin}).is_success
    assert browser.get('/pds-moses-center/access').is_success
    clock[0] += staff_sessions.IDLE - 1
    assert browser.get('/software/learning').is_success
    clock[0] += 1
    check_staff_denied(browser)
    assert not browser.get('/auth/me').json()['logged_in']
