"""Office review and job assignments use current records without changing the status workflow."""
import json
from pathlib import Path

import pytest
from fastapi import HTTPException

from app.routers import pds_personal_paperwork as paperwork
from app.services import moses_pds_document_email as mail
from app.services.pds_quote_followup import pending_documents
from test_pds_conversation_615 import ctx


def test_assignment_review_and_terminal_tickets(ctx):
    request, job = ctx
    store = request.app.state.calendar_store
    def visible():
        return {row["id"]:row for row in paperwork.document_review(request)["jobs"]}
    store.update_job(job["id"], {"status":"Quote","quote_assigned_to":"Jason Office","estimate_number":"EXT-41"})
    assert visible()[job["id"]]["review_documents"] == ("estimate",)
    assert pending_documents(store.get_job(job["id"])) == ("estimate",)
    store.update_job(job["id"], {"status":"Complete","quote_assigned_to":"","invoice_assigned_to":""})
    assert visible()[job["id"]]["review_documents"] == ("invoice",)
    assert not pending_documents(store.get_job(job["id"]))
    for status in ("Dispatch","Done","Cancelled"):
        store.update_job(job["id"], {"status":status, "quote_assigned_to":"Jason Office"})
        assert job["id"] not in visible() and not pending_documents(store.get_job(job["id"]))


def test_existing_invoice_draft_stays_until_sent(ctx):
    request, job = ctx
    store = request.app.state.calendar_store
    registry = request.app.state.documents_store
    doc = registry.create_pdf("invoice",dict(number="JS00123",customer=job["customer"],
            job_id=job["id"],job_number=job["job_number"], items=[]))
    number=doc["number"]
    store.update_job(job["id"],{"status":"Complete/Quote","invoice_assigned_to":"Jason Office","invoice_number":number})
    before=Path(store.path).read_bytes()
    def kinds():
        return next(r for r in paperwork.document_review(request)["jobs"] if r["id"]==job["id"])["review_documents"]
    assert kinds()==("estimate","invoice")
    path=mail._file(request)
    path.write_text(json.dumps([{"state":"sent","snapshot":{"number":number,"job_id":job["id"],"kind":"invoice"}}]))
    assert kinds()==("estimate",)
    assert Path(store.path).read_bytes()==before


def test_quick_edit_preserves_numbering_and_rejects_stale_or_field_changes(ctx):
    request,job=ctx
    store=request.app.state.calendar_store
    store.update_job(job["id"],{"status":"Quote"})
    edit=paperwork.QuoteQuickEdit(previous_status="Quote",previous_owner="",previous_number="",
                                  employee_id="j",estimate_number="EXT-723")
    assert paperwork.edit_quote(job["id"],edit,request)["ok"]
    fresh=store.get_job(job["id"])
    assert (fresh["quote_assigned_to"],fresh["estimate_number"],fresh["status"])==("Jason Office","EXT-723","Quote")
    assert not request.app.state.documents_store.list_documents()
    with pytest.raises(HTTPException) as conflict:
        paperwork.edit_quote(job["id"],edit,request)
    assert conflict.value.status_code==409
    request.state.auth_role="tech"
    with pytest.raises(HTTPException) as denied:
        paperwork.edit_quote(job["id"],edit,request)
    assert denied.value.status_code==403


def test_sent_reference_is_independent_and_stale_edits_conflict(ctx):
    request, job = ctx
    store = request.app.state.calendar_store
    store.update_job(job["id"], {"status":"Quote", "estimate_number":"INTERNAL-31"})
    change = paperwork.QuoteQuickEdit(previous_status="Quote",previous_owner="",previous_number="INTERNAL-31",
                                      sent_quote_number="EXT-88",previous_sent_number="")
    paperwork.edit_quote(job["id"], change, request)
    row = store.get_job(job["id"])
    assert (row["estimate_number"],row["sent_quote_number"]) == ("INTERNAL-31","EXT-88")
    assert job["id"] not in {j["id"] for j in paperwork.document_review(request)["jobs"]}
    with pytest.raises(HTTPException) as conflict:
        paperwork.edit_quote(job["id"],change,request)
    assert conflict.value.status_code == 409


def test_combined_owner_edits_are_atomic_and_respect_office_roles(ctx):
    request, job = ctx
    store = request.app.state.calendar_store
    store.update_job(job["id"], {"status":"Complete/Quote", "sent_quote_number":"SENT-OLD"})
    edit = paperwork.QuoteQuickEdit(previous_status="Complete/Quote", previous_owner="", previous_number="",
                                    previous_invoice_owner="", employee_id="j", invoice_employee_id="j")
    request.state.auth_role="lead"
    with pytest.raises(HTTPException) as forbidden:
        paperwork.edit_quote(job["id"],edit,request)
    assert forbidden.value.status_code==403 and not store.get_job(job["id"]).get("quote_assigned_to")
    request.state.auth_role="office_admin"
    paperwork.edit_quote(job["id"],edit,request)
    old = store.get_job(job["id"])
    assert (old["quote_assigned_to"],old["invoice_assigned_to"],old["sent_quote_number"])==("Jason Office","Jason Office","SENT-OLD")
    stale = edit.model_copy(update={"previous_owner":"Jason Office","employee_id":"","invoice_employee_id":""})
    with pytest.raises(HTTPException) as conflict:
        paperwork.edit_quote(job["id"],stale,request)
    assert conflict.value.status_code==409 and store.get_job(job["id"])==old
