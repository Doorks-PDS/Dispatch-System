"""Public storefront and staff origin policy, using the application in a local fixture."""
from unittest.mock import Mock

import pytest
from app.services import public_boundary
from test_public_boundaries_809 import site, sample_courses, staff_password
from test_atlas_public_chat_612 import public_chat


def test_public_pages_do_not_use_or_renew_employee_identity(site,monkeypatch,tmp_path,public_chat):
    browser,users=site
    (tmp_path / "parts_catalog.json").write_text('{"items":[]}', encoding="utf-8")
    pin=staff_password(site,'office_admin')
    assert browser.post('/auth/login-pin',json={'pin':pin}).is_success
    get_user=Mock(wraps=users.get_by_id)
    monkeypatch.setattr(users,'get_by_id',get_user)
    for route in ('/saddleback/doors','/software','/software/learning','/software/custom',
                  '/software/contact','/learning','/learning/business','/static/atlas_courses/business.html',
                  '/pds-parts','/pds-parts/residential'):
        response=browser.get(route,headers={'Sec-Fetch-Mode':'navigate'})
        assert response.is_success and not response.headers.get('set-cookie')
        policy=response.headers['content-security-policy']
        scripts=next(x for x in policy.split(';') if x.strip().startswith('script-src'))
        assert "'unsafe-inline'" not in scripts and "'unsafe-eval'" not in scripts
        assert "frame-ancestors 'self'" in policy
        assert response.headers['x-content-type-options']=='nosniff'
        assert response.headers['referrer-policy']=='no-referrer'
    for route in ('/api/software/packages','/api/atlas-learning/catalog','/pds-parts/api/catalog'):
        assert browser.get(route).is_success
    response=browser.post('/doorks-assistant/public/atlas-chat',json={'message':'Tell me about Atlas Learning'})
    assert response.is_success and response.json()['scope']=='public_product_only'
    get_user.assert_not_called()
    status=browser.get('/auth/me')
    assert status.json()['logged_in'] and 'no-store' in status.headers['cache-control']
    assert get_user.called
    assert browser.get('/api/software/inquiries').status_code==403
    assert browser.post('/platforms/switch',json={'platform':'sdc'},headers={
        'origin':'https://fixture.test','sec-fetch-site':'same-origin'}).is_success
    leads=browser.get('/api/software/inquiries')
    assert leads.is_success and 'no-store' in leads.headers['cache-control']


@pytest.mark.parametrize('site_header,origin,blocked',[
    ('same-origin','https://office.test',False),
    ('cross-site','https://shop.example.test',True),
    ('same-site','https://catalog.office.test',True),
    ('','https://shop.example.test',True),
    ('','https://office.test',False),
    ('','',False),
])
def test_browser_origin_policy(site_header,origin,blocked,monkeypatch):
    monkeypatch.setenv('RENDER','true')
    headers=[(b'host',b'office.test')]
    if site_header:headers.append((b'sec-fetch-site',site_header.encode()))
    if origin:headers.append((b'origin',origin.encode()))
    assert public_boundary.foreign_write(dict(method='POST',scheme='http',headers=headers)) is blocked
