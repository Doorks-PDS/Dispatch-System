"""Reversible housekeeping only for complete, authenticated invoice acknowledgments."""
from datetime import datetime, timedelta, timezone
import json
from uuid import uuid4

import pytest

from app.routers import pds_moses_center as center
from app.services import moses_pds_document_email as delivery, pds_simple_ack as ack, pds_mail_threads
from test_moses_document_email_format_608 import make_context
from test_pds_conversation_615 import ctx
from test_reply_document_827 import issued


@pytest.fixture
def message(make_context, ctx):
    req, _ = ctx
    issued_invoice = issued(make_context)
    delivery._file(req).write_bytes(issued_invoice.ledger.read_bytes())
    original = dict(to=["moses@prioritydoors.com"], cc=[], authentication=dict(dmarc="pass"),
                    subject=issued_invoice.row["subject"], text="Thank you!",
                    created_at=(datetime.now(timezone.utc)+timedelta(minutes=1)).isoformat())
    original["from"] = issued_invoice.row["sender"]
    return req, original


def stored(req, original, **changes):
    email = {**original, **changes}
    data = center.Input(sender=email["from"], subject=email["subject"], body=email["text"])
    ident = center.store(req, data, str(uuid4()), auto_route=True,
                         mail=dict(**pds_mail_threads.envelope(email), ack_authenticated=ack.authenticated(email)))
    return load(req, ident)


def load(req, ident):
    with center.database(req) as db:
        return json.loads(db.execute("SELECT data FROM cases WHERE id=?", (ident,)).fetchone()[0])


def file_ack(req, row):
    with center.database(req) as db:
        db.execute("BEGIN IMMEDIATE")
        return ack.file_if_safe(req, db, row)


@pytest.mark.parametrize("body", [
    "Thank you!", "Thanks for sending this over.", "Received, thank you!",
    "We received your invoice.", "Your invoice has been received. This mailbox is not monitored.",
])
def test_only_moves_single_ack_to_reviewed_and_can_restore(message, body):
    req, original = message
    first = stored(req, original, text="What was the trip charge for?")
    row = stored(req, original, text=body)
    before = delivery._file(req).read_bytes()
    calendar = req.app.state.calendar_store.path.read_bytes()
    assert file_ack(req, row), row
    filed = load(req, row["id"])
    assert filed["inbox_folder"] == "Reviewed" and filed["state"] == "Review"
    assert filed["history"][0]["actor"] == "Moses"
    assert {**filed, "version": 1, "history": []} == dict(row, inbox_folder="Reviewed")
    assert load(req, first["id"]) == first
    assert not file_ack(req, row)
    restored = center.file_inquiry(req, row["id"], center.InboxFiling(folder="Inbox",version=2))
    assert restored["inbox_folder"] == "Inbox" and restored["version"] == 3
    assert not file_ack(req, restored)
    assert req.app.state.calendar_store.path.read_bytes() == calendar
    assert delivery._file(req).read_bytes() == before


@pytest.mark.parametrize("body", [
    "Thanks!\nCan we get an updated PO?", "Thanks, please call.", "Thanks!\n> We received your invoice.",
    "Got it", "We have not received your invoice.", "We received your invoice. Please update the PO.",
    "We received your invoice. Payment is pending.", "Please send a copy.", "Thank you!\nWe need the signed paperwork.",
    "Thanks for this! Could you explain what the trip fee covers?", "We received your invoice.\nThanks\nCall me.",
    "Thank you\nOn Friday Office wrote:\nPlease provide the address.", "Approved", "Thanks for the estimate!",
])
def test_mixed_messages_or_quoted_history_never_leave_review(message, body):
    req, original = message
    row = stored(req, original, text=body)
    assert not file_ack(req, row)
    assert load(req, row["id"]) == row


@pytest.mark.parametrize("fields", [
    {"from": "different@example.test"}, {"cc": ["another@example.test"]},
    {"to": ["moses@prioritydoors.com","unrelated@example.test"]}, {"authentication": {}},
    {"authentication": {"dmarc": "fail"}}, {"attachments": [{"name": "bill.pdf"}]},
    {"html": "<p>Thank you!</p><p>Actually please update our PO.</p>"},
    {"created_at": "2001-01-01T00:00:00Z"}, {"created_at": ""},
    {"subject": "RE: Invoice #JS00001 - Other"}, {"subject": "Fwd: Invoice #JS00001 - Fixture Customer B"},
    {"subject": "RE: Estimate #RE00106 - Fixture Customer A"},
])
def test_conflicting_or_missing_evidence_stays_visible(message, fields):
    req, original = message
    row = stored(req, original, **fields)
    assert not file_ack(req, row)
    assert load(req, row["id"]) == row


@pytest.mark.parametrize("failure", ["unreadable", "duplicate", "bounced", "pending", "po_update", "missing"])
def test_failed_or_uncertain_delivery_is_never_filed(message, failure):
    req, original = message
    row = stored(req, original)
    ledger = delivery._file(req)
    event, = delivery._load(ledger)
    if failure == "unreadable":
        ledger.write_text("invalid")
    elif failure == "duplicate":
        ledger.write_text(json.dumps([event,event]))
    elif failure == "missing":
        ledger.unlink()
    elif failure == "bounced":
        (ledger.parent / "moses_resend_delivery_events.json").write_text(json.dumps([dict(
            provider_message_id=event["provider_message_id"], delivery_status="bounced", event_id="one",
            occurred_at="2031-01-01T00:00:00Z")]))
    else:
        if failure == "pending":
            event["state"] = "uncertain"
        else:
            event["snapshot"]["email_purpose"] = failure
        ledger.write_text(json.dumps([event]))
    assert not file_ack(req, row)
    assert load(req, row["id"]) == row


@pytest.mark.parametrize("changes, moved", [
    ({"html": "<p>Thank you!</p>"}, True),
    ({"text": "Your invoice has been received. Do not reply.", "auto": True}, True),
    ({"text": "Thank you! What is the separate trip charge?"}, False),
    ({"authentication": {}, "headers": {"Authentication-Results": "dmarc=pass"}}, False),
    ({"headers": {"Reply-To": "different@example.test"}}, False),
    ({"html": '<a href="https://example.test/action">Thank you!</a>'}, False),
    ({"html": "<p>Thank you!</p>", "text": ""}, False),
    ({"auto": True}, False),
])
def test_real_intake_replay_does_not_refile_after_restore(message, monkeypatch, changes, moved):
    req, original = message
    email = {**original, **changes}
    if email.pop("auto", False):
        email["subject"] = email["subject"].replace("Re:", "Automatic reply:")
    monkeypatch.setattr(center, "provider", lambda ident: email)
    monkeypatch.setenv("PDS_INBOUND_MOSES", original["to"][0])
    event = {"type": "email.received", "data": {"email_id": str(uuid4()), "to": original["to"]}}
    ident = center.receive(req, event)["id"]
    row = load(req, ident)
    assert (row.get("inbox_folder") == "Reviewed") == moved
    assert row["state"] == "Review"
    assert not any(row.get(key) for key in ("reply_id", "job_id", "payment_confirmation", "bill_id"))
    if moved:
        center.file_inquiry(req, ident, center.InboxFiling(folder="Inbox", version=2))
        row = load(req, ident)
    assert center.receive(req, event) == {"tracked": True}
    assert load(req, ident) == row


@pytest.mark.parametrize("field", [
    "job_id", "reply_id", "owner", "ticket_override", "files", "warnings",
    "billing_review", "inbox_followup", "inbox_folder", "source_links", "mail_signal", "history",
])
def test_never_move_protected_records(message, field):
    req, original = message
    row = stored(req, original)
    row[field] = "protected"
    with center.database(req) as db:
        db.execute("UPDATE cases SET data=? WHERE id=?", (json.dumps(row), row["id"]))
    assert not file_ack(req, row)
    assert load(req, row["id"]) == row


def test_conflicting_customer_identity_stays_in_review(message):
    req, original = message
    row = stored(req, original)
    row["directory_links"] = {"customer_id": "unrelated"}
    with center.database(req) as db:
        db.execute("UPDATE cases SET data=? WHERE id=?", (json.dumps(row), row["id"]))
    assert not file_ack(req, row)
    assert load(req, row["id"]) == row
