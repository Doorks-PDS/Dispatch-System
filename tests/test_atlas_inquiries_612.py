"""Short Atlas inquiries keep durable leads and the existing intake safeguards."""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.routers import doorks_storefront as storefront

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def intake(tmp_path):
    app = FastAPI()
    app.state.data_dir = tmp_path
    app.state.project_root = ROOT

    @app.middleware('http')
    async def test_session(request, call_next):
        role = request.headers.get('x-test-role')
        request.state.auth_user = {'id': 'atlas-test-admin'} if role else None
        request.state.auth_role = role
        request.scope['session'] = {'active_platform': request.headers.get('x-test-platform', 'sdc')}
        return await call_next(request)

    app.include_router(storefront.router)
    with TestClient(app) as client:
        yield client, tmp_path / 'business_workspaces' / 'sdc' / 'software_leads.json'


def inquiry(**fields):
    return {'company': 'Synthetic Service Team', 'contact': 'Sample Contact',
            'email': 'synthetic@example.test', **fields}


def test_three_required_fields_save_in_existing_private_queue(intake):
    client, path = intake
    response = client.post('/api/software/inquiries', json=inquiry())
    assert response.status_code == 201, response.text
    record = json.loads(path.read_text())[0]
    assert record['id'].startswith(response.json()['reference'])
    assert record['company'] == 'Synthetic Service Team'
    assert record['contact'] == 'Sample Contact'
    assert record['email'] == 'synthetic@example.test'
    assert record['package'] == ''
    assert record['status'] == 'New'
    assert record['source'] == 'public_software_storefront'
    assert record['created_at']
    assert not (path.parent.parent / 'pds').exists()

    assert client.get('/api/software/inquiries').status_code == 401
    assert client.get('/api/software/inquiries', headers={'x-test-role': 'tech'}).status_code == 403
    assert client.get('/api/software/inquiries', headers={
        'x-test-role': 'office_admin', 'x-test-platform': 'pds'}).status_code == 403
    saved = client.get('/api/software/inquiries', headers={'x-test-role': 'office_admin'})
    assert saved.status_code == 200
    assert saved.json()['items'][0]['id'] == record['id']


@pytest.mark.parametrize('package', ['', 'Basic', 'Platinum', 'Premium', 'Personalized'])
def test_legacy_and_new_submissions_preserve_optional_details(intake, package):
    client, path = intake
    payload = inquiry(package=package, company='  Sample Company  ', phone='  555-0100  ',
                      company_website='https://example.test',
                      notes='Bring our customer and supplier records into the new workflow.',
                      utm_source='newsletter', utm_medium='email', utm_campaign='workflow_demo',
                      landing_page='/software?utm_source=newsletter')
    response = client.post('/api/software/inquiries', json=payload)
    assert response.status_code == 201, response.text
    record = json.loads(path.read_text())[0]
    assert record['package'] == package
    assert record['company'] == 'Sample Company' and record['phone'] == '555-0100'
    for field in ('notes', 'company_website', 'utm_source', 'utm_medium', 'utm_campaign', 'landing_page'):
        assert record[field] == payload[field]


@pytest.mark.parametrize(('fields', 'status'), [
    ({'company': '   '}, 400), ({'contact': '   '}, 400),
    ({'email': 'not-an-email'}, 400), ({'package': 'Unknown'}, 400),
    ({'company_website': 'javascript:alert(1)'}, 400),
    ({'company_website': 'https://user:password@example.test'}, 400),
    ({'notes': 'bad\x00value'}, 400), ({'notes': 'x' * 2001}, 422),
    ({'contact': 'x' * 121}, 422), ({'company': 'x' * 161}, 422),
])
def test_invalid_fields_do_not_create_leads(intake, fields, status):
    client, path = intake
    response = client.post('/api/software/inquiries', json=inquiry(**fields))
    assert response.status_code == status
    assert not path.exists()


@pytest.mark.parametrize('missing', ['company', 'contact', 'email'])
def test_contact_fields_cannot_be_omitted(intake, missing):
    client, path = intake
    payload = inquiry()
    payload.pop(missing)
    assert client.post('/api/software/inquiries', json=payload).status_code == 422
    assert not path.exists()


def test_honeypot_and_retry_do_not_add_extra_records(intake):
    client, path = intake
    blocked = client.post('/api/software/inquiries', json=inquiry(website='bot-input'))
    assert blocked.status_code == 201 and not path.exists()
    first = client.post('/api/software/inquiries', json=inquiry())
    retry = client.post('/api/software/inquiries', json=inquiry(package=''))
    assert retry.status_code == 201
    assert retry.json()['duplicate'] is True
    assert retry.json()['reference'] == first.json()['reference']
    assert len(json.loads(path.read_text())) == 1


@pytest.mark.parametrize('changes', [
    {'notes': 'A second workflow to discuss.'},
    {'contact': 'Another Contact'},
    {'phone': '555-0200'},
    {'company_website': 'https://example.test/new-business'},
    {'notes': 'First workflow.\n\nSecond workflow.'},
])
def test_changed_inquiry_content_gets_a_new_reference(intake, changes):
    client, path = intake
    original = inquiry(notes='First workflow.\nSecond workflow.',
                       phone='555-0100', company_website='https://example.test')
    first = client.post('/api/software/inquiries', json=original)
    second = client.post('/api/software/inquiries', json={**original, **changes})
    assert first.status_code == second.status_code == 201
    assert second.json()['reference'] != first.json()['reference']
    assert not second.json().get('duplicate')
    records = json.loads(path.read_text())
    assert len(records) == 2
    for field, value in changes.items():
        assert records[0][field] == original[field]
        assert records[1][field] == value


def test_identical_normalized_retry_ignores_changed_attribution(intake):
    client, path = intake
    original = inquiry(notes='First workflow.\nSecond workflow.', contact='Sample Contact',
                       phone='555-0100', company_website='https://example.test',
                       utm_source='newsletter', landing_page='/software?utm_source=newsletter')
    first = client.post('/api/software/inquiries', json=original)
    before = path.read_bytes()
    retry = client.post('/api/software/inquiries', json={
        **original, 'company': '  SYNTHETIC SERVICE TEAM  ', 'email': ' SYNTHETIC@EXAMPLE.TEST ',
        'contact': ' Sample Contact ', 'phone': ' 555-0100 ', 'package': ' ',
        'notes': '\nFirst workflow.\nSecond workflow.\n',
        'utm_source': 'direct', 'landing_page': '/software',
    })
    assert retry.status_code == 201
    assert retry.json()['duplicate'] is True
    assert retry.json()['reference'] == first.json()['reference']
    assert path.read_bytes() == before


def test_legacy_missing_optional_fields_still_match_identical_retry(intake):
    client, path = intake
    first = client.post('/api/software/inquiries', json=inquiry())
    records = json.loads(path.read_text())
    for field in ('package', 'phone', 'company_website', 'notes'):
        records[0].pop(field)
    path.write_text(json.dumps(records))
    before = path.read_bytes()
    retry = client.post('/api/software/inquiries', json=inquiry())
    assert retry.status_code == 201
    assert retry.json()['duplicate'] is True
    assert retry.json()['reference'] == first.json()['reference']
    assert path.read_bytes() == before


def test_same_content_outside_retry_window_creates_another_inquiry(intake):
    client, path = intake
    first = client.post('/api/software/inquiries', json=inquiry())
    records = json.loads(path.read_text())
    records[0]['created_at'] = (datetime.now(timezone.utc) - timedelta(minutes=3)).isoformat()
    path.write_text(json.dumps(records))
    second = client.post('/api/software/inquiries', json=inquiry())
    assert second.status_code == 201 and not second.json().get('duplicate')
    assert second.json()['reference'] != first.json()['reference']
    assert len(json.loads(path.read_text())) == 2


def test_short_inquiries_retain_email_rate_limit_and_retry_reference(intake):
    client, path = intake
    for count in range(5):
        response = client.post('/api/software/inquiries', json=inquiry(company=f'Sample Company {count}'))
        assert response.status_code == 201
    before = path.read_bytes()
    assert client.post('/api/software/inquiries', json=inquiry(company='One Too Many')).status_code == 429
    assert path.read_bytes() == before
    retry = client.post('/api/software/inquiries', json=inquiry(company='Sample Company 4'))
    assert retry.status_code == 201 and retry.json()['duplicate'] is True
    assert path.read_bytes() == before


@pytest.mark.parametrize('stored', [b'{broken', b'{"unexpected":"shape"}'])
def test_unreadable_existing_leads_are_never_replaced(intake, stored):
    client, path = intake
    path.parent.mkdir(parents=True)
    path.write_bytes(stored)
    response = client.post('/api/software/inquiries', json=inquiry())
    assert response.status_code == 500
    assert path.read_bytes() == stored


def test_public_legacy_catalog_url_exposes_no_retired_tiers(intake):
    client, path = intake
    response = client.get('/api/software/packages')
    assert response.status_code == 200
    assert response.json()['packages'] == []
    assert response.json()['inquiry_url'] == '/software#lead'
    for old_offer in ('Basic', 'Platinum', 'Premium', '$3,000', '$5,000', '$7,500'):
        assert old_offer not in response.text
    assert not path.exists()


def test_onsite_training_inquiry_reaches_sales_as_a_workshop(intake):
    client, path = intake
    notes = 'Sacramento office, 12 staff. We want to shorten customer follow-ups.'
    submitted = client.post('/api/software/inquiries', json=inquiry(package='On-site AI training', notes=notes))
    assert submitted.status_code == 201
    lead = json.loads(path.read_text())[0]
    assert lead['notes'] == notes and lead['package'] == 'On-site AI training'
    admin = {'x-test-role': 'office_admin'}
    proposal = client.get(f"/api/software/inquiries/{lead['id']}/proposal", headers=admin)
    assert proposal.status_code == 200
    assert 'Atlas Learning proposal' in proposal.text and 'location, travel' in proposal.text
    assert 'To be confirmed' in proposal.text
