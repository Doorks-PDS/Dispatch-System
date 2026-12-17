import hashlib
import hmac
import json
from contextlib import closing
from datetime import datetime, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.middleware.sessions import SessionMiddleware
from starlette.routing import Match

from main import app
from app.routers import doorks_portals as portal


@pytest.fixture
def historical_portal(tmp_path):
    """Model a checkout issued before retirement without modifying the current app."""
    archive = FastAPI()
    archive.state.data_dir = tmp_path
    archive.add_middleware(SessionMiddleware, secret_key='only-for-isolated-portal-tests')
    archive.include_router(portal.router)
    with TestClient(archive) as client:
        yield client


@pytest.fixture
def current(tmp_path):
    # Exercise production middleware and routes without starting scheduled workers.
    original = app.state.data_dir
    app.state.data_dir = tmp_path
    try:
        with closing(TestClient(app)) as client:
            yield client
    finally:
        app.state.data_dir = original


def test_portal_home_and_login_protection(historical_portal, current):
    home = historical_portal.get('/doorks-portals/home')
    assert home.status_code == 200 and 'New Inquiry' in home.text
    assert historical_portal.get('/doorks-portals/accounts/documents').status_code == 401
    assert historical_portal.post('/doorks-portals/accounts/checkout', json={'document_id': 'abc'}).status_code == 401
    for method, path in [('GET', 'home'), ('POST', 'accounts/login'), ('GET', 'accounts/documents'),
                         ('GET', 'accounts/payments'), ('POST', 'accounts/checkout')]:
        response = current.request(method, '/doorks-portals/' + path)
        assert response.status_code == 410 and response.json()['retired'] is True


def test_password_hashing():
    h=portal._password_hash('a-long-test-password')
    assert portal._password_valid('a-long-test-password',h)
    assert not portal._password_valid('wrong',h)
    assert 'a-long-test-password' not in h


def test_stripe_webhook_rejects_unsigned(monkeypatch, current):
    monkeypatch.setenv('STRIPE_WEBHOOK_SECRET','whsec_test123')
    r = current.post('/doorks-portals/stripe/webhook', content=b'{}')
    assert r.status_code == 400


def test_retired_exports_are_unmounted_but_chat_and_reconciliation_remain(current):
    def mounted(method, path):
        scope = {'type': 'http', 'method': method, 'path': path, 'root_path': '', 'app': app}
        return any(route.matches(scope)[0] is Match.FULL for route in app.routes)

    for method, path in [('GET', '/doorks-operations/payroll/diagnostics'),
                         ('GET', '/doorks-operations/payroll/export'),
                         ('GET', '/doorks-operations/timecards/export'),
                         ('POST', '/doorks-portals/admin/inquiry-vendor-link')]:
        assert not mounted(method, path)
        assert current.request(method, path).status_code == 410
    assert mounted('POST', '/doorks-assistant/chat')
    assert mounted('POST', '/doorks-portals/stripe/webhook')


def test_stripe_paid_webhook_is_idempotent(tmp_path, monkeypatch, historical_portal, current):
    root=tmp_path/'business_workspaces'/'doorks'
    root.mkdir(parents=True)
    customer_id='customer-one'
    invoice_id='invoice-one'
    (root/'customers.json').write_text(json.dumps({'items':[{'id':customer_id,'name':'Customer One'}]}))
    (root/'estimates_invoices.json').write_text(json.dumps({'items':[{'id':invoice_id,'customer_id':customer_id,
        'document_type':'Invoice','document_number':'INV-00001','status':'Sent','amount':107.75,'paid':0}]}))
    account={'id':'account-one','email':'client@example.com','contact_name':'Client','company':'Customer One',
        'customer_id':customer_id,'status':'active','password_hash':portal._password_hash('test-password-long')}
    (root/'portal_access.json').write_text(json.dumps({'invites':[],'submissions':[],
        'payment_links':[],'notifications':[],'accounts':[account],'checkout_sessions':[],'stripe_events':[]}))
    monkeypatch.setenv('STRIPE_SECRET_KEY','sk_test_placeholder')
    monkeypatch.setenv('STRIPE_WEBHOOK_SECRET','whsec_test123')
    monkeypatch.setattr(portal,'_stripe_api',lambda endpoint,fields:{'id':'cs_test_123','url':'https://checkout.stripe.com/c/pay/cs_test_123'})
    login=historical_portal.post('/doorks-portals/accounts/login',json={'email':'client@example.com','password':'test-password-long'})
    assert login.status_code==200,login.text
    checkout=historical_portal.post('/doorks-portals/accounts/checkout',json={'document_id':invoice_id})
    assert checkout.status_code==200,checkout.text
    assert checkout.json()['url'].startswith('https://checkout.stripe.com/')
    event={'id':'evt_test_123','type':'checkout.session.completed',
           'data':{'object':{'id':'cs_test_123','payment_status':'paid','currency':'usd',
                              'amount_total':10775,'payment_intent':'pi_test_123'}}}
    raw=json.dumps(event).encode()
    timestamp=int(datetime.now(timezone.utc).timestamp())
    sig=hmac.new(b'whsec_test123',str(timestamp).encode()+b'.'+raw,hashlib.sha256).hexdigest()
    header={'stripe-signature':f't={timestamp},v1={sig}'}
    first=current.post('/doorks-portals/stripe/webhook',content=raw,headers=header)
    assert first.status_code==200,first.text
    second=current.post('/doorks-portals/stripe/webhook',content=raw,headers=header)
    assert second.status_code==200,second.text
    assert first.json()['received'] and second.json()['duplicate']
    invoice=json.loads((root/'estimates_invoices.json').read_text())['items'][0]
    assert invoice['paid']==107.75
    assert invoice['stripe_checkout_session_ids']==['cs_test_123']
    docs=historical_portal.get('/doorks-portals/accounts/documents')
    assert docs.status_code==200
    assert docs.json()['documents'][0]['balance_due']==0
    payments=historical_portal.get('/doorks-portals/accounts/payments')
    assert payments.json()['payments'][0]['amount']==107.75
