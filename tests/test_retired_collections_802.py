"""A local invoice retirement does not alter mail receipts or native Desktop AR."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
from threading import Event
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.services import pds_invoice_tracker as tracker, pds_native_receivables as ar
from app.services.file_transaction import file_transaction
from test_pds_tracker_683 import BASE, client, ready, confirmed, enable


@pytest.fixture
def sent_invoice(client, ready, tmp_path):
    number, _ = confirmed(client, ready, "invoice")
    req = SimpleNamespace(app=client.app, session={"active_platform":"pds"},
                          state=SimpleNamespace(auth_role="office_admin",
                                                auth_user={"id":"tester", "role":"office_admin"}))
    scope = client.get(BASE + "/tracker").json()["company_scope"]
    sent = dict(state="sent", completed_at="2026-12-01T16:00:00+00:00",
                snapshot=dict(workspace="pds", kind="invoice", number=number, customer="Fixture",
                              to="billing@example.test"))
    (tmp_path / "moses_pds_document_delivery_actions.json").write_text(json.dumps([sent]))
    enable(client, "reminders")
    assert client.put(BASE + "/reminder-customers/" + ready[1]["id"], json={"enabled":True}).is_success
    return req, scope, number


def retire(req, number):
    store = req.app.state.documents_store
    with file_transaction(store.index_path):
        index = store._load()
        index["items"] = [row for row in index["items"] if row.get("number") != number]
        index.setdefault("retired_invoice_numbers", []).append(number)
        store._save(index)


def test_old_receipts_cannot_revive_collections_or_authorize_a_stale_draft(client, sent_invoice):
    req, scope, number = sent_invoice
    assert client.get(BASE + "/tracker").json()["invoices"][0]["number"] == number
    retire(req, number)
    assert number in tracker.accepted(req)  # preserve history
    assert "invoice:" + number in tracker.numbering._references(req)
    # Another Desktop transaction with a similar printed number is independent.
    header = dict(txn="another", qb_number=number, customer="Fixture", total="10", balance="10",
                  invoice_date="2026-12-01", due="2026-12-31")
    ar.store_page(ar.location(req), scope, "run", 1, [header], 0)
    result = client.get(BASE + "/tracker").json()
    assert not result["invoices"] and result["desktop_invoices"][0]["qb_number"] == number
    reminder = dict(number=number, scope=scope, reference="683")
    with pytest.raises(HTTPException, match="Refresh the invoice"):
        tracker.record_manual(req, {"invoice_reminder": reminder}, "Sending")


def test_retired_number_skipped_before_batch_work(sent_invoice, monkeypatch):
    req, scope, number = sent_invoice
    retire(req, number)
    monkeypatch.setenv("MOSES_PDS_DOCUMENT_SEND_ENABLED", "true")
    class Morning(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 17, 7, tzinfo=tracker.PACIFIC).astimezone(tz)
    monkeypatch.setattr(tracker, "datetime", Morning)
    monkeypatch.setattr(tracker, "references", lambda *_: ({}, {number:{}, "JS09999":{}}))
    attempted = []
    monkeypatch.setattr(tracker, "_send_due_invoice", lambda req, scope, n: attempted.append(n))
    tracker.morning_batch(req)
    assert attempted == ["JS09999"]


def test_retirement_during_batch_rechecked_under_reminder_lock(sent_invoice, monkeypatch):
    req, scope, number = sent_invoice
    monkeypatch.setenv("MOSES_PDS_DOCUMENT_SEND_ENABLED", "true")
    monkeypatch.setattr(tracker, "accepted", lambda *_: pytest.fail("Retired invoice reached mail review"))
    started = Event()
    def worker():
        started.set()
        tracker._send_due_invoice(req, scope, number)
    with ThreadPoolExecutor(1) as pool:
        with file_transaction(tracker.ledger(req)):
            result = pool.submit(worker)
            assert started.wait(3)
            retire(req, number)
        result.result(timeout=4)


def test_office_payment_skips_invoice_retired_after_lookup(sent_invoice, monkeypatch):
    req, _, number = sent_invoice
    store = req.app.state.documents_store
    lookup = store.get_document
    def stale_lookup(filename):
        doc = lookup(filename)
        retire(req, number)
        return doc
    monkeypatch.setattr(store, "get_document", stale_lookup)
    with pytest.raises(HTTPException, match="Invoice unavailable"):
        tracker.mark_paid(req, number, True)
    settings = tracker.qb._load(tracker.ledger(req))["items"]
    assert number not in settings.get("office_payments", {})
