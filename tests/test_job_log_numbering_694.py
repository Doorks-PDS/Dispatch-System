"""PDS folder numbers survive competing intake, cancellation and the month boundary."""
import json
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.routers import calendar, pds_job_log as api
from app.services import pds_job_log as log
from app.services.calendar_store import CalendarStore
from test_pds_job_log_693 import office, intake, read


def test_compile_current_months_without_changing_ticket_numbers_or_counters(office):
    store = office.app.state.calendar_store
    old = [
        dict(id="a", job_number="1226-1", kind="dispatch", customer="First", date="2027-01-10"),
        dict(id="b", job_number="1226-10", kind="dispatch", customer="Tenth", contact="Kit", description="Inspect door"),
        dict(id="c", job_number="1226-02", kind="dispatch", customer="Second", caller_name="Reception",contact="Site"),
        dict(id="d", job_number="1126-12", kind="dispatch", customer="Prior",date="2026-12-03"),
        dict(id="lead", job_number="100037", kind="sales_lead",date="2026-12-01"),
        dict(id="other", job_number="1126-7", kind="dispatch", platform="sdc"),
    ]
    state = {"jobs":old, "dispatch_counters":{"1226":24}}
    store.path.write_text(json.dumps(state))
    fresh=CalendarStore(store.project_root)
    office.app.state.calendar_store=fresh
    dec=read(office)
    assert [r["job_number"] for r in dec["rows"]]==["1226-10","1226-02","1226-1"]
    assert dec["rows"][0]["caller_name"]=="Kit" and dec["rows"][0]["description"]=="Inspect door"
    assert dec["rows"][1]["caller_name"]=="Reception" and dec["next_number"]=="1226-24"
    assert [r["job_id"] for r in read(office,"2026-11")["rows"]]==["d"]
    reloaded=CalendarStore(store.project_root)._load()
    assert [j["job_number"] for j in reloaded["jobs"]]==[j["job_number"] for j in old]
    assert reloaded["dispatch_counters"]==state["dispatch_counters"] and len(reloaded["job_log"])==4


def test_preexisting_duplicate_numbers_share_a_row_and_keep_both_tickets(office):
    store=office.app.state.calendar_store
    store.path.write_text(json.dumps({"jobs":[dict(id=i,job_number=n,customer=c,kind="dispatch")
        for i,n,c in [("a","1226-2","A"),("b","12-26-02","B")]]}))
    result=read(office)
    row,=result["rows"]
    assert {r["job_id"] for r in [row,*row["other_records"]]}=={"a","b"}
    assert result["next_number"]=="1226-3"
    assert api.monthly(office,"2026-12","B",0,75)["matched"]==1


def test_folder_reservations_are_atomic_idempotent_and_immutable(office,monkeypatch):
    keys=[uuid4() for _ in range(4)]
    def reserve(k):return api.reserve(office,k)["job_number"]
    with ThreadPoolExecutor(6) as pool:
        numbers=list(pool.map(reserve,keys+keys))
    assert numbers[:4]==numbers[4:] and len(set(numbers))==4
    assert read(office)["total"]==0 and read(office)["next_number"]=="1226-5"
    with pytest.raises(HTTPException):
        intake(office,intake_request_id=keys[0],job_number=numbers[1])
    with pytest.raises(HTTPException):
        intake(office,job_number="1226-99")
    monkeypatch.setattr(log,"office_day",lambda:"2027-01-01")
    actual=intake(office,intake_request_id=keys[0],job_number=numbers[0],caller_name="",contact="Site")
    assert read(office)["rows"][0]["caller_name"]=="Site" and actual["job_number"]==reserve(keys[0])
    assert reserve(uuid4())=="0127-1"
    for update in [dict(job_number=numbers[1]),dict(job_number=""),dict(kind="sales_lead")]:
        with pytest.raises(HTTPException):
            calendar.update_job(office,actual["id"],calendar.JobUpdate(**update),None)
    assert calendar.update_job(office,actual["id"],calendar.JobUpdate(job_number=numbers[0], job_notes="Work"),None)["job"]["job_number"]==numbers[0]
    office.state.auth_user={"id":"other","name":"Other"}
    with pytest.raises(HTTPException):
        intake(office,intake_request_id=keys[1],job_number=numbers[1])
    assert api.reserve(office,keys[1])["job_number"]=="0127-2"


def test_convert_existing_lead_assigns_a_dispatch_number(office):
    store=office.app.state.calendar_store
    lead=store.create_job({"kind":"sales_lead","date":"2026-12-02","customer":"Example"})
    job=calendar.update_job(office,lead["id"],calendar.JobUpdate(kind="dispatch",status="Dispatch"),None)["job"]
    assert job["job_number"]=="1226-1" and read(office)["rows"][0]["job_id"]==lead["id"]
    with pytest.raises(HTTPException):
        calendar.update_job(office,job["id"],calendar.JobUpdate(job_number=lead["job_number"]),None)
