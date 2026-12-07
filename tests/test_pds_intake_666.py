import json
from datetime import date
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.routers import calendar, pds_purchase_orders as orders
from app.services.calendar_store import CalendarStore
from app.services.pds_visit_slot import primary_visit
from test_pds_conversation_615 import ctx


@pytest.fixture
def intake(ctx, monkeypatch):
    req,_=ctx
    # Start with an empty calendar while retaining the shared test users.
    monkeypatch.setenv("DOORKS_DATA_DIR", str(req.app.state.data_dir / "intake"))
    req.app.state.calendar_store=CalendarStore(req.app.state.data_dir / "intake")
    path,_=orders._paths(req)
    path.write_text(json.dumps([dict(id="p1",po_number="PO-12",customer="Harbor Property",vendor="West Supply",total=123,status="Ordered")]))
    return req,path


def payload(**changes):
    defaults=dict(kind="dispatch",date="2026-12-09",customer="Harbor Property",status="Parts on Order",
                  supplier_po_reference="PO-12",po_number="CUSTOMER-81",intake_request_id=uuid4(),link_supplier_po=True)
    return calendar.JobCreate(**{**defaults,**changes})


def save(req, data):
    return calendar.create_job(req,data,None)["job"]


def test_recover_po_write_failure_and_exact_replay(intake,monkeypatch):
    req,path=intake
    data=payload()
    with monkeypatch.context() as isolated:
        def interrupt(*args):
            raise OSError("temporary")
        isolated.setattr(orders,"_write",interrupt)
        with pytest.raises(HTTPException) as failure:
            save(req,data)
        assert failure.value.status_code==503
    only,=req.app.state.calendar_store.list_jobs()
    saved=save(req,data)
    assert saved["id"]==only["id"]==save(req,data)["id"]
    po,=json.loads(path.read_text())
    assert (po["job_id"],po["work_order_number"],po["total"],po["status"])==(only["id"],only["job_number"],123,"Ordered")
    assert saved["parts_order"]["po_number"]=="PO-12" and saved["po_number"]=="CUSTOMER-81"
    with pytest.raises(HTTPException):
        save(req,data.model_copy(update={"job_notes":"Different intent"}))
    assert len(req.app.state.calendar_store.list_jobs())==1


@pytest.mark.parametrize("changes",[{"customer":"Different"}, {"job_id":"another-job"}, {"status":"Cancelled"}, {"work_order":"OTHER-22"}])
def test_conflict_precedes_any_creation(intake,changes):
    req,path=intake
    po,=json.loads(path.read_text())
    path.write_text(json.dumps([{**po,**changes}]))
    before=path.read_bytes()
    with pytest.raises(HTTPException) as conflict:save(req,payload())
    assert conflict.value.status_code==409 and path.read_bytes()==before and req.app.state.calendar_store.list_jobs()==[]


def test_two_dispatchers_cannot_claim_one_po(intake):
    req,path=intake
    def attempt(data):
        try:return save(req,data)["id"]
        except HTTPException as conflict:return conflict.status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(attempt,[payload(),payload()]))
    po,=json.loads(path.read_text())
    assert 409 in results and po["job_id"] in results and len(req.app.state.calendar_store.list_jobs())==1


@pytest.mark.parametrize("reference",["","VENDOR-771"])
def test_parts_status_permits_optional_external_reference(intake,reference):
    req,path=intake
    before=path.read_bytes()
    job=save(req,payload(link_supplier_po=False,supplier_po_reference=reference))
    assert job["parts_order"]["po_number"]==reference and path.read_bytes()==before


def test_schedule_crew_and_optional_numbers(intake):
    req,_=intake
    data=payload(status="Scheduled",link_supplier_po=False,supplier_po_reference="",initial_visit={"employee_ids":["d","d2"],"order":2})
    job=save(req,data)
    visit=primary_visit(job)
    assert (job["status"],visit["employee_ids"],visit["time"],visit["order"])==("Scheduled",["d","d2"],"","2")
    assert job["job_number"] and save(req,data)["id"]==job["id"]


@pytest.mark.parametrize("visit",[{"employee_ids":["gone"]},{"employee_ids":["v"]},{"employee_ids":["d","d"]}])
def test_bad_crew_leaves_no_ticket(intake,visit):
    req,_=intake
    req.app.state.employees_store.list().append(dict(id="v",name="Victoria Williamson",role="office"))
    with pytest.raises(HTTPException) as failed:
        save(req,payload(status="Scheduled",link_supplier_po=False,supplier_po_reference="",initial_visit=visit))
    assert failed.value.status_code==422 and not req.app.state.calendar_store.list_jobs()


@pytest.mark.parametrize("visit",[{"time":"24:99"},{"order":0},{"order":100}])
def test_invalid_visit_input(visit):
    with pytest.raises(ValidationError):payload(initial_visit=visit)


@pytest.mark.parametrize("role",["tech","lead","hybrid"])
def test_field_staff_cannot_assign_crew_or_claim_order(intake,role):
    req,path=intake
    req.state.auth_role=role
    for data in [payload(),payload(status="Scheduled",initial_visit={"employee_ids":["d"]},link_supplier_po=False,supplier_po_reference="")]:
        with pytest.raises(HTTPException) as failed:save(req,data)
        assert failed.value.status_code==403
    assert not req.app.state.calendar_store.list_jobs()


def test_moses_undated_task_then_spoken_date_correction(ctx):
    from app.routers import pds_calendar_tasks
    from test_pds_review_660 import Draft
    req,_=ctx
    chat=Draft(req)
    reply=chat.turn("Create a new task to pick up pivots, leave it unscheduled")
    assert reply["task_decision"] and "Open work" in reply["answer"]
    assert reply["field_draft"]["values"]["title"]=="pick up pivots"
    assert not pds_calendar_tasks.listing(req)["items"]
    assert "in Open work" in chat.turn("yes confirm")["answer"]
    row,=pds_calendar_tasks.listing(req)["items"]
    assert row["date"]==""
    reply=chat.turn("Create a task to pick up glass tomorrow")
    assert reply["field_draft"]["values"]["date"]
    reply=chat.turn("Actually, leave it unscheduled")
    assert reply["task_decision"] and not reply["field_draft"]["values"]["date"]
    assert "Canceled" in chat.turn("cancel")["answer"]
    assert len(pds_calendar_tasks.listing(req)["items"])==1

@pytest.mark.parametrize("kind,status", [("dispatch","Dispatch"),("sales_lead","Sales Lead"),("dispatch","Parts on Order")])
def test_explicit_intake_date_places_visit_without_changing_workflow(intake,kind,status):
    from app.services.pds_visit_slot import open_work_bucket, primary_on_calendar
    req,_=intake
    detail=dict(kind=kind,status=status,supplier_po_reference="",link_supplier_po=False)
    placed=save(req,payload(**detail))
    assert placed["status"]==status and primary_on_calendar(placed) and not open_work_bucket(placed)
    response=calendar.calendar_day(req,date(2026,12,9),1,None)
    assert any(j["id"]==placed["id"] for j in response["jobs"])
    stored=req.app.state.calendar_store
    moved=stored.move_to_open_work(placed["id"],placed["date"],status,placed["updated_at"],{})
    assert not primary_on_calendar(moved) and open_work_bucket(moved)
    empty=save(req,payload(**detail,date=""))
    assert not primary_on_calendar(empty) and open_work_bucket(empty)
