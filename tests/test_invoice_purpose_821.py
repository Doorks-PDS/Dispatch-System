"""Invoice copy and PO requests remain in mail history without issuing the invoice."""
from hashlib import sha256

import pytest
from fastapi import HTTPException

from app.services import moses_pds_document_email as mail, pds_billing_outbox as outbox
from app.services import pds_customer_portal as portal, pds_document_activity as activity
from app.services import pds_document_locks as locks, pds_invoice_tracker as tracker
from app.services import pds_job_pages as jobs, pds_quickbooks_bridge as qb
from app.services import pds_sent_handoffs as handoffs, pds_tax_report as tax
from app.services.pds_invoice_purpose import INVOICE_COPY_NOTE, PO_UPDATE_NOTE, is_invoice_copy
from test_pds_document_activity_609 import ctx as ctx


NOTES = (PO_UPDATE_NOTE, INVOICE_COPY_NOTE)


def test_classification_is_specific_to_the_two_invoice_messages():
    assert PO_UPDATE_NOTE == "Please update the purchase order for the attached document and send us the revised PO."
    for note in NOTES:
        assert is_invoice_copy(dict(kind="invoice", service_note=note))
        assert not is_invoice_copy(dict(kind="estimate", service_note=note))
    for other in (None, "", "Please see attached.", [PO_UPDATE_NOTE]):
        assert not is_invoice_copy(dict(kind="invoice", service_note=other))
    assert not is_invoice_copy(None)


@pytest.fixture
def saved(ctx):
    doc, job = ctx.add("invoice", "JS00821")
    doc.update(items=[dict(qty=1, rate=100, taxable=True)], tax_rate=8)
    job.update(status="Complete/Quote", created_at="2026-11-09T18:00:00+00:00")
    ctx.request.app.state.documents_store.list_indexed_documents = lambda: ctx.docs
    ctx.unlock_reports()
    return doc, job


def receipt(ctx, doc, note="", state="sent"):
    stamp = f"2026-11-{15+len(ctx.sends)}T18:00:00+00:00"
    event = ctx.sent(doc, stamp, state=state)
    address = "purchasing@example.test" if note else "billing@example.test"
    event["snapshot"].update({
        "to": address, "to_recipients": [address], "cc_recipients": [],
        "subject": "Test invoice", "text": note or "Invoice attached.", "from": "office@example.test", "reply_to": "office@example.test",
        "document_cycle": "2026-11-09T18:00:00+00:00", "job_flow_status": "Complete/Quote",
        "pdf_sha256": sha256((ctx.folder / doc["filename"]).read_bytes()).hexdigest(),
    })
    if note:
        event["snapshot"]["service_note"] = note
    if state != "sent":
        event.pop("provider_message_id")
        event.pop("completed_at")
    ctx.save()
    return event


@pytest.mark.parametrize("note", NOTES)
def test_copy_alone_preserves_open_work_and_mail_history(ctx, saved, note):
    req = ctx.request
    doc, job = saved
    event = receipt(ctx, doc, note)
    before = ctx.files["sends"].read_bytes()
    assert not handoffs.qualifies("invoice", event)
    assert handoffs.after_send(req, "invoice", event) == "not_applicable"
    assert handoffs.reconcile(req) == {"prepared": 0, "needs_review": 0}
    assert not qb._ledger_path(req).exists()
    assert not qb._invoice_snapshots_sent(req)
    assert not tracker.accepted(req)
    assert not portal.sent(req)
    assert "invoice" in jobs.review_jobs(req, {job["status"]: [job]})[0]["review_documents"]
    assert activity.report(req, "2026-11")["items"][0]["state"] == "saved"
    assert tax.report(req, month="2026-11")["rows"][0]["kind"] == "Saved invoice"
    history = mail.history(req, "invoice", doc["number"])
    assert len(history) == 1 and history[0]["sent"] and history[0]["to"] == "purchasing@example.test"
    assert ctx.files["sends"].read_bytes() == before


def test_only_actual_delivery_counts_even_with_different_copy_recipients_and_versions(ctx, saved):
    req = ctx.request
    doc, job = saved
    receipt(ctx, doc, PO_UPDATE_NOTE)
    primary = receipt(ctx, doc)
    copy = receipt(ctx, doc, INVOICE_COPY_NOTE)
    copy["snapshot"]["pdf_sha256"] = "b" * 64
    ctx.save()
    assert handoffs.qualifies("invoice", primary)
    assert qb._invoice_snapshots_sent(req) == {doc["number"]: [primary["snapshot"]]}
    assert tracker.accepted(req) == {doc["number"]: [primary]}
    assert portal.sent(req) == [primary["snapshot"]]
    assert jobs.review_jobs(req, {job["status"]: [job]})[0]["review_documents"] == ("estimate",)
    item = activity.report(req, "2026-11")["items"][0]
    assert item["sent"] and item["sent_at"] == primary["completed_at"]
    assert tax.report(req, month="2026-11")["rows"][0]["kind"] == "Issued invoice"
    assert len(mail.history(req, "invoice", doc["number"])) == 3


@pytest.mark.parametrize("state", ["sent", "sending", "uncertain", "pending"])
def test_copy_does_not_block_billing_but_outstanding_sends_still_do(ctx, saved, monkeypatch, state):
    req = ctx.request
    doc, job = saved
    event = receipt(ctx, doc, INVOICE_COPY_NOTE, state)
    snap = dict(event["snapshot"], service_note="", to="billing@example.test", to_recipients=["billing@example.test"])
    monkeypatch.setattr(mail, "_snapshot", lambda *_: snap)
    current = (dict(upload_version="v1", scope="Service"), {}, snap["to_recipients"], [])
    args = (req, "invoice", job["id"], doc["number"], current)
    if state == "sent":
        assert outbox._preview(*args)[0]["to"] == ["billing@example.test"]
        receipt(ctx, doc)
    elif state in ("sending", "uncertain"):
        assert "email delivery" in locks.edit_hold(req, doc)
        assert activity.report(req, "2026-11")["items"][0]["state"] == state
    with pytest.raises(HTTPException) as error:
        outbox._preview(*args)
    assert error.value.status_code == 409
