from datetime import date
import json
from uuid import uuid4

import pytest
from app.routers import doorks_assistant as chat
from app.services import moses_schedule_lookup as schedule, pds_schedule_notifications as notifications
from app.services import moses_email_transport as provider
from test_pds_conversation_615 import ctx, Conversation
from test_pds_catalog_wording_618 import parts


@pytest.fixture
def dispatch(ctx,monkeypatch):
    req,_=ctx
    monkeypatch.setattr(schedule,"office_today",lambda:date(2026,12,1))
    req.state.auth_user["email"]="jason@example.test"
    req.app.state.employees_store.list().extend([
        {"id":"steven","name":"Steven Carpenter","role":"tech"},
        {"id":"alfredo","name":"Alfredo Lemus","role":"tech"}])
    from types import SimpleNamespace
    req.app.state.users_store=SimpleNamespace(list_users=lambda:[
        dict(e,id=e.get("login_user_id") or e["id"]) for e in req.app.state.employees_store.list()])
    store=req.app.state.calendar_store
    def create(customer,num,day):
        return store.create_job({"customer":customer,"kind":"dispatch","date":day,"job_number":num,
                                 "email":"ruiz@example.test","address":num+" Demo St"})
    create("The Irvine Company","0426-36","2026-04-02")
    irvine=create("The Irvine Company","1126-67","2026-12-02")
    medical=create("Tri-City Medical Center","0826-114","2026-12-02")
    return req,irvine,medical


SCHEDULE="Schedule the technicians Steven Carpenter and Alfredus Lemus for the Irvine Company job tomorrow and make it their first job of the day."
ESTIMATE="Help create an estimate to furnish and install one by 311S overhead concealed door closer on the main entrance storefront door for the customer side of Act Design Company, or Co."
UPDATE="Prepare an email to notify the customer for the scheduled job tomorrow with Tri-City Medical."


def test_transcript_task_switch_and_calendar_write(dispatch):
    req,irvine,_=dispatch
    c=Conversation(req)
    c.send(ESTIMATE)
    preview=c.send(SCHEDULE)
    assert all(word in preview for word in ["1126-67","Alfredo Lemus","Steven Carpenter","First job","resume estimate"]),preview
    assert "0426-36" not in preview
    assert not req.app.state.calendar_store.get_job(irvine["id"]).get("assigned_employee_ids")
    assert "Scheduled" in c.send("yes")
    saved=req.app.state.calendar_store.get_job(irvine["id"])
    assert saved["assigned_employee_ids"]==["steven","alfredo"] and str(saved["stop_order"])=="1"
    c.send("resume estimate")
    assert "customer name" in c.send("I don't have a job number. This is going to be a new estimate.")
    assert "customer name" in c.send("answer the last question")
    result=chat.chat(c.payload("Act Design Co."),req)
    draft=result["standalone_estimate"]
    assert draft["customer"]=="Act Design Co." and "311S overhead concealed door closer" in draft["scope"]
    assert "Irvine" not in str(draft)


def test_same_day_email_envelope_revisions(dispatch,monkeypatch):
    req,_,job=dispatch
    sends=[]
    monkeypatch.setenv("PDS_SCHEDULE_EMAIL_SEND_ENABLED","true")
    monkeypatch.setattr(notifications,"ready",lambda _:None)
    monkeypatch.setattr(provider,"send_resend",lambda msg:sends.append(msg) or "mock-123")
    c=Conversation(req)
    c.send(ESTIMATE)
    preview=c.send(UPDATE)
    assert "ruiz@example.test" in preview and "Wednesday, December 2" in preview and "0826-114" in preview, preview
    assert "CC: jason@example.test" in c.send("yes and cc me (jason@example.test)")
    assert "CC: jason@example.test" in c.send("used the saved contact")
    revised=c.send("Tell him it's scheduled for 8:30 a.m. tomorrow.")
    assert "Your service visit is scheduled for Wednesday, December 2 at 8:30 AM." in revised and "Tell him" not in revised,revised
    assert sends==[]
    payload=c.payload("yes")
    assert chat.chat(payload,req)==chat.chat(payload,req)
    assert len(sends)==1 and set(sends[0]["cc"])=={"jason@example.test","estimates@prioritydoors.com","invoice@prioritydoors.com","reception@prioritydoors.com"} and sends[0]["to"]=="ruiz@example.test"
    assert "8:30 AM" in sends[0]["text"]
    records=notifications.history(req,job["id"])["items"]
    assert [r['status'] for r in records].count("submitted")==1 and not any(r['status']=="pending" for r in records)


def test_unknown_site_stale_visit_and_permissions(dispatch):
    req,irvine,medical=dispatch
    for job in (irvine,medical):
        req.app.state.calendar_store.update_job(job["id"],{"status":"Scheduled"})
    assert "isn’t listed" in Conversation(req).send(UPDATE.replace("Tri-City Medical","Unknown Clinic"))
    c=Conversation(req)
    assert "1126-67" in c.send("What's on our schedule tomorrow?")
    assert "Tri-City" in c.send("the second one")
    assert "Tri-City" in c.send("What's the address?")
    c=Conversation(req)
    c.send(UPDATE)
    req.app.state.calendar_store.update_job(medical["id"],{"date":"2026-12-04"})
    assert "moved" in c.send("yes")
    req.state.auth_role="tech"
    req.state.auth_user={"name":"Drew Hill","id":"u-d"}
    response=chat.chat(Conversation(req).payload("What jobs are on my schedule tomorrow?"),req)
    assert "No matching visits" in response["answer"] and "1126-67" not in response["answer"]
    assert response["schedule_title"] and response["matches"] == []


def test_multiple_dates_and_secondary_visit(dispatch):
    req,irvine,_=dispatch
    assert schedule.day_from("tomorrow, their first job tomorrow")=="2026-12-02"
    assert not schedule.day_from("today and tomorrow")
    req.app.state.calendar_store.save_visit(irvine["id"],str(uuid4()),{"date":"2026-12-03","employee_ids":["d"],"order":"2","time":""},None,{})
    req.state.auth_role="tech";req.state.auth_user={"name":"Drew Hill","id":"u-d"}
    answer=Conversation(req).send("Where am I working on Thursday?")
    assert "Second job" in answer and "1126-67" in answer,answer


def test_exact_catalog_dictation(parts):
    req,path,part=parts
    c=Conversation(req)
    answer=c.send("Can you add to the description of the part, I think it's a Securitron M32, add the word maglock to it?")
    assert 'Add “maglock” to Securitron M32' in answer,answer
    assert "maglock" not in json.loads(path.read_text())["items"][0]["description"]
    c.send("yes")
    assert json.loads(path.read_text())["items"][0]["description"]==part["description"]+" — maglock"


def test_crew_match_stays_on_date_and_uses_offered_shortlist(dispatch):
    req,_,_=dispatch
    store=req.app.state.calendar_store
    duplicate=store.create_job({"customer":"The Irvine Company","address":"Warehouse B","kind":"dispatch","date":"2026-12-02","job_number":"1226-01"})
    c=Conversation(req)
    choices=c.send(SCHEDULE)
    assert "Which visit" in choices and "1226-01" in choices and "1126-67" in choices
    assert "Tri-City" not in choices and "0426-36" not in choices
    assert "1226-01" in c.send("the second one")
    store.update_job(duplicate["id"],{"date":"2026-12-03"})
    assert "moved" in c.send("yes")
    assert not store.get_job(duplicate["id"]).get("assigned_employee_ids")


def test_specific_number_and_dates_must_agree(dispatch):
    req,_,_=dispatch
    answer=Conversation(req).send("Prepare an email to notify the customer for the scheduled job tomorrow #0426-36.")
    assert "isn’t listed" in answer and "ruiz@example.test" not in answer
    answer=Conversation(req).send(SCHEDULE.replace("Irvine Company","Unknown Customer"))
    assert "No matching visit" in answer and "Crew:" not in answer


def test_queued_email_migration_and_case_preserved(dispatch):
    import sqlite3
    req,_,job=dispatch
    root=req.app.state.data_dir/"pds_schedule_notifications"
    root.mkdir(exist_ok=True)
    with sqlite3.connect(root/"approvals.sqlite3") as db:
        db.execute("CREATE TABLE proposals (id TEXT PRIMARY KEY,job_id TEXT NOT NULL,recipient TEXT NOT NULL, category TEXT NOT NULL,subject TEXT NOT NULL,message TEXT NOT NULL,status TEXT NOT NULL,created_at TEXT NOT NULL,decided_at TEXT,provider_id TEXT,actor TEXT NOT NULL,last_error TEXT)")
        db.execute("INSERT INTO proposals (id,job_id,recipient,category,subject,message,status,created_at,actor) VALUES(?,?,?,?,?,?,?,?,?)",("legacy",job["id"],"ruiz@example.test","custom","Review","Original","pending","2026-12-01","office"))
    [row]=notifications.history(req,job["id"])["items"]
    assert (row["id"],row["status"],row["cc"])==("legacy","pending","")
    c=Conversation(req);c.send(UPDATE)
    revised=c.send("yes and cc me (JASON@example.test)")
    assert "CC: jason@example.test" in revised


def test_dictated_part_clarification_with_nearby_model(parts):
    req,path,current=parts
    c=Conversation(req)
    assert "Which part?" in c.send("Add mag lock to the description of the SecuTron M32")
    assert 'Add “mag lock” to Securitron M32 in' in c.send("Securetron M32.")
    assert 'Add “maglock” to Securitron M32 in' in c.send("I want you only to add the word maglock.")
    c.send("yes")
    catalog=json.loads(path.read_text())['items']
    assert catalog[0]['description']==current['description']+' — maglock'
    assert catalog[1]['description']=='Outdoor model'
