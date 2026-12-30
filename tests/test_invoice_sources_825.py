"""Draft Board and Dispatch agree on the job, charges and description choices."""
import pytest
from fastapi import HTTPException

from app.routers import documents
from app.services import pds_moses_batch as board
from test_board_estimate_812 import approve, estimate, row
from test_pds_billing_board_725 import invoice
from test_pds_conversation_615 import ctx


@pytest.mark.parametrize("role", ["tech", "lead", "hybrid", "office", "office_admin"])
def test_invoice_sources_access_and_parity(invoice, role):
    req, job = invoice
    alternate = estimate(invoice, work="Replace the hinge.")
    approved = estimate(invoice, work="Proposal Includes - Rear entry\nReplace the guide.")
    estimate(invoice, job_id="another-ticket")
    estimate(invoice, customer="Another customer")
    estimate(invoice, customer_id="another-account")
    excluded = estimate(invoice)
    approve(req, approved, True)
    import json
    path = req.app.state.data_dir / "document_approvals.json"
    data = json.loads(path.read_text())
    data["items"]["estimate:" + excluded["number"]] = {"approved": False}
    path.write_text(json.dumps(data))
    req.state.auth_role = role
    if role not in ("office", "office_admin"):
        with pytest.raises(HTTPException) as denied:
            documents.invoice_sources(req, job["id"])
        assert denied.value.status_code == 403
        return
    sources = documents.invoice_sources(req, job["id"])["items"]
    card = row(invoice)
    assert [doc["number"] for doc in sources] == card["estimate_choices"] == [approved["number"], alternate["number"]]
    assert [doc["approved"] for doc in sources] == [True, False]
    assert sources[0]["preview"] == card["estimate_previews"][approved["number"]]
    assert sources[0]["preview"]["total"] and "Rear entry" in sources[0]["preview"]["scope"]
    req.session["active_platform"] = "sdc"
    with pytest.raises(HTTPException) as denied:
        documents.invoice_sources(req, job["id"])
    assert denied.value.status_code == 403


@pytest.mark.parametrize("quoted", [False, True])
def test_same_charges_and_office_choice_of_scope(invoice, quoted):
    req, job = invoice
    doc = estimate(invoice, work="Proposal Includes - Rear entry\nReplace the guide.")
    source = documents.remaining_lines(req, doc["number"])
    packet = board.prepare(req, "invoice", job["id"], row(invoice)["revision"],
                           doc["number"], use_quoted_work=quoted)
    editor = packet["editor"]
    assert editor["items"] == source["items"] == doc["items"]
    if quoted:
        assert editor["work"] == source["quoted_work"]
        assert "Replaced the guide" in editor["work"] and "JOB COMPLETE" not in editor["work"]
    else:
        assert "Adjusted the closer" in editor["work"] and "Replaced" not in editor["work"]
    assert not board.mail._load(board.mail._file(req))


def test_conflicting_field_evidence_blocks_quoted_completion(invoice):
    req, job = invoice
    doc = estimate(invoice, work="Proposal Includes - Rear entry\nReplace the guide.")
    req.app.state.calendar_store.add_completion_form(job["id"], dict(
        technician_name="Field A", form_kind="completion",date="2026-12-08",time_in="09:00",time_out="10:00",door_type="Storefront",tech_notes="I adjusted the strike. Still will not latch."))
    with pytest.raises(HTTPException) as conflict:
        board.prepare(req, "invoice", job["id"], row(invoice)["revision"], doc["number"], use_quoted_work=True)
    assert conflict.value.status_code == 409 and "unfinished" in conflict.value.detail
    assert not board.packet_path(req,job["id"],"invoice").is_file()
