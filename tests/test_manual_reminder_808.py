"""Manual local and imported invoice reminders through the actual, offline transport."""
from datetime import datetime, timedelta, timezone
import base64
import hashlib
import json
import sqlite3
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from app.routers.pds_business_mail import router
from app.services import moses_email_transport as transport, pds_invoice_tracker as tracker
from app.services import pds_mail_routing as routing, pds_native_receivables as native
from test_moses_resend_body_607 import OfflineReply
from test_pds_tracker_683 import BASE, client, ready, confirmed

API = '/pds-business-mail/'


@pytest.fixture
def captured(client, monkeypatch):
    client.app.include_router(router)
    monkeypatch.setenv('MOSES_EMAIL_PROVIDER', 'resend')
    monkeypatch.setenv('RESEND_API_KEY', 're_offline')
    sent = []

    def capture(request, timeout):
        assert request.get_header('Idempotency-key')
        sent.append(json.loads(request.data))
        return OfflineReply({'id':'mock-reminder-' + str(len(sent))})

    monkeypatch.setattr(transport, 'urlopen', capture)
    return sent


@pytest.fixture
def imported(client, ready, captured):
    customer = ready[1]
    scope = client.get(BASE+'/tracker').json()['company_scope']
    today = datetime.now(native.PACIFIC).date()
    path = native.location(SimpleNamespace(app=client.app))
    header = dict(txn='imported', qb_number='1505', customer='Fixture', customer_list_id='different',
                  invoice_date=str(today-timedelta(days=44)), due=str(today-timedelta(days=14)),
                  total='201.00', balance='151.50', terms='Net 30')
    native.store_page(path, scope, 'batch', 1, [header], 0)
    number, = [row['number'] for row in client.get(BASE+'/tracker').json()['desktop_invoices']]
    url = BASE+'/tracker/'+number
    assert client.post(url+'/reminder-draft').status_code == 409
    assert 'Link a QuickBooks customer' in client.post(url+'/reminder-draft').json()['detail']
    assert client.put(url+'/billing-customer', json={'customer_id':customer['id']}).is_success
    return SimpleNamespace(path=path, scope=scope, header=header, customer=customer['id'],
                           draft=url+'/reminder-draft', sent=captured)


def draft_path(client, path):
    created = client.post(path)
    assert created.is_success, created.text
    return API + created.json()['id']


def submit(client, path, version, **kwargs):
    return client.post(path+'/send',json={'approve':True,'version':version}, **kwargs)


def test_imported_ignores_bad_unrelated_cc_and_records_real_outcome(client, imported):
    crm = client.app.state.crm_store
    crm.update_customer(imported.customer, {'invoice_cc':'Accountant <not an address>'})
    path = draft_path(client, imported.draft)
    row = client.get(path).json()
    assert row['to'] == ['ap@example.test'] and row['cc']==list(routing.REMINDER_COPIES)
    assert not row['attachments']
    assert submit(client,path,row['version'],headers={'office-role':'office'}).status_code==403
    alternate = draft_path(client, imported.draft)
    for _ in range(2):
        result = submit(client,path,row['version'])
        assert result.is_success, result.text
        assert result.json()['provider_id']=='mock-reminder-1'
    assert submit(client,alternate,client.get(alternate).json()['version']).status_code==409
    message, = imported.sent
    assert message['to']==row['to'] and message['cc']==row['cc']
    assert '$151.50' in message['text'] and '14 days late' in message['html']
    assert 'attachments' not in message
    ticket, = client.get(BASE+'/tracker').json()['desktop_invoices']
    item, = ticket['history']
    assert item['state']=='Accepted' and item['provider_id']=='mock-reminder-1'


@pytest.mark.parametrize('address', ['', 'needs billing review'])
def test_one_time_manual_recipient_only(client, imported, address):
    crm = client.app.state.crm_store
    crm.update_customer(imported.customer, {'invoice_email':address})
    path = draft_path(client, imported.draft)
    row = client.get(path).json()
    assert row['to']==[]
    assert submit(client,path,row['version']).status_code==422
    body = row['body'] + '\n\nPlease confirm <receipt> & advise.'
    updated = client.put(path,json={'version':row['version'],'subject':row['subject'],'body':body,
                                   'to':'manual@office.test', 'cc':'elsewhere@example.test'})
    assert updated.is_success, updated.text
    result = submit(client,path,updated.json()['version'])
    assert result.is_success, result.text
    sent, = imported.sent
    assert sent['to']==['manual@office.test'] and sent['cc']==list(routing.REMINDER_COPIES)
    assert '&lt;receipt&gt; &amp; advise.' in sent['html']
    ticket, = client.get(BASE+'/tracker').json()['desktop_invoices']
    assert ticket['to']==[] and not ticket['customer_enabled']
    with pytest.raises(HTTPException):
        tracker.check_imported_reminder(ticket)


def test_stale_imported_balance_blocks_draft_and_send(client, imported):
    path = draft_path(client, imported.draft)
    expired = (datetime.now(timezone.utc)-timedelta(hours=25)).isoformat()
    with sqlite3.connect(imported.path) as db:
        db.execute('UPDATE active SET synced=? WHERE scope=?',(expired,imported.scope))
    for response in [client.post(imported.draft),submit(client,path,client.get(path).json()['version'])]:
        assert response.status_code==409 and 'Run Web Connector' in response.json()['detail']
    assert not imported.sent


@pytest.mark.parametrize('change', [{'balance':'0'}, {'balance':'1.55'}, {'customer_list_id':'changed'},
                                  {'due':'2026-04-01'}, {'qb_number':''}])
def test_changed_import_requires_review(client, imported, change):
    path = draft_path(client, imported.draft)
    native.store_page(imported.path,imported.scope,'second',1,[dict(imported.header,**change)],0)
    assert submit(client,path,client.get(path).json()['version']).status_code==409
    assert not imported.sent


def test_unconfirmed_imported_submission_blocks_retries(client, imported, monkeypatch):
    path = draft_path(client, imported.draft)
    row = client.get(path).json()
    def interrupt(*args,**kwargs):
        imported.sent.append('attempt')
        raise TimeoutError
    monkeypatch.setattr(transport,'urlopen',interrupt)
    assert submit(client,path,row['version']).status_code==502
    assert submit(client,path,row['version']).status_code==409
    assert client.post(imported.draft).status_code==409
    assert imported.sent==['attempt']


def test_large_verified_pdf_and_local_billing_default(client,ready,tmp_path,captured):
    number,_=confirmed(client,ready,'invoice')
    refs=tmp_path/'pds_quickbooks_verified_refs.json'
    data=json.loads(refs.read_text())
    ref=data['items']['invoice:'+number]
    previous=tmp_path/'pds_desktop_pdfs'/(ref['numbered_pdf_sha256']+'.pdf')
    pdf=previous.read_bytes().replace(b'%%EOF', b' '*4194304 + b'%%EOF')
    digest=hashlib.sha256(pdf).hexdigest()
    ref['numbered_pdf_sha256']=digest
    (previous.parent/(digest+'.pdf')).write_bytes(pdf)
    refs.write_text(json.dumps(data))
    path=draft_path(client,BASE+'/tracker/'+number+'/reminder-draft')
    row=client.get(path).json()
    assert row['to']==['ap@example.test']
    edited=dict(version=row['version'],to='edit@example.test',subject=row['subject'],body=row['body'])
    assert client.put(path,json=edited).status_code==409
    edited['attachment_ids']=[row['attachments'][0]['id']]
    revision=client.put(path,json=edited).json()['version']
    result=submit(client,path,revision)
    assert result.is_success,result.text
    message,=captured
    assert message['to']==['edit@example.test'] and number in message['html']
    assert base64.b64decode(message['attachments'][0]['content'])==pdf
