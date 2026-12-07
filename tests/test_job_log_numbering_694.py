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


def test_cancelled_failed_concurrent_and_replayed_intake(office,monkeypatch):
    keys=[uuid4() for _ in range(4)]
    def preview(k):return api.preview(office,k)["job_number"]
    store=office.app.state.calendar_store
    initial=store.path.read_bytes()
    with ThreadPoolExecutor(6) as pool:
        numbers=list(pool.map(preview, keys+keys))
    assert set(numbers)=={"1226-1"} and read(office)["next_number"]=="1226-1"
    with pytest.raises(HTTPException):
        intake(office,intake_request_id=keys[0],job_number="manual")
    assert read(office)["total"]==0 and store.path.read_bytes()==initial
    with ThreadPoolExecutor(6) as pool:
        saved=list(pool.map(lambda k:intake(office,intake_request_id=k,job_number="1226-1"), keys[:3]+keys[:3]))
    assert len({j["id"] for j in saved})==3
    assert {j["job_number"] for j in saved}=={"1226-1","1226-2","1226-3"}
    assert read(office)["total"]==3 and read(office)["next_number"]=="1226-4"
    assert preview(keys[0])==saved[0]["job_number"]
    monkeypatch.setattr(log,"office_day",lambda:"2027-01-01")
    actual=intake(office,intake_request_id=keys[3],job_number=numbers[3])
    assert actual["job_number"]=="0127-1" and preview(uuid4())=="0127-2"
    for update in [dict(job_number="0127-99"),dict(job_number=""),dict(kind="sales_lead")]:
        with pytest.raises(HTTPException):
            calendar.update_job(office,actual["id"],calendar.JobUpdate(**update),None)


@pytest.mark.parametrize("blocked",["","undated","external","occupied","history"])
def test_december_repair_and_proven_gaps_only(office, blocked):
    from app.services import pds_december_number_repair as repair
    from app.services.pds_visit_slot import open_work_bucket, primary_on_calendar
    from types import SimpleNamespace
    db=office.app.state.calendar_store
    db.legacy_store=SimpleNamespace(records=[])
    data=db._load()
    data.update(dispatch_counters={"1226":29},dispatch_reservations={str(n):"1226-"+str(n) for n in (24,25,27,28)})
    db._save(data)
    job=intake(office,date="2026-12-07")
    data=db._load()
    source=data["jobs"][0]
    source.update(job_number="1226-26",created_at="2026-12-07T14:30:00+00:00")
    source.pop("intake_calendar_date",None)  # Saved with the previous release.
    if blocked=="undated":
        source["date"]=""
        source.pop("desk_intake_key",None)
    row=data["job_log"].pop(job["job_number"])
    data["job_log"]["1226-26"]={**row,"job_number":"1226-26","logged_date":"2026-12-07"}
    if blocked=="external":
        (db.data_dir/"linked.json").write_text('{"document":"WO #12-26-026"}')
    if blocked=="occupied":
        db.legacy_store.records.append(dict(job_number="12-26-024"))
    if blocked=="history":
        data["job_log"]["1226-26:old"]={**row,"job_id":"another","job_number":"1226-26"}
    db._save(data)
    before=db.path.read_bytes()
    result=repair.correct(db)
    if blocked in {"external","occupied","history"}:
        assert result.startswith("held") and db.path.read_bytes()==before
        return
    assert result=="applied; calendar=True" and repair.correct(db)=="already applied"
    corrected=db.get_job(job["id"])
    assert corrected["job_number"]=="1226-24" and corrected["customer"]==job["customer"]
    assert primary_on_calendar(corrected) and not open_work_bucket(corrected)
    assert read(office)["rows"][0]["job_id"]==job["id"] and read(office)["next_number"]=="1226-25"
    assert [intake(office)["job_number"] for _ in range(5)]==[f"1226-{n}" for n in (25,26,27,28,29)]



def test_convert_existing_lead_assigns_a_dispatch_number(office):
    store=office.app.state.calendar_store
    lead=store.create_job({"kind":"sales_lead","date":"2026-12-02","customer":"Example"})
    job=calendar.update_job(office,lead["id"],calendar.JobUpdate(kind="dispatch",status="Dispatch"),None)["job"]
    assert job["job_number"]=="1226-1" and read(office)["rows"][0]["job_id"]==lead["id"]
    with pytest.raises(HTTPException):
        calendar.update_job(office,job["id"],calendar.JobUpdate(job_number=lead["job_number"]),None)
