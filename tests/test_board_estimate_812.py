"""Invoice source choices on the Draft Board, using local jobs, drafts, and PDFs."""
import json

import pytest
from fastapi import HTTPException

from app.services import pds_materials_deposit, pds_moses_batch as board
from test_pds_billing_board_725 import invoice
from test_pds_conversation_615 import ctx


def estimate(invoice, **changes):
    req, job = invoice
    data = dict(
        job_id=job["id"], job_number=job["job_number"], customer=job["customer"], customer_id="customer1",
        work="Proposal Includes - Replace the closer", terms="Net 45", po_number="SITE-812", tax_rate=7.75,
        items=[
            dict(code="DC", description="Door closer", kind="part", qty=2, rate=85, taxable=True),
            dict(code="LABOR", description="Install closers", kind="labor", qty=1.5, rate=195, taxable=False),
        ],
    )
    return req.app.state.documents_store.create_pdf("estimate", {**data, **changes})


def approve(req, quote, approved):
    path = req.app.state.data_dir / "document_approvals.json"
    path.write_text(json.dumps({"items": {"estimate:" + quote["number"]: {"approved": approved}}}))


def row(invoice, *, saved=False):
    req, job = invoice
    return next(r for r in board.rows(req, saved=saved) if r["job_id"] == job["id"] and r["kind"] == "invoice")


def prepare(invoice, number=""):
    req, job = invoice
    return board.prepare(req, "invoice", job["id"], row(invoice)["revision"], number)


def assert_pending(invoice):
    req, job = invoice
    draft = row(invoice)
    assert draft["estimate_pending"] and row(invoice, saved=True)["estimate_pending"]
    assert not (draft["can_stage"] or draft["email_ready"] or draft["verify_lines"])
    for verified in (False, True):
        with pytest.raises(HTTPException) as error:
            board.stage_delivery(req, "invoice", job["id"], "", draft["revision"], verified_lines=verified)
        assert error.value.status_code == 409
    assert not any(d["type"] == "invoice" for d in req.app.state.documents_store.list_indexed_documents())


@pytest.mark.parametrize("late_quote", [False, True])
def test_unselected_estimate_blocks_staging_without_disturbing_draft(invoice, late_quote):
    req, job = invoice
    if late_quote:
        prepare(invoice)
        board.save(req, "invoice", job["id"], row(invoice)["revision"], {"work": "Adjusted rear door."}, True)
    quote = estimate(invoice)
    approve(req, quote, True)
    before = prepare(invoice)
    assert_pending(invoice)
    if late_quote:
        assert before["editor"]["work"] == "Adjusted rear door."
    assert prepare(invoice) == before


@pytest.mark.parametrize("explicit_prepare", [False, True])
def test_selected_estimate_survives_reopen_and_numbering(invoice, explicit_prepare):
    req, job = invoice
    store = req.app.state.documents_store
    quote = estimate(invoice)
    number = quote["number"]
    if explicit_prepare:
        original = prepare(invoice, number)
    else:
        original = prepare(invoice)
        assert_pending(invoice)
        editor = {key: quote[key] for key in ("items", "terms", "po_number", "tax_rate")}
        editor.update(source_estimate_number=number, work="Invoice Includes - Replaced the closers.")
        board.save(req, "invoice", job["id"], row(invoice)["revision"], editor, False)
    reopened = prepare(invoice)
    assert reopened["save_key"] == original["save_key"]
    assert reopened["quoted_version"] == board.signature(store.get_document(quote["filename"]))
    ready = row(invoice)
    assert not ready["estimate_pending"] and ready["can_stage"]
    assert ready["source_estimate_number"] == number
    staged = board.stage_delivery(req, "invoice", job["id"], "", ready["revision"])
    saved = store.get_document(staged["number"] + ".pdf")
    assert saved["save_key"] == original["save_key"]
    assert saved["source_estimate_number"] == number
    for key in ("items", "terms", "po_number", "tax_rate"):
        assert saved[key] == quote[key]
    assert not board.mail._load(board.mail._file(req))
    with pytest.raises(HTTPException):
        board.stage_delivery(req, "invoice", job["id"], "", ready["revision"])
    assert len(store.list_indexed_documents()) == 2


@pytest.mark.parametrize("use_estimate", [False, True])
def test_changed_estimate_requires_another_decision_or_review(invoice, use_estimate):
    req, job = invoice
    store = req.app.state.documents_store
    quote = estimate(invoice)
    original = prepare(invoice)
    chosen = dict(source_estimate_number=quote["number"], items=quote["items"]) if use_estimate else {
        "source_estimate_number": "", "work": "Invoice Includes - Adjusted the door."
    }
    board.save(req, "invoice", job["id"], row(invoice)["revision"], chosen, True)
    previous = row(invoice)
    assert previous["can_stage"] and not previous["estimate_pending"]
    preserved = prepare(invoice)
    assert preserved["save_key"] == original["save_key"]
    if not use_estimate:
        assert preserved["editor"]["items"] == original["editor"]["items"]
    store.update_document(quote["filename"], {"items": [dict(quote["items"][0], rate=185)]})
    with pytest.raises(HTTPException):
        board.save(req, "invoice", job["id"], previous["revision"], chosen, True)
    if use_estimate:
        changed = row(invoice)
        assert not changed["can_stage"] and not changed["email_ready"]
        assert any("estimate changed" in issue.lower() for issue in changed["issues"])
    else:
        assert_pending(invoice)
    assert prepare(invoice)["editor"] == preserved["editor"]


@pytest.mark.parametrize("case", ["job", "customer", "account", "declined", "followup", "empty"])
def test_ineligible_estimate_cannot_be_injected_into_an_invoice(invoice, case):
    req, job = invoice
    overrides = {
        "job": {"job_id": "another-job"}, "customer": {"customer": "Other Office"},
        "account": {"customer_id": "another-account"}, "empty": {"items": []},
    }
    quote = estimate(invoice, **overrides.get(case, {}))
    number = quote["number"]
    if case == "declined":
        approve(req, quote, False)
    if case == "followup":
        req.app.state.calendar_store.update_job(job["id"], dict(status="Complete/Quote", sent_quote_number=number))
    with pytest.raises(HTTPException):
        prepare(invoice, number)
    original = prepare(invoice)
    current = row(invoice)
    assert not current["estimate_pending"] and current["can_stage"]
    with pytest.raises(HTTPException):
        board.save(req, "invoice", job["id"], current["revision"], {"source_estimate_number": number}, False)
    assert prepare(invoice) == original
    if case == "followup":
        approve(req, quote, True)
        assert_pending(invoice)


def test_deposit_invoice_excludes_materials_already_billed(invoice):
    req, job = invoice
    quote = estimate(invoice, terms="100% materials deposit")
    preview = pds_materials_deposit.draft(req, quote["number"])
    deposit = pds_materials_deposit.draft(req, quote["number"], preview["digest"])
    draft = prepare(invoice, quote["number"])
    assert draft["editor"]["items"] == quote["items"][1:]
    assert deposit["saved_number"] in draft["editor"]["work"]
    staged = board.stage_delivery(req, "invoice", job["id"], "", row(invoice)["revision"])
    saved = req.app.state.documents_store.get_document(staged["number"] + ".pdf")
    assert saved["items"] == quote["items"][1:]
    assert saved["source_estimate_number"] == quote["number"]


def test_approval_change_invalidates_an_open_choice_and_revocation_stops_staging(invoice):
    req, job = invoice
    first = estimate(invoice)
    other = estimate(invoice, po_number="SITE-SECOND")
    prepare(invoice)
    previous = row(invoice)
    approve(req, other, True)
    current = row(invoice)
    assert set(current["estimate_choices"]) == {first["number"], other["number"]}
    assert current["approved_estimates"] == [other["number"]]
    with pytest.raises(HTTPException):
        board.save(req, "invoice", job["id"], previous["revision"], {"source_estimate_number": ""}, False)
    assert_pending(invoice)
    chosen = dict(source_estimate_number=other["number"], items=other["items"], po_number=other["po_number"])
    board.save(req, "invoice", job["id"], current["revision"], chosen, True)
    ready = row(invoice)
    assert ready["can_stage"]
    approve(req, other, False)
    changed = row(invoice)
    assert changed["estimate_choices"] == [first["number"]]
    assert not changed["can_stage"] and not changed["email_ready"]
    for revision in (ready["revision"], changed["revision"]):
        with pytest.raises(HTTPException):
            board.stage_delivery(req, "invoice", job["id"], "", revision)
    assert prepare(invoice)["editor"]["source_estimate_number"] == other["number"]


def test_keeping_or_clearing_the_draft_requires_an_explicit_source_decision(invoice):
    req, job = invoice
    estimate(invoice)
    prepare(invoice)
    board.save(req, "invoice", job["id"], row(invoice)["revision"], {"work": "Adjusted rear door."}, True)
    assert_pending(invoice)
    blank = {"source_estimate_number": "", "work": "", "items": []}
    board.save(req, "invoice", job["id"], row(invoice)["revision"], blank, False)
    current = row(invoice)
    assert not current["estimate_pending"] and not current["can_stage"] and not current["email_ready"]
    assert not prepare(invoice)["editor"]["items"]
    estimate(invoice, po_number="NEW-ORDER")
    assert_pending(invoice)


def test_invoice_source_preview_only_includes_eligible_quotes_and_approved_first(invoice):
    req, job = invoice
    first = estimate(invoice, work="Adjust rear closer.")
    other = estimate(invoice, work="Front door pivot adjustment.", po_number="FRONT")
    followup = estimate(invoice, work="Replace the door in a future visit.")
    approve(req, other, True)
    req.app.state.calendar_store.update_job(
        job["id"], dict(status="Complete/Quote", sent_quote_number=" #" + followup["number"].lower() + ".pdf ")
    )
    current = row(invoice)
    assert current["estimate_choices"] == [other["number"], first["number"]]
    previews = current["estimate_previews"]
    assert set(previews) == set(current["estimate_choices"])
    assert previews[other["number"]] == dict(
        scope="Front door pivot adjustment.", total="475.68", terms="Net 45", po="FRONT"
    )
    assert not board.invoice_estimates(job, [dict(other, platform="sdc"), dict(first, type="invoice")], {})
