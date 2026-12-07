from datetime import date
from uuid import uuid4

from fastapi import HTTPException
import pytest

from app.routers import pds_calendar_queue as queue, pds_calendar_tasks as tasks
from app.services.pds_visit_slot import awaits_calendar_date, primary_visit
from test_moses_office_662 import Dialog, desk, ctx


@pytest.fixture
def sites(desk):
    req, _ = desk
    store = req.app.state.calendar_store
    return req, [store.create_job(dict(customer="Harbor Square", address=site, date="2026-12-07",
                                      kind=kind, estimate_number="RE301", invoice_number="JS501", po_number="AP504"))
                 for site,kind in [("112 Maple Drive","dispatch"),("221 Bay Road","sales_lead")]]


@pytest.mark.parametrize("term",["harbor bay","221","RE301","JS501","AP504"])
def test_search_and_filters(sites,term):
    req, jobs = sites
    result = queue.listing(req,term,"sales_lead",0,1)
    assert result["total"]==1 and result["items"][0]["id"]==jobs[1]["id"]


@pytest.mark.parametrize("attr,value",[("status","Quote"),("assigned_employee_ids",["d"]),("stop_order","2"),
                                       ("scheduled_time","10:30"),("source","LEGACY import"),("planned_employee_ids",["d"]),
                                       ("scheduled_date","2026-12-24"),("calendar_queue_placed_date","2026-12-07")])
def test_only_unplaced_work(sites,attr,value):
    assert not awaits_calendar_date({**sites[1][0],attr:value})


@pytest.mark.parametrize("role",["tech","lead","hybrid"])
def test_field_cannot_use_office_queue(sites,role):
    req,jobs=sites
    req.state.auth_role=role
    with pytest.raises(HTTPException) as exc:
        queue.queue_items(req)
    assert exc.value.status_code==403
    with pytest.raises(HTTPException) as exc:
        queue.place(jobs[0]["id"],queue.Placement(day="2026-12-05",kind="dispatch"),req)
    assert exc.value.status_code==403


def test_place_idempotency_and_other_dispatcher(sites):
    req,jobs=sites
    key=jobs[0]["id"]
    def put(day):
        return queue.place(key,queue.Placement(kind="dispatch",previous="2026-12-07",day=day),req)
    assert put("2026-12-06")==put("2026-12-06")
    with pytest.raises(HTTPException) as exc:put("2026-12-12")
    assert exc.value.status_code==409
    stored=req.app.state.calendar_store.get_job(key)
    assert stored["date"]=="2026-12-06" and stored["status"]=="Dispatch"
    assert not any(primary_visit(stored)[k] for k in ("employee_ids","time","order"))
    assert key not in {r["id"] for r in queue.queue_items(req)}


def test_undated_tasks_and_stale_placement(sites):
    req,_=sites
    key=str(uuid4())
    draft=tasks.TaskEdit(id=key,title="Get signed handover",date=None)
    saved=tasks.save(draft,req)
    assert any(r["id"]==key for r in queue.queue_items(req))
    assert not list(tasks.open_dates(saved,date(2026,12,1),date(2026,12,31)))
    with pytest.raises(HTTPException):tasks.save(draft.model_copy(update={"repeat_months":1}),req)
    p=queue.Placement(kind="task",revision=saved["revision"],day="2026-12-05")
    assert queue.place(key,p,req)==queue.place(key,p,req)
    assert tasks.read(tasks.path_for(req))[key]["date"]=="2026-12-05"
    with pytest.raises(HTTPException):queue.place(key,p.model_copy(update={"day":date(2026,12,6)}),req)


def test_moses_two_sites_correction_and_confirmation(sites):
    req,jobs=sites
    c=Dialog(req)
    answer=c.turn("Um, could you put Harbor Square from the open work bin on Monday?")
    assert "112 Maple" in answer["answer"] and "221 Bay" in answer["answer"]
    a=c.turn("Uh, the 221 Bay Road one")
    assert "2026-12-07" in a["answer"] and a["task_decision"]
    a=c.turn("Wait, actually Tuesday instead")
    assert "2026-12-08" in a["answer"] and a["task_decision"]
    assert req.app.state.calendar_store.get_job(jobs[1]["id"])["date"]=="2026-12-07"
    assert c.turn("yes confirm")["schedule_changed"]
    assert req.app.state.calendar_store.get_job(jobs[1]["id"])["date"]=="2026-12-08"
    assert req.app.state.calendar_store.get_job(jobs[0]["id"])["date"]=="2026-12-07"


@pytest.mark.parametrize("phrase",["What if we put Harbor Square from the open work bin on Tuesday?",
                                    "Put Harbor Square from the open work bin on Tuesday at 9 AM",
                                    "Put Harbor Square from the open work bin on Tuesday and email the customer"])
def test_moses_does_not_guess_commitments(sites,phrase):
    req,jobs=sites
    out=Dialog(req).turn(phrase)
    assert "task_decision" not in out and not out.get("schedule_changed")
    assert all(req.app.state.calendar_store.get_job(j["id"])["date"]==j["date"] for j in jobs)


def test_moses_search_cancel_and_permission(sites):
    req,jobs=sites
    c=Dialog(req)
    assert "Harbor Square" in c.turn("What still needs a date?")["answer"]
    assert "221 Bay" in c.turn("Pencil 221 Bay from the scheduling bin in for tomorrow")["answer"]
    assert "Canceled" in c.turn("cancel")["answer"]
    req.state.auth_role="tech"
    assert "Harbor Square" not in Dialog(req).turn("What's in the open work bin?")["answer"]


def test_single_turn_spoken_correction(sites):
    req,jobs=sites
    c=Dialog(req)
    out=c.turn("Put 221 Bay Road from the open work bin on Monday, sorry, make that Tuesday")
    assert "221 Bay" in out["answer"] and "2026-12-08" in out["answer"] and out["task_decision"]
    c.turn("cancel")
    assert req.app.state.calendar_store.get_job(jobs[1]["id"])["date"]=="2026-12-07"


def test_simultaneous_placements(sites):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    req,jobs=sites
    start=Barrier(2)
    def place(day):
        start.wait()
        try:
            return queue.place(jobs[0]["id"],queue.Placement(day=day,previous="2026-12-07",kind="dispatch"),req)["day"]
        except HTTPException as exc:
            return exc.status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(place,["2026-12-05","2026-12-06"]))
    assert 409 in results
    assert req.app.state.calendar_store.get_job(jobs[0]["id"])["date"] in results


def test_new_address_requires_fresh_review(sites):
    req,jobs=sites
    c=Dialog(req)
    assert c.turn("Place 221 Bay Road from the calendar queue on Tuesday")["task_decision"]
    req.app.state.calendar_store.update_job(jobs[1]["id"],{"address":"240 Elm Avenue"})
    assert "changed" in c.turn("yes confirm")["answer"]
    assert req.app.state.calendar_store.get_job(jobs[1]["id"])["date"]=="2026-12-07"

def test_scheduled_lead_retains_number_kind_and_history_and_can_reopen(sites):
    req,jobs=sites
    job=jobs[1]
    data=queue.Placement(kind="sales_lead",previous=job["date"],day=job["date"])
    queue.place(job["id"],data,req)
    queue.place(job["id"],data,req)
    store=req.app.state.calendar_store
    saved=store.get_job(job["id"])
    assert (saved["kind"],saved["job_number"],saved["status"])==("sales_lead",job["job_number"],"Sales Lead")
    assert saved["status_history"]==job["status_history"]
    assert not primary_visit(saved)["employee_ids"]
    store.update_job(job["id"],{"status":"Scheduled"})
    changed=store.update_job(job["id"],{"status":"Sales Lead"})
    assert not any(r["id"]==job["id"] for r in queue.queue_items(req))
    queue.move_to_open_work(job["id"],queue.Unplace(previous=changed["date"],status=changed["status"],updated_at=changed["updated_at"]),req)
    assert any(r["id"]==job["id"] for r in queue.queue_items(req))


def test_expanded_work_has_site_specific_references(sites):
    import json
    req, (maple, bay) = sites
    req.app.state.calendar_store.update_job(maple["id"], {"contact": "Jamie Fielding", "description": "West entrance closer leaks."})
    path, _ = queue.purchase_orders._paths(req)
    path.write_text(json.dumps([{"job_id": maple["id"], "po_number": "VPO-42"},
                                {"job_id": bay["id"], "po_number": "VPO-52"},
                                {"job_id": maple["id"], "po_number": "VPO-42"}, None]))
    row, = queue.listing(req, "Fielding VPO-42", None, 0, 16)["items"]
    assert (row["id"], row["customer_po"], row["supplier_pos"]) == (maple["id"], "AP504", ["VPO-42"])
    assert row["description"] == "West entrance closer leaks."
    assert queue.listing(req, "Fielding VPO-52", None, 0, 16)["total"] == 0
    path.write_text("{")
    assert queue.listing(req, "Fielding", None, 0, 16)["items"][0]["id"] == maple["id"]


def test_overdue_pickup_survives_with_assignee_and_stale_moves_are_rejected(sites,monkeypatch):
    req,_=sites
    monkeypatch.setattr(queue,'office_today',lambda:date(2026,12,4))
    key=str(uuid4())
    saved=tasks.save(tasks.TaskEdit(id=key,title='Pickup',notes='Counter order',employee_id='d',date='2026-12-03'),req)
    row=next(r for r in queue.queue_items(req) if r['id']==key)
    assert row['previous']=='2026-12-03' and row['task']['employee_id']=='d'
    move=queue.Placement(kind='task',revision=saved['revision'],previous=row['previous'],day='2026-12-07')
    queue.place(key,move,req)
    assert not any(r['id']==key for r in queue.queue_items(req))
    assert tasks.read(tasks.path_for(req))[key]['employee_id']=='d'
    with pytest.raises(HTTPException):queue.place(key,move.model_copy(update={'day':date(2026,12,8)}),req)


def test_old_placement_that_reverted_to_dispatch(sites):
    from app.services.pds_visit_slot import open_work_bucket, primary_on_calendar
    _, jobs = sites
    job = dict(jobs[0], date="2026-12-08", scheduled_date="2026-12-08",
               status_history=[{"from":"Scheduled","to":"Dispatch"}])
    assert primary_on_calendar(job) and not open_work_bucket(job)
    assert open_work_bucket(dict(job,calendar_queue_reopened=True))=="dispatch"
    assert open_work_bucket(dict(job,status_history=[]))=="dispatch"
