"""Synthetic end-to-end PO review through the saved document and calendar stores."""

import json
from pathlib import Path

from fastapi import HTTPException
from pypdf import PdfReader
import pytest

from app.routers import pds_moses_center as inbox, moses_action_center as office
from app.services import pds_moses_batch as board, pds_po_review_queue as queue
from test_pds_conversation_615 import ctx as ctx


@pytest.fixture
def invoice(ctx):
    req, job = ctx
    state = req.app.state
    job = state.calendar_store.update_job(
        job["id"],
        dict(po_number="OLD-111", status="Complete", email="buyer@example.test", customer_id="c-822"),
    )
    doc = state.documents_store.create_pdf(
        "invoice",
        dict(
            customer=job["customer"],
            customer_id="c-822",
            job_number=job["job_number"],
            job_id=job["id"],
            po_number="OLD-111",
            date="2026-12-20",
            work="Adjusted the main entry closer.",
            terms="Net 30",
            tax_rate=0,
            items=[dict(code="LABOR", description="Service", qty=2, rate=275, taxable=False)],
        ),
    )
    board.record_upload(req, "invoice", doc["number"], board.signature(doc), True)
    return req, job, doc


def receive(
    invoice,
    text="Please use the revised PO #NEW-421 and reupload the invoice.",
    sender="Buyer <buyer@example.test>",
    hour=19,
):
    req, _, doc = invoice
    msg = inbox.Input(
        sender=sender, subject=f"Re: PO update requested · Invoice #{doc['number']} · PO #OLD-111", body=text
    )
    return inbox.store(
        req, msg, f"synthetic-822-{hour}", mail=dict(received_at=f"2026-12-28T{hour}:00:00+00:00")
    )


def pending(req):
    return office.po_replies(req)["items"]


def decide(req, item, po=None, verified=False, action="apply"):
    payload = office.CustomerPODecision(
        decision=action, revision=item["revision"], po_number=po or item["po_number"], verified=verified
    )
    return office.decide_po_reply(item["id"], payload, req)


def case(req, ident):
    with inbox.database(req) as db:
        return json.loads(db.execute("SELECT data FROM cases WHERE id=?", (ident,)).fetchone()[0])


def test_reply_review_links_revises_and_requires_separate_portal_acceptance(invoice):
    req, job, doc = invoice
    state = req.app.state
    original = Path(doc["path"]).read_bytes()
    ident = receive(invoice)
    before = case(req, ident)
    (item,) = pending(req)
    assert not item["blocked"] and item["status"] == "review" and item["po_number"] == "NEW-421", item
    assert item["current_po"] == item["job_po"] == "OLD-111" and item["invoice_amount"] == "550.00"
    assert item["id"] == ident and item["job_id"] == job["id"] and item["number"] == doc["number"]
    assert state.documents_store.get_document(doc["filename"]) == doc and case(req, ident) == before
    assert state.calendar_store.get_job(job["id"])["po_number"] == "OLD-111"
    result = decide(req, item)
    ticket = state.calendar_store.get_job(job["id"])
    assert (
        ticket["po_number"] == ticket["customer_po_confirmed"] == "NEW-421"
        and ticket["status"] == "Complete"
    )
    (updated,) = state.documents_store.list_indexed_documents()
    assert updated["po_number"] == "NEW-421"
    for key in ("items", "work", "terms", "due_date", "tax_rate", "number", "filename", "date"):
        assert updated[key] == doc[key]
    assert "NEW-421" in PdfReader(updated["path"]).pages[0].extract_text()
    backups = list((state.data_dir / "document_revisions" / doc["filename"]).glob("*.pdf"))
    assert len(backups) == 1 and backups[0].read_bytes() == original
    linked = case(req, ident)
    assert linked["job_id"] == job["id"] and linked["invoice_number"] == doc["number"]
    assert linked["body"] == before["body"] and linked["version"] == before["version"] + 1
    assert not board.upload_status(req, "invoice", doc["number"])["uploaded"]
    (next_step,) = pending(req)
    assert next_step["status"] == "reupload" and not next_step["blocked"]
    with pytest.raises(HTTPException):
        decide(req, item)
    with pytest.raises(HTTPException):
        board.record_upload(req, "invoice", doc["number"], item["upload_version"], True)
    board.record_upload(req, "invoice", doc["number"], result["upload_version"], True)
    assert pending(req) == []
    (events,) = board.read_packet(board.upload_log(req)).values()
    assert len(events) == 2 and events[0]["version"] == item["upload_version"]


def test_same_po_limit_change_keeps_pdf_and_requires_new_receipt(invoice):
    req, _, doc = invoice
    receive(invoice, "Same PO. The limit was increased to $550.00. Please reupload the invoice.")
    (item,) = pending(req)
    assert item["amount"] == "550.00" and item["po_number"] == "OLD-111", item
    original = Path(doc["path"]).read_bytes()
    decide(req, item)
    assert Path(doc["path"]).read_bytes() == original
    assert pending(req)[0]["status"] == "reupload"
    assert not board.upload_status(req, "invoice", doc["number"])["uploaded"]
    board.record_upload(req, "invoice", doc["number"], item["upload_version"], True)
    assert pending(req) == []


@pytest.mark.parametrize("kind", ["job", "invoice", "case", "pdf", "email", "payment", "newer"])
def test_stale_and_held_review_cannot_apply(invoice, kind):
    req, job, doc = invoice
    state = req.app.state
    ident = receive(invoice)
    (item,) = pending(req)
    if kind == "job":
        state.calendar_store.update_job(job["id"], dict(po_number="JOB-222"))
    elif kind == "invoice":
        state.documents_store.update_document(doc["filename"], dict(work="Other scope."))
    elif kind == "case":
        record = case(req, ident)
        record["version"] += 1
        with inbox.database(req) as db:
            db.execute("UPDATE cases SET data=? WHERE id=?", (json.dumps(record), ident))
    elif kind == "pdf":
        with Path(doc["path"]).open("ab") as f:
            f.write(b"changed")
    elif kind == "email":
        board.mail._file(req).write_text(
            json.dumps([dict(state="uncertain", snapshot=dict(kind="invoice", number=doc["number"]))])
        )
    elif kind == "newer":
        receive(invoice, "Please use PO #LATEST-890 and reupload.", hour=20)
    else:
        path = state.data_dir / "accounting_ledger" / "pds" / "payments.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps([dict(direction="received", reference_id=doc["number"])]))
    with pytest.raises(HTTPException) as exc:
        decide(req, item)
    assert exc.value.status_code == 409
    assert state.documents_store.get_document(doc["filename"])["po_number"] == "OLD-111"
    assert "invoice_po_action" not in case(req, ident)


def test_unmatched_reply_cannot_write_or_be_forced_and_dismiss_preserves_mail(invoice):
    req, job, doc = invoice
    ident = receive(invoice, sender="unknown@example.test")
    (item,) = pending(req)
    assert item["status"] == "unmatched" and not item["job_id"] and not item["po_number"]
    with pytest.raises(HTTPException):
        decide(req, item, "NEW-421", True)
    old = case(req, ident)
    decide(req, item, action="dismiss")
    assert not pending(req)
    saved = case(req, ident)
    assert all(saved[k] == old[k] for k in ("body", "state", "job_id", "files"))
    assert req.app.state.documents_store.get_document(doc["filename"]) == doc


def test_limit_conflict_requires_verification_and_cannot_edit_price(invoice):
    req, _, doc = invoice
    receive(invoice, "Revised PO #AB-922 for $400.00. Please reupload.")
    (item,) = pending(req)
    assert "differs" in item["warning"]
    with pytest.raises(HTTPException):
        decide(req, item)
    decide(req, item, verified=True)
    assert req.app.state.documents_store.get_document(doc["filename"])["items"] == doc["items"]


@pytest.mark.parametrize("role", ["office", "tech", "hybrid", "lead"])
def test_center_administrator_access_required(invoice, role):
    req, _, _ = invoice
    receive(invoice)
    (item,) = pending(req)
    req.state.auth_role = role
    for fn in (lambda: pending(req), lambda: decide(req, item)):
        with pytest.raises(HTTPException) as exc:
            fn()
        assert exc.value.status_code == 403


@pytest.mark.parametrize("fail", ["calendar", "inbox"])
def test_failure_rolls_back_all_stores(invoice, monkeypatch, fail):
    req, job, doc = invoice
    ident = receive(invoice)
    (item,) = pending(req)
    state = req.app.state
    paths = [
        state.calendar_store.path,
        state.documents_store.index_path,
        Path(doc["path"]),
        board.upload_log(req),
    ]
    original = [p.read_bytes() for p in paths]

    def error(*args, **kw):
        raise OSError("simulated storage error")

    if fail == "calendar":
        monkeypatch.setattr(state.calendar_store, "update_job", error)
    else:
        monkeypatch.setattr(queue, "_record", error)
    with pytest.raises(HTTPException):
        decide(req, item)
    assert [p.read_bytes() for p in paths] == original
    assert not case(req, ident).get("invoice_po_action")


def test_pause_pending_upload_while_reviewing_newer_reply(invoice):
    req, job, doc = invoice
    ident = receive(invoice)
    decide(req, pending(req)[0])
    newer = receive(invoice, "Use the corrected PO #LATEST-220 and reupload.", hour=21)
    (item,) = pending(req)
    assert item["id"] == newer and item["status"] == "review"
    decide(req, item, action="dismiss")
    (waiting,) = pending(req)
    assert waiting["id"] == ident and waiting["status"] == "reupload" and not waiting["blocked"]
    with pytest.raises(HTTPException):
        decide(req, waiting, action="dismiss")


def test_dismiss_obsolete_reminder_never_marks_delivered_or_reverts_approved_po(invoice):
    req, job, doc = invoice
    ident = receive(invoice)
    decide(req, pending(req)[0])
    req.app.state.documents_store.update_document(doc["filename"], dict(work="Revised scope."))
    (waiting,) = pending(req)
    assert waiting["blocked"]
    decide(req, waiting, action="dismiss")
    assert not pending(req)
    assert not board.upload_status(req, "invoice", doc["number"])["uploaded"]
    approved = case(req, ident)["invoice_po_action"]
    assert approved["closed_at"] and approved["po_number"] == "NEW-421"
    assert req.app.state.documents_store.get_document(doc["filename"])["po_number"] == "NEW-421"
