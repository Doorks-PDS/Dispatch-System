from datetime import date
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from app.routers import pds_calendar_tasks as tasks
from app.services import moses_schedule_lookup as dates
from app.services import moses_ticket_fields as tickets, moses_work_list as work
from app.services import pds_conversation_tasks as chat
from test_moses_dispatch_time_632 import office
from test_pds_conversation_615 import Conversation, ctx
# office depends on the shared schedule fixture by its registered name.
from test_moses_schedule_lookup_620 import dispatch


def test_dictated_office_requests_and_dates(monkeypatch):
    from app.services import moses_dispatch_request as parse
    monkeypatch.setattr(dates,"office_today",lambda:date(2026,12,2))
    first="Schedule Steve and Caleb's first job for tomorrow, the Irvine company. That's on tomorrow date."
    assert parse.split_fields(first)==("Irvine company","Steve and Caleb")
    assert parse.split_fields("Schedule Jason for job number one this upcoming Saturday for the Saddleback Design job here.")==("Saddleback Design","Jason")
    msg="Create an invoice for the recent job at Fairmont Grand Del Mar this past Monday, November 30th."
    assert chat.intent(msg)=="invoice" and dates.day_from(msg)=="2026-11-30"
    assert dates.day_from("This past Monday")=="2026-11-30"
    assert chat.intent("Create an estimate from the completion form for job 000001 on December 6th.")=="estimate"
    assert chat.intent("I need to upload a packing slip.")=="delivery"
    assert chat.intent("I need to upload a receipt.")=="receipt_intake"
    assert chat.intent("Create a new part for the supplier Door Controls USA.")=="new_part"
    assert dates.mentions_customer("the Saddleback Design Company job",{"customer":"Saddleback Design Co."})
    change="From Dispatch to Parts on Order status"
    key,match=tickets.detail_field(change)
    assert tickets.detail_input(change,key,match)[0]=="Parts on Order"
    text="Add in the job description that the automatic door is having issues after the rainstorm."
    key,match=tickets.detail_field(text)
    assert tickets.detail_input(text,key,match)[0]=="the automatic door is having issues after the rainstorm."
    sequence="Help me set some schedules for tomorrow. The Branded Group job on tomorrow's date, set up Aurelio and Alfredo for their first job, and then for the Irvine company job on tomorrow's date, set up Steve and Caleb for the first job, and then move the Remedy Medical Properties job from tomorrow to today."
    assert [kind for kind,_ in work.split(sequence,chat.intent)]==["schedule","schedule","move"]


def test_monthly_numbers_include_existing_and_legacy(ctx):
    request,job=ctx
    store=request.app.state.calendar_store
    store.legacy_store=SimpleNamespace(records=[{"job_number":"1226-099"}])
    data={"date":"2026-12-05","customer":"Test site"}
    assert store.preview_next_job_number("dispatch",data["date"])=="1226-100"
    with pytest.raises(ValueError,match="already exists"):store.create_job(dict(data,job_number="1226-99"))
    first=store.create_job(data)
    assert first["job_number"]=="1226-100"
    assert store.create_job(data)["job_number"]=="1226-101"
    assert store.update_job(first["id"],{"invoice_assigned_to":"JB"})["invoice_assigned_to"]=="JB"


def test_personal_calendar_task_access_completion_and_retries(office):
    req,_,_=office
    info=tasks.TaskEdit(id=uuid4(),title="Pick up closer",date=date(2026,12,3),employee_id="steven")
    row=tasks.save(info,req)
    assert tasks.save(info,req)==row
    assert row in tasks.listing(req)["items"]
    req.state.auth_role="tech"
    req.state.auth_user={"id":"steven","name":"Steven Carpenter"}
    assert tasks.listing(req,mine=True)["items"]==[row]
    with pytest.raises(HTTPException):tasks.save(info,req)
    with pytest.raises(HTTPException):tasks.complete(info.id,0,req)
    req.state.auth_user={"id":"alfredo","name":"Alfredo Lemus"}
    assert not tasks.listing(req)["items"]
    with pytest.raises(HTTPException):tasks.complete(info.id,1,req)
    req.state.auth_user={"id":"steven","name":"Steven Carpenter"}
    assert tasks.complete(info.id,1,req)["done"] and tasks.complete(info.id,1,req)["done"]
    assert tasks.listing(req)["items"]==[]


def test_create_spoken_service_job_keeps_explicit_fields(office,monkeypatch):
    monkeypatch.setattr(dates,"office_today",lambda:date(2026,12,2))
    req,_,_=office
    c=Conversation(req)
    msg="Create a new job for tomorrow, Remedy Medical Properties. Job number 1226-95. The address is 225 East Second Avenue, Escondido, California 92025. The contact is Veronica. The job description is Building two urgent care doors. The exit device sticks."
    answer=c.send(msg)
    assert all(v in answer for v in ["Remedy Medical Properties","Veronica","The exit device sticks","confirm"]),answer
    c.send("yes")
    row=next(job for job in req.app.state.calendar_store.list_jobs() if job.get("customer")=="Remedy Medical Properties")
    assert row["job_number"] and row["job_number"]!="1226-95"
    assert row["job_notes"]=="Building two urgent care doors. The exit device sticks"
    assert row["date"]=="2026-12-03" and row["contact"]=="Veronica"


def test_reviewed_customer_link_inherits_saved_address(office):
    req,job,_=office
    crm=req.app.state.crm_store
    account=crm.create_customer(dict(company_name="Saddleback Design Co.",address="41080 Saddleback Dr"))
    c=Conversation(req,job["id"])
    response=c.send(f"Edit the address in job #{job['job_number']} and connect it to the contact Saddleback Design Co.")
    assert "41080 Saddleback Dr" in response and "confirm" in response,response
    store=req.app.state.calendar_store
    assert store.get_job(job["id"]).get("customer_id")!=account["id"]
    assert "Linked" in c.send("yes")
    saved=store.get_job(job["id"])
    assert (saved["customer_id"],saved["customer"],saved["address"])==(account["id"],account["company_name"],account["address"])


def test_intake_same_location_spoken_in_several_clauses(office,monkeypatch):
    from app.services import moses_reception_intake as intake
    req,_,_=office
    monkeypatch.setattr(dates,"office_today",lambda:date(2026,12,2))
    monkeypatch.setattr(intake,"extract",lambda message:{})
    task={"fields":{}}
    msg=("Create a new job. It's going to be at that same location, but it's going to be Remedy Medical Properties. "
         "The contact is going to be Veronica, and it's going to be the address that exists on the previous job, "
         "but it's 225 East Second Avenue, Escondido, California 92025. And then for them, they're building two urgent care doors. "
         "The exit device is having intermittent issues, and we'll schedule that job for tomorrow as well.")
    result=intake.advance(req,task,msg,False)
    fields=task["fields"]
    assert "confirm" in result
    assert (fields["customer"],fields["contact"],fields["date"])==("Remedy Medical Properties","Veronica","2026-12-03")
    assert fields["address"]=="225 East Second Avenue, Escondido, California 92025"
    assert fields["job_notes"]=="building two urgent care doors. The exit device is having intermittent issues"



def test_moses_dispatch_ignores_incidental_and_quoted_dates(office, monkeypatch):
    from app.services import moses_reception_intake as intake
    from app.services.pds_intake_date import explicit_visit_date
    req, _, _ = office
    monkeypatch.setattr(intake, "extract", lambda _: {})
    for message in ("The customer called December 4.", "Don't schedule it for December 4.",
                    "Schedule this job for December 4 or December 5.",
                    "From: Customer\nSent: December 4\nSchedule this job for December 4."):
        assert explicit_visit_date(message) == ""
    assert explicit_visit_date("Schedule this job for 12/10/2026.\nFrom: Vendor\nSent: 12/04/2026") == "2026-12-10"
    task = {"id": str(uuid4()), "fields": {"customer":"West","address":"14 Main","job_notes":"Door stuck"}}
    assert "Open Work" in intake.advance(req, task, "The door stopped working December 4.", False)
    assert task["fields"]["date"] == ""
    intake.advance(req, task, "yes", True)
    assert req.app.state.calendar_store.get_job(task["job"])["date"] == ""
