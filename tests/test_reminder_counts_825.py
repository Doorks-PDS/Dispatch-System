"""Startup reminder diagnostics must be counts-only and leave office data unchanged."""
from datetime import datetime, timedelta, timezone
import json
import logging
from threading import Event
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from app.services import moses_email_transport as transport
from app.services import pds_desktop_references as references
from app.services import pds_invoice_tracker as tracker
from app.services import pds_native_receivables as native
from test_pds_tracker_683 import BASE, client, ready, confirmed, enable


def test_reminder_diagnostic_reads_real_tracker_and_never_writes(client, ready, tmp_path, monkeypatch, caplog):
    _, customer = ready
    number, _ = confirmed(client, ready, 'invoice')
    enable(client, 'reminders')
    assert client.put(BASE+'/reminder-customers/'+customer['id'], json={'enabled': True}).is_success
    request = SimpleNamespace(app=client.app)
    record = references.company_profile(request)
    scope = tracker.directory.company_scope(record)
    now = datetime.now(timezone.utc)
    today = now.astimezone(tracker.PACIFIC).date()
    imported = dict(customer='Fixture', customer_list_id='cu1', txn='private-txn', qb_number='private-number',
                    invoice_date=str(today), due=str(today+timedelta(days=15)), balance='45.00', total='45.00')
    native.store_page(native.location(request), scope, 'run', 1, [imported, dict(imported, txn='closed', balance='0.00')], False)
    sent = dict(state='sent', completed_at=now.isoformat(), provider_message_id='provider',
                snapshot=dict(kind='invoice', workspace='pds', number=number, to_recipients=['private@example.test']))
    (tmp_path/'moses_pds_document_delivery_actions.json').write_text(json.dumps([sent]))
    (tmp_path/'moses_resend_delivery_events.json').write_text('[]')
    monkeypatch.setenv('MOSES_PDS_DOCUMENT_SEND_ENABLED', 'true')
    monkeypatch.setattr(transport, 'ready', lambda sender: None)

    def forbidden(*args, **kwargs):
        pytest.fail('A report cannot send, update a record or start the scheduler')

    monkeypatch.setattr(client.app.state.crm_store, 'list_customers', forbidden)
    monkeypatch.setattr(client.app.state.calendar_store, 'list_jobs', forbidden)
    monkeypatch.setattr(tracker.directory, 'ensure_billing_links', forbidden)
    monkeypatch.setattr(tracker, 'morning_batch', forbidden)
    for method in ('send_resend', 'send_resend_attachment', 'urlopen'):
        monkeypatch.setattr(transport, method, forbidden)

    def snapshot():
        return {p:(p.stat().st_mtime_ns, p.read_bytes()) for p in tmp_path.rglob('*') if p.is_file()}

    before = snapshot()
    with caplog.at_level(logging.INFO, logger='uvicorn.error'):
        tracker._log_reminder_counts(request)
    counts = json.loads(next(m.split('PDS reminder counts ')[1] for m in caplog.messages if 'PDS reminder counts ' in m))
    assert counts == dict(verified=1, enabled=1, local=1, desktop=2, closed=1, off=0, paused=0, held=1, clear=1, hold_balance=1)
    assert not any(value in caplog.text for value in (number, customer['id'], 'private@example.test', 'private-txn', '45.00'))
    assert snapshot() == before

    tracker.pause_invoice(request, number, True)
    assert tracker._reminder_counts(request)['paused'] == 1
    tracker.configure(request, record, False)
    assert tracker._reminder_counts(request)['off'] == 1
    monkeypatch.setenv('PDS_QUICKBOOKS_EDITION', 'online')
    assert tracker._reminder_counts(request) == {'verified': 0}


def test_diagnostic_failure_does_not_stop_the_clock_or_log_details(monkeypatch, caplog):
    started, batch = Event(), Event()
    calls = []
    log = tracker._log_reminder_counts

    def diagnostic(request):
        calls.append(request.app)
        raise ValueError('private@example.test')

    def observed(request):
        log(request)
        started.set()

    app = FastAPI()
    monkeypatch.setattr(tracker, '_reminder_counts', diagnostic)
    monkeypatch.setattr(tracker, '_log_reminder_counts', observed)
    monkeypatch.setattr(tracker.schedule, 'in_window', lambda _: True)
    monkeypatch.setattr(tracker, 'morning_batch', lambda req: batch.set())
    tracker.install_reminder_clock(app)
    with caplog.at_level(logging.WARNING, logger='uvicorn.error'):
        with TestClient(app):
            assert started.wait(5) and batch.wait(5)
    assert calls == [app]
    assert 'PDS reminder counts unavailable' in caplog.messages
    assert 'private@example.test' not in caplog.text
    assert app.state.invoice_reminder_clock.done()
