from datetime import date
from fastapi import HTTPException
import pytest
from app.services import moses_schedule_lookup, pds_conversation_tasks, pds_quickbooks_bridge, pds_quickbooks_purchase_orders
from moses_conversation_matrix import Dialogue
from test_pds_conversation_615 import ctx

@pytest.mark.parametrize("modification", [{"status":"Cancelled"},{"assigned_employee_ids":["d2"]},{"customer":"Another business"}])
def test_ticket_changed_after_assignment_review(ctx, monkeypatch, modification):
    request,_ = ctx
    for module in (moses_schedule_lookup,pds_conversation_tasks):
        monkeypatch.setattr(module,"office_today",lambda:date(2026,12,2))
    store = request.app.state.calendar_store
    job = store.create_job(dict(customer="Harbor School",kind="dispatch",date="2026-12-02",job_number="1226-99",status="New"))
    chat = Dialogue(request,"")
    chat.turn("Schedule Drew Hill for job #1226-99 tomorrow as his first job.","1226-99")
    store.update_job(job["id"],modification)
    try:
        answer = chat.turn("Confirm.")["answer"]
        assert "changed" in answer or "review" in answer.lower(),answer
    except HTTPException as error:
        assert error.status_code==409
    saved = store.get_job(job["id"])
    assert all(saved[k]==v for k,v in modification.items())
    assert saved["date"]=="2026-12-02"

def test_ready_counts_skip_previous_handoffs(monkeypatch):
    rows=[dict(ready=True,handoff_status="not_prepared"),dict(ready=False,handoff_status="not_prepared"),dict(ready=True,handoff_status="prepared_for_review")]
    monkeypatch.setattr(pds_quickbooks_bridge,"preview",lambda _:{"invoices":rows})
    monkeypatch.setattr(pds_quickbooks_purchase_orders,"preview",lambda _:{"purchase_orders":rows})
    assert pds_quickbooks_bridge.handoff_counts(None)==dict(invoices=1,purchase_orders=1)
