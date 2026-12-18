"""Real local journal formats. A preview must never initialize or rewrite a store."""
import json
from types import SimpleNamespace as NS

import pytest
from fastapi import HTTPException

from app.services import document_requests, moses_pds_document_email as mail
from app.services import pds_desktop_posting as posting, pds_invoice_tracker as tracker
from app.services import pds_qbwc as desktop, pds_quickbooks_bridge as qb, pds_quickbooks_numbering as numbering
from app.services.pds_document_locks import edit_hold

INVOICE = dict(number="JS10001", filename="JS10001.pdf", type="invoice", status="Sent", customer="Sample Company")
ESTIMATE = dict(number="RE10001", filename="RE10001.pdf", type="estimate", status="Sent", customer="Sample Company")
NUMBER = INVOICE["number"]
KEY = "invoice:" + NUMBER


@pytest.fixture
def site(tmp_path):
    def forbidden():
        pytest.fail("Preview called a store method that writes or backfills data")

    docs = [dict(INVOICE), dict(ESTIMATE)]
    stores = NS(data_dir=tmp_path,
                documents_store=NS(list_indexed_documents=lambda: docs, get_document=lambda name: docs[0]),
                document_approvals_store=NS(path=tmp_path / "approvals.json", get_all=forbidden),
                calendar_store=NS(path=tmp_path / "jobs.json", list_jobs=forbidden))
    return NS(app=NS(state=stores), session=dict(active_platform="pds"),
              state=NS(auth_role="office_admin", auth_user=dict(id="admin")))


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))


def ledger(path, data):
    save(path, dict(version=1, items=data))


def read(req, doc):
    root = req.app.state.data_dir

    def tree():
        return {p.relative_to(root): (p.stat().st_mtime_ns, p.read_bytes() if p.is_file() else None)
                for p in root.rglob("*")}
    before = tree()
    reason = edit_hold(req, doc)
    assert before == tree()
    return reason


@pytest.mark.parametrize("state", ["Draft", "Sent"])
def test_plain_document_and_prepared_handoff_stay_editable(site, state):
    doc = dict(INVOICE, status=state)
    assert not read(site, doc)
    assert not read(site, dict(ESTIMATE, status=state))
    assert not read(site, dict(doc, paid="0.00"))
    ledger(qb._ledger_path(site), {NUMBER: dict(state="prepared_for_review", basis="accepted_email")})
    ledger(posting.journal(site), {"invoice:JS10002": dict(state="queued"), KEY: dict(state="cancelled")})
    ledger(desktop._path(site), dict(number_checks={KEY: dict(state="review", no_rows=True)}))
    ledger(tracker.ledger(site), dict(office_payments={NUMBER: [dict(paid=True), dict(paid=False)]}))
    save(mail._file(site), [dict(state=s, snapshot=dict(number=NUMBER, kind="invoice"))
                            for s in ("sent", "pending")])
    save(site.app.state.data_dir / "accounting_ledger" / "pds" / "payments.json",
         [dict(direction="paid", reference_id=NUMBER), dict(direction="received", reference_id="JS10002")])
    assert not read(site, doc)


@pytest.mark.parametrize("post,held", [
    (dict(state="queued"), True), (dict(state="issued"), True), (dict(state="created"), True),
    (dict(state="uncertain"), True), (dict(state="blocked", duplicate_candidate=dict(txn="record")), True),
    (dict(state="blocked", submitted_at="yesterday"), True), (dict(state="cancelled"), False),
    (dict(state="blocked"), False)])
def test_posting_activity(site, post, held):
    ledger(posting.journal(site), {KEY: post})
    assert bool(read(site, INVOICE)) is held
    assert not read(site, ESTIMATE)


@pytest.mark.parametrize("evidence", ["verified", "portal", "office_paid", "partial_payment",
                                       "reminder", "sending", "uncertain", "queued", "matched", "confirmed"])
def test_synced_paid_or_pending_records(site, evidence):
    if evidence == "verified":
        ledger(numbering._links_path(site), {KEY: dict(quickbooks_company_id="previous", quickbooks_record_id="id")})
    elif evidence == "portal":
        ledger(desktop._path(site), dict(portal_invoices={"key": dict(number=NUMBER, pay_url="https://example.test")}))
    elif evidence == "office_paid":
        ledger(tracker.ledger(site), dict(office_payments={NUMBER: [dict(paid=True)]}))
    elif evidence == "partial_payment":
        save(site.app.state.data_dir / "accounting_ledger" / "pds" / "payments.json",
             [dict(direction="received", reference_id=" js10001 ", amount="1.00")])
    elif evidence == "reminder":
        ledger(tracker.ledger(site), {"a" * 64: dict(history={NUMBER: {"today": dict(state="Sending")}})})
    elif evidence in {"sending", "uncertain"}:
        save(mail._file(site), [dict(state=evidence, snapshot=dict(number=NUMBER, kind="invoice"))])
    else:
        ledger(desktop._path(site), dict(number_checks={KEY: dict(state=evidence)}))
    assert read(site, INVOICE)
    assert not read(site, ESTIMATE)


@pytest.mark.parametrize("change", [
    dict(locked=True), dict(read_only=True), dict(quickbooks_number="5021"), dict(quickbooks_record_id="abc"),
    dict(amount_paid="1.00"), dict(status="Partially Paid"), dict(status="Synced"), dict(_read_only_pdf_fallback=True),
    dict(paid=True), dict(paid="4.00"), dict(invoice_purpose="materials_deposit"), dict(approved_at="today")])
def test_inline_holds(site, change):
    assert read(site, dict(INVOICE, **change))


@pytest.mark.parametrize("evidence", ["override", "calendar", "work", "converted", "deposit"])
def test_approval_or_conversion_applies_only_to_this_estimate(site, evidence):
    state = site.app.state
    number = ESTIMATE["number"]
    if evidence == "override":
        ledger(state.document_approvals_store.path, {"estimate:" + number: dict(approved=True)})
    elif evidence == "calendar":
        save(state.calendar_store.path, dict(jobs=[dict(approved=True, sent_quote_number=number)]))
    elif evidence == "work":
        save(state.calendar_store.path, dict(jobs=[dict(reception_intake_id="approved-estimate-" + number)]))
    else:
        state.documents_store.list_indexed_documents()[0].update(
            source_estimate_number=number, invoice_purpose="materials_deposit" if evidence == "deposit" else "standard")
    assert read(site, ESTIMATE)
    assert not read(site, dict(ESTIMATE, number="RE10002", filename="RE10002.pdf"))
    assert not read(site, INVOICE)


def test_unrelated_approval_and_no_backfills(site):
    state = site.app.state
    number = ESTIMATE["number"]
    ledger(state.document_approvals_store.path, {"estimate:" + number: dict(approved=False)})
    save(state.calendar_store.path, dict(jobs=[
        dict(platform="sdc", estimate_number=number, approved=True),
        dict(estimate_number="RE10002", approved=True),
        dict(estimate_number=number, approved=False, status="Quote Sent")]))
    assert not read(site, ESTIMATE)


def test_damaged_journal_holds_review_without_writing(site):
    posting.journal(site).write_text("incomplete")
    assert read(site, INVOICE)
    assert not read(site, ESTIMATE)
    site.app.state.document_approvals_store.path.write_text("incomplete")
    assert read(site, ESTIMATE)


def test_open_rechecks_external_queue_even_if_document_stamp_unchanged(site):
    command = "Invoice JS10001 please include PO #A-202 on this invoice."
    info = document_requests.intent("", command)
    preview = document_requests.resolve(site, "pds", info)
    assert preview["record"] == INVOICE["filename"]
    ledger(posting.journal(site), {KEY: dict(state="queued")})
    assert not document_requests.resolve(site, "pds", info).get("record")
    with pytest.raises(HTTPException) as err:
        document_requests.open_review(site, "pds", NS(ident="", command=command, stamp=preview["stamp"]))
    assert err.value.status_code == 409
