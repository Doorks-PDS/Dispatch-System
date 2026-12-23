"""No-network tests for missed Pacific checks and payment-reminder holds."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
from threading import Event
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.services import moses_email_transport as transport, pds_invoice_tracker as tracker
from app.services import pds_native_receivables as native, pds_qbwc as desktop
from app.services import pds_reminder_schedule as schedule
from test_pds_tracker_683 import BASE, accept, begin, client, close, confirmed, element, enable, ready, response, send


@pytest.mark.parametrize('hour,minute,active', [(6,59,False),(7,0,True),(10,21,True),(16,59,True),(17,0,False)])
def test_pacific_business_hours(hour, minute, active):
    now = datetime(2026,3,8,hour,minute,tzinfo=schedule.PACIFIC).astimezone(timezone.utc)
    assert schedule.in_window(now) is active


def test_restart_after_seven_runs_and_rechecks(monkeypatch):
    called = Event()
    delays = []

    class Late(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026,12,18,11,20,tzinfo=tracker.PACIFIC).astimezone(tz)

    import asyncio
    real_sleep = asyncio.sleep
    async def capture_sleep(delay):
        if delay == schedule.RECHECK:
            delays.append(delay)
            called.set()
        await real_sleep(delay)

    app = FastAPI()
    batches = []
    monkeypatch.setattr(tracker, 'datetime', Late)
    monkeypatch.setattr(tracker, 'morning_batch', lambda request: batches.append(request.app))
    monkeypatch.setattr(asyncio, 'sleep', capture_sleep)
    tracker.install_reminder_clock(app)
    with TestClient(app):
        assert called.wait(5)
    assert batches == [app] and delays == [900] and app.state.invoice_reminder_clock.done()


def test_no_replaying_earlier_milestones_after_office_contact():
    start = date(2026,12,1)
    dates = tracker.milestones('Net 30', start)
    # Neither a midpoint nor a missed two-day notice causes an off-schedule send.
    assert schedule.next_contact(dates, date(2026,12,18), [], start) == date(2026,12,29)
    assert schedule.next_contact(dates, date(2026,12,30), [], start) == date(2026,12,31)
    office = [dict(at='2026-12-18T22:00:00+00:00', state='Accepted')]
    assert schedule.next_contact(dates, date(2026,12,19), office, start) == date(2026,12,29)
    assert schedule.next_contact(dates, date(2026,12,29), office, start) == date(2026,12,29)
    overdue = date(2027,1,11)
    assert schedule.next_contact(dates, overdue, office, overdue) == overdue + timedelta(days=1)
    assert schedule.next_contact(dates, overdue, office, start) == overdue
    assert schedule.next_contact([], overdue, office, start) is None


def test_late_sync_local_invoice_once_and_attachment_guard(client, ready, tmp_path, monkeypatch):
    auth, customer = ready
    number, fields = confirmed(client, ready, 'invoice')
    enable(client,'reminders')
    assert client.put(BASE+'/reminder-customers/'+customer['id'], json={'enabled':True}).is_success
    now = datetime(2026,12,4,7,0,tzinfo=tracker.PACIFIC).astimezone(timezone.utc)

    class Clock(datetime):
        @classmethod
        def now(cls,tz=None):
            return now.astimezone(tz)

    monkeypatch.setattr(tracker, 'datetime', Clock)
    monkeypatch.setattr(tracker.directory, 'now', lambda:now.isoformat())
    monkeypatch.setenv('MOSES_PDS_DOCUMENT_SEND_ENABLED', 'true')
    monkeypatch.setattr(transport,'ready',lambda *_:None)
    pdf = (client.app.state.documents_store.dir/(number+'.pdf')).read_bytes()
    snapshot = dict(kind='invoice', workspace='pds', number=number, customer='Sample Customer',
                    to_recipients=['receivables@example.test'], pdf_sha256=hashlib.sha256(pdf).hexdigest())
    ledger = tmp_path/'moses_pds_document_delivery_actions.json'
    action = dict(snapshot=snapshot, state='sent', completed_at=(now-timedelta(days=31)).isoformat())
    ledger.write_text(json.dumps([action]))
    deliveries = []

    def capture(msg, content, filename, mime, *, idempotency_key):
        deliveries.append((msg, content, filename, idempotency_key))
        return 'test-acceptance'

    monkeypatch.setattr(transport, 'send_resend_attachment', capture)
    background = SimpleNamespace(app=client.app)
    def sync():
        ticket,_=begin(client,auth)
        result=response(send(client,ticket),statusSeverity='Info')
        element(result,'InvoiceRet', dict(fields,BalanceRemaining='57.75'))
        assert accept(client,ticket,result)=='100'
        close(client,ticket)

    def row():
        return client.get(BASE+'/tracker').json()['invoices'][0]

    now -= timedelta(days=1, minutes=5)
    sync()
    now += timedelta(days=1, minutes=5)
    tracker.morning_batch(background)
    assert not deliveries and 'Web Connector' in row()['automatic_hold']
    now += timedelta(hours=3, minutes=15)
    sync()
    digest = snapshot['pdf_sha256']
    snapshot['pdf_sha256'] = '9'*64
    ledger.write_text(json.dumps([action]))
    tracker.morning_batch(background)
    assert not deliveries and 'PDF' in row()['automatic_hold']
    snapshot['pdf_sha256'] = digest
    ledger.write_text(json.dumps([action,dict(action,completed_at=now.isoformat())]))
    tracker.morning_batch(background)
    assert not deliveries and row()['days_left'] == 1
    ledger.write_text(json.dumps([dict(action,provider_message_id='bounce-fixture')]))
    event_log = tmp_path/'moses_resend_delivery_events.json'
    event_log.write_text(json.dumps([dict(provider_message_id='bounce-fixture', event_id='test-event',
                                               delivery_status='bounced', occurred_at=now.isoformat())]))
    tracker.morning_batch(background)
    assert not deliveries and 'delivery history' in row()['automatic_hold']
    ledger.write_text(json.dumps([action]))
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(tracker.morning_batch, [background, background]))
    tracker.morning_batch(background)
    assert len(deliveries) == 1
    message, content, filename, key = deliveries[0]
    assert content == pdf and filename == number+'.pdf' and len(key)==64
    assert message['cc'] == list(tracker.OFFICE_COPIES)
    assert '$57.75' in message['text'] and '57.75' in message['html']
    assert row()['days_left'] == 1 and row()['history'][0]['state']=='Accepted'


def test_imported_company_limit_ambiguous_hold_and_later_retry(monkeypatch, tmp_path):
    now = datetime(2026,12,18,10,tzinfo=schedule.PACIFIC).astimezone(timezone.utc)
    class Clock(datetime):
        @classmethod
        def now(cls,tz=None):
            return now.astimezone(tz)
    monkeypatch.setattr(tracker, 'datetime', Clock)
    monkeypatch.setenv('MOSES_PDS_DOCUMENT_SEND_ENABLED', 'true')
    monkeypatch.setenv('PDS_QUICKBOOKS_EDITION', 'desktop')
    monkeypatch.setattr(transport, 'ready', lambda *_: None)
    monkeypatch.setattr(schedule, 'MAX_ATTEMPTS', 2)
    customer = dict(id='office', company_name='Sample Customer', invoice_email='ap@example.test')
    record = dict(username='desk', file='sample.qbw', company='Example', verified_at='yes', origin='test')
    scope = tracker.directory.company_scope(record)
    state = SimpleNamespace(data_dir=tmp_path, crm_store=SimpleNamespace(list_customers=lambda:[customer]),
                            documents_store=SimpleNamespace(_load=lambda:{}))
    req = SimpleNamespace(app=SimpleNamespace(state=state))
    monkeypatch.setattr(desktop, '_origin', lambda:'test')
    monkeypatch.setattr(tracker, 'references', lambda *_: ({}, {}))
    tracker.qb._save(desktop._path(req), dict(version=1,items=record))
    with tracker.directory.connection(req) as db:
        db.execute('INSERT INTO links VALUES(?,?,?,?,?,?)',(scope,'customers','office','remote','Sample','today'))
    tracker.configure(req, record, True)
    tracker.customer_policy(req, 'office', True)
    rows = [dict(txn=str(i), customer='Sample Customer', customer_list_id='remote', qb_number=str(i),
                 invoice_date='2026-12-01', due='2026-12-10', as_of=now.isoformat(),
                 balance='22.50', total='22.50') for i in range(1, 4)]
    monkeypatch.setattr(native, 'tickets', lambda *_: [dict(r) for r in rows])
    deliveries = []
    def capture(msg, *, idempotency_key):
        deliveries.append((msg, idempotency_key))
        if len(deliveries) == 1:
            raise TimeoutError('result uncertain')
        return 'mock-'+str(len(deliveries))
    monkeypatch.setattr(transport, 'send_resend', capture)
    tracker.morning_batch(req)
    tracker.morning_batch(req)
    assert len(deliveries) == 2
    now += timedelta(minutes=15)
    tracker.morning_batch(req)
    tracker.morning_batch(req)
    assert len(deliveries) == 3 and len({key for _,key in deliveries}) == 3
    assert all('22.50' in m['html'] and m['cc']==list(tracker.OFFICE_COPIES) for m,_ in deliveries)
    state = tracker.imported_rows(req,record)
    assert 'last reminder' in state[0]['automatic_hold'] and state[0]['history'][0]['state']=='Check delivery'
    now += timedelta(days=1)
    for row in rows:
        row['as_of'] = now.isoformat()
    rows[1]['balance'] = '0.00'
    tracker.morning_batch(req)
    assert len(deliveries)==4 and '#3' in deliveries[-1][0]['subject']
    now = now.replace(hour=1) + timedelta(days=2)  # 5 PM Pacific
    for row in rows:
        row['as_of'] = now.isoformat()
    tracker.morning_batch(req)
    assert len(deliveries)==4


@pytest.mark.parametrize('stamp', ['', 'bad date', None, '2026-12-18T12:35:00', '2026-12-20T12:35:00+00:00'])
def test_never_treat_an_unverifiable_balance_as_fresh(stamp):
    assert not schedule.fresh_balance(stamp, datetime.fromisoformat('2026-12-18T17:00:00+00:00'))


@pytest.mark.parametrize('message', [
    'Why are payment reminder emails not going out?',
    'What if an overdue invoice reminder failed?',
    "Why aren't automatic payment reminders going out?",
])
def test_moses_explains_holds_without_starting_a_send(message):
    from app.services.pds_office_review import workflow_help
    reply = workflow_help(message, 'office')
    assert 'Web Connector' in reply['answer'] and 'Details & history' in reply['answer']
    assert reply['navigation'][0]['target'] == 'accounts_receivable'
    assert workflow_help(message+' JS00099', 'office') is None
