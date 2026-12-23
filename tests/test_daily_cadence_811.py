"""Pacific day-by-day reminders against local test stores and an offline Desktop connector."""
import hashlib
import json
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.services import moses_email_transport as transport, pds_invoice_tracker as tracker
from app.services import pds_native_receivables as native
from test_pds_tracker_683 import (BASE, accept, begin, client, close, confirmed, element,
                                  enable, ready, response, send)


@pytest.mark.parametrize('missed_early_notice', [False, True])
def test_open_invoices_only_one_reminder_per_pacific_day(client, ready, tmp_path, monkeypatch, missed_early_notice):
    auth, customer = ready
    number, fields = confirmed(client, ready, 'invoice')
    enable(client, 'reminders')
    assert client.put(BASE+'/reminder-customers/'+customer['id'], json={'enabled':True}).is_success
    req = SimpleNamespace(app=client.app)
    scope = client.get(BASE+'/tracker').json()['company_scope']
    issued = date.fromisoformat(fields['TxnDate'])
    due = issued + timedelta(days=30)
    pdf = (client.app.state.documents_store.dir/(number+'.pdf')).read_bytes()

    def pacific(day, hour=7, minute=0):
        return datetime(day.year, day.month, day.day, hour, minute,
                        tzinfo=tracker.PACIFIC).astimezone(timezone.utc)

    snapshot = dict(kind='invoice', workspace='pds', number=number, customer=customer['company_name'],
                    to_recipients=['site-ap@example.test'], pdf_sha256=hashlib.sha256(pdf).hexdigest(),
                    due_date=due.isoformat())
    (tmp_path/'moses_pds_document_delivery_actions.json').write_text(json.dumps([
        dict(snapshot=snapshot, state='sent', completed_at=pacific(issued, 11).isoformat())]))
    now = pacific(issued)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    monkeypatch.setattr(tracker,'datetime',Clock)
    monkeypatch.setattr(native,'datetime',Clock)
    monkeypatch.setattr(tracker.directory,'now',lambda: now.isoformat())
    monkeypatch.setenv('MOSES_PDS_DOCUMENT_SEND_ENABLED','true')
    monkeypatch.setattr(transport,'ready',lambda *_: None)
    deliveries = []

    def capture(message, content=None, filename=None, mime=None, *, idempotency_key):
        deliveries.append((message, content, filename, idempotency_key))
        return 'offline-'+str(len(deliveries))

    monkeypatch.setattr(transport,'send_resend_attachment',capture)
    monkeypatch.setattr(transport,'send_resend',capture)

    def refresh(offset):
        ticket, _ = begin(client, auth)
        result = response(send(client, ticket), statusSeverity='Info')
        balance = '107.75' if offset < 1 else '57.75' if offset < 5 else '0.00'
        invoice = element(result,'InvoiceRet',dict(fields, BalanceRemaining=balance))
        if offset >= 1:
            element(invoice, 'LinkedTxn', dict(TxnType='ReceivePayment', TxnID='first',
                                               TxnDate=str(due+timedelta(days=1)), Amount='-50.00'))
        if offset >= 5:
            element(invoice, 'LinkedTxn', dict(TxnType='ReceivePayment', TxnID='rest',
                                               TxnDate=str(due+timedelta(days=5)), Amount='-57.75'))
        assert accept(client, ticket, result)=='100'
        close(client, ticket)
        # Independent, fully imported invoice for the same account. It has no Doorks PDF.
        native.store_page(native.location(req),scope,'native'+str(offset),1,[
            dict(txn='external',qb_number='E-811',customer_list_id='cu1',customer=customer['company_name'],
                 invoice_date=str(issued),due=str(due),total='92.30',balance='0' if offset>=5 else '92.30',
                 payments=[dict(date=str(due+timedelta(days=5)),amount='92.30')] if offset>=5 else [])
        ],0)

    keys = set()
    expected_days = []
    for offset in (-15,-3,-2,-1,0,1,2,3,4,5,6):
        day = due + timedelta(days=offset)
        now = pacific(day, 6, 59)
        before = len(deliveries)
        if not (offset == -2 and missed_early_notice):
            refresh(offset)
        if offset in (3,4):
            rows = client.get(BASE+'/tracker').json()
            for key in (number, rows['desktop_invoices'][0]['number']):
                assert client.put(BASE+'/reminder-invoices/'+key,json={'enabled':offset==4}).is_success
        tracker.morning_batch(req)
        assert len(deliveries)==before
        # The last in-window Pacific check is already tomorrow in UTC.
        should_send = (offset == -2 and not missed_early_notice) or offset in (0,1,2,4)
        for hour, minute in [(7,0),(7,0),(7,15),(16,59),(17,0)]:
            now = pacific(day,hour,minute)
            tracker.morning_batch(req)
            assert len(deliveries)-before==(2 if should_send else 0), (offset,hour,minute)
        sent = deliveries[before:]
        if not should_send:
            continue
        expected_days.append(str(day))
        assert sorted(bool(m[1]) for m in sent)==[False,True]
        for msg, content, filename, key in sent:
            assert key not in keys
            keys.add(key)
            assert msg['cc']==list(tracker.OFFICE_COPIES)
            if content:
                assert content==pdf and filename==number+'.pdf'
                assert msg['to']==['site-ap@example.test'] and number in msg['subject']
                assert ('$107.75' if offset<1 else '$57.75') in msg['text']
            else:
                assert msg['to']==[customer['invoice_email']] and 'E-811' in msg['subject']
                assert '$92.30' in msg['text'] and 'attached' not in msg['text']
            title = ('Due in 2 days' if offset<0 else 'Payment due today' if not offset else
                     '1 day late' if offset==1 else f'{offset} days late')
            assert title in msg['text'] and title in msg['html']
    final = client.get(BASE+'/tracker').json()
    for row in [final['invoices'][0], final['desktop_invoices'][0]]:
        assert row['closed'] and not row['next_date'] and row['status']=='Paid'
        assert [str(datetime.fromisoformat(h['at']).astimezone(tracker.PACIFIC).date())
                for h in row['history']]==expected_days[::-1]
