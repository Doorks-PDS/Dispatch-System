from concurrent.futures import ThreadPoolExecutor
from datetime import date
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.routers import doorks_assistant, auth, pds_calendar_tasks
from app.services import login_guard, moses_schedule_lookup, staff_sessions
from app.services.timecards_store import TimeCardsStore
from test_pds_conversation_615 import Conversation, ctx


class Draft(Conversation):
    def turn(self,text,edits=None):
        p=self.payload(text)
        if edits:
            p.task_context.draft_edits=edits
        r=doorks_assistant.chat(p,self.r)
        self.version=r["task_version"]
        return r


@pytest.mark.parametrize("kind,label",[("dispatch","dispatch"),("sales lead","sales_lead")])
def test_spoken_intake_correction_expanded_form_and_single_commit(ctx,kind,label):
    req,_=ctx
    c=Draft(req)
    req.app.state.crm_store=SimpleNamespace(list_customers=lambda:[])
    store=req.app.state.calendar_store
    before=len(store.list_jobs())
    r=c.turn(f"Hey Moses, create a new {kind} for Acme. The address is 19 Pine. The contact is Dana. The job description is the front entry closer leaks.")
    assert r.get("task_decision"),r
    assert r["field_draft"]["kind"]==label and r["field_draft"]["values"]["address"]=="19 Pine"
    stale=c.payload("yes, confirm")
    r=c.turn("Actually, the address is 91 Pine")
    assert "91 Pine" in r["answer"] and "19 Pine" not in r["answer"]
    r=c.turn("Review my changes",{"contact":"Dana Rivera","date":"2026-12-09"})
    assert r["task_decision"] and "Dana Rivera" in r["answer"] and "2026-12-09" in r["answer"]
    assert doorks_assistant.chat(stale,req)["task_version"]==c.version
    assert len(store.list_jobs())==before
    yes=c.payload("yes, confirm")
    with ThreadPoolExecutor(3) as pool:
        answers=list(pool.map(lambda _:doorks_assistant.chat(yes,req),range(3)))
    assert len({r["answer"] for r in answers})==1 and "Created" in answers[0]["answer"]
    rows=[j for j in store.list_jobs() if j["customer"]=="Acme"]
    assert len(rows)==1 and (rows[0]["contact"],rows[0]["address"],rows[0]["kind"])==("Dana Rivera","91 Pine",label)


def test_calendar_task_review_and_cancel(ctx):
    req,_=ctx
    c=Draft(req)
    r=c.turn("Create a new intake")
    assert {x["text"] for x in r["task_choices"]}=={"Dispatch","Sales lead","Task"}
    assert c.turn("Task")["field_draft"]["kind"]=="task"
    r=c.turn("Review my changes",{"title":"Pick up rail","assignee":"Drew Hill","date":"2026-12-09"})
    assert r["task_decision"] and "Drew Hill" in r["answer"],r
    assert not pds_calendar_tasks.listing(req)["items"]
    assert "Created calendar task" in c.turn("yes, confirm")["answer"]
    rows=pds_calendar_tasks.listing(req)["items"]
    assert len(rows)==1 and rows[0]["employee_id"]=="d"
    r=c.turn("Create a new task to pick up tape tomorrow")
    assert r["task_decision"]
    assert "Canceled" in c.turn("cancel")["answer"]
    assert len(pds_calendar_tasks.listing(req)["items"])==1


def test_timecard_review_cannot_select_another_employee(ctx,tmp_path):
    req,_=ctx
    req.state.auth_role="tech"
    req.state.auth_user={"id":"u-d","name":"Drew Hill"}
    req.app.state.timecards_store=TimeCardsStore(tmp_path)
    c=Draft(req)
    r=c.turn("Hey Moses, help me with completing my time card")
    assert r["field_draft"]["kind"]=="personal_timecard",r
    with pytest.raises(HTTPException):
        c.turn("Review my changes",{"employee_id":"someone else"})
    r=c.turn("Review my changes",{"date":"2026-11-30","start":"08:00","end":"16:00","lunch_taken":"no","notes":"Installed closer"})
    assert r["task_decision"] and "Installed closer" in r["answer"],r
    assert not req.app.state.timecards_store.list()
    assert "Saved" in c.turn("yes, confirm")["answer"]
    assert len(req.app.state.timecards_store.list())==1


def test_field_helper_attests_and_files_own_form(ctx,monkeypatch):
    req,job=ctx
    req.state.auth_role="tech"
    req.state.auth_user={"id":"u-other","name":"Drew Jones"}
    people=req.app.state.employees_store.list()
    people[1]["login_user_id"]="u-other"
    monkeypatch.setattr(moses_schedule_lookup,"office_today",lambda:date(2026,11,30))
    c=Draft(req)
    r=c.turn("Help me with my completion form for job #1126-77 today")
    assert "personally help" in r["answer"] and not r.get("task_decision"),r
    r=c.turn("yes, I helped")
    assert r["field_draft"]["kind"]=="form",r
    r=c.turn("Review my changes",{"door_type":"Storefront Door","door_location":"Front","time_in":"09:00",
            "time_out":"13:30","tech_notes":"Aligned the door","parts_used":"None"})
    assert r.get("task_decision") and "Aligned the door" in r["answer"],r
    assert "Filed" in c.turn("yes, confirm")["answer"]
    after=req.app.state.calendar_store.get_job(job["id"])
    form=after["completion_forms"][-1]
    assert form["assisted_on_site"] and form["technician_name"]=="Drew Jones"
    assert after["assigned_employee_ids"]==["d"] and after["status"]=="Scheduled"


@pytest.mark.parametrize("stage",["password","pin","accounting","office-report"])
def test_three_failures_and_correct_recovery(ctx,stage):
    req,_=ctx
    record={"role":"tech","id":"d","username":"drew"}
    req.app.state.users_store=SimpleNamespace(get_by_username=lambda _:record,get_by_id=lambda _:record)
    who="drew" if stage=="password" else "d"
    for _ in range(3):
        login_guard.check(req,who,stage)
        login_guard.failure(req,who,stage)
    with pytest.raises(HTTPException) as err:login_guard.check(req,who,stage)
    assert err.value.status_code==429
    auth.unlock_user("d",req)
    login_guard.check(req,who,stage)


def test_account_session_reset_and_time_limits(monkeypatch):
    now=[100000]
    monkeypatch.setattr(staff_sessions.time,"time",lambda:now[0])
    user={"id":"a","password_hash":"first","pin_hash":"first"}
    session={}
    staff_sessions.begin(session,user)
    assert staff_sessions.valid(session,user)
    assert not staff_sessions.valid(session,{**user,"password_hash":"changed"})
    assert not staff_sessions.valid(session,{**user,"pin_hash":"changed"})
    now[0]+=staff_sessions.PENDING
    assert not staff_sessions.valid(session,user,pending=True)
    now[0]+=staff_sessions.IDLE
    assert not staff_sessions.valid(session,user)
    session["staff_active_at"]=now[0]
    assert staff_sessions.valid(session,user)
    now[0]+=staff_sessions.LIFETIME
    session["staff_active_at"]=now[0]
    assert not staff_sessions.valid(session,user)


def test_call_with_spoken_labels_and_same_breath_correction(ctx):
    req,_=ctx
    req.app.state.crm_store=SimpleNamespace(list_customers=lambda:[{"id":"acct-64","company_name":"Stone Co"}])
    c=Draft(req)
    r=c.turn("Create a new job for Stone Co the address is 19 Pine actually the address is 91 Pine the contact is Alex the issue is a broken closer put it on 2026-12-10")
    assert r["task_decision"],r
    f=r["field_draft"]["values"]
    assert (f["customer"],f["address"],f["contact"],f["job_notes"],f["date"])==("Stone Co","91 Pine","Alex","a broken closer","2026-12-10")
    c.turn("yes, confirm")
    assert any(j["customer_id"]=="acct-64" for j in req.app.state.calendar_store.list_jobs())


def test_multiple_possible_dates_asks_for_one(ctx):
    req,_=ctx
    req.app.state.crm_store=SimpleNamespace(list_customers=lambda:[])
    c=Draft(req)
    r=c.turn("Create a new job for Acme. The address is 19 Pine. The issue is loose hinges. Put it on Friday or Monday.")
    assert "Which date" in r["answer"] and not r.get("task_decision")
    r=c.turn("Monday")
    assert r["task_decision"]


@pytest.mark.parametrize("stage",["password","pin"])
def test_office_admin_unlock_and_password_reset_through_http(tmp_path,monkeypatch,stage):
    from fastapi.testclient import TestClient
    import main
    from app.services.user_store import UsersStore
    monkeypatch.setenv("DOORKS_DATA_DIR",str(tmp_path))
    store=UsersStore(tmp_path)
    monkeypatch.setitem(main.app.state._state,"data_dir",tmp_path)
    monkeypatch.setitem(main.app.state._state,"users_store",store)
    for login,role in (("dispatch","office_admin"),("field","tech")):
        user=store.create_user(username=login,name=login,email="",role=role,password="fixture-old-password",pin="4567")
    def password(client,user,pw="fixture-old-password"):
        return client.post("/auth/login",json={"username":user,"password":pw})
    def pin(client,value):
        return client.post("/auth/login-pin",json={"pin":value})
    with TestClient(main.app) as admin,TestClient(main.app) as field:
        assert password(admin,"dispatch").is_success and pin(admin,"4567").is_success
        if stage=="pin": assert password(field,"field").is_success
        for _ in range(3):
            failed=password(field,"field","wrong") if stage=="password" else pin(field,"1111")
            assert failed.status_code==401
        assert (password(field,"field") if stage=="password" else pin(field,"4567")).status_code==429
        assert admin.post("/auth/users/"+user["id"]+"/unlock").is_success
        assert password(field,"field").is_success and pin(field,"4567").is_success
        assert field.get("/auth/me").json()["logged_in"]
        assert admin.put("/auth/users/"+user["id"]+"/password",json={"password":"fixture-new-password"}).is_success
        assert not field.get("/auth/me").json()["logged_in"]
