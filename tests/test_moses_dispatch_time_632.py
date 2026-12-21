from concurrent.futures import ThreadPoolExecutor
from datetime import date

import pytest
from fastapi import HTTPException

from app.routers import doorks_assistant as chat, pds_office_reports as reports
from app.services import moses_data_center as center, pds_estimate_intake as estimates
from app.services.crm_store import CRMStore
from app.services.timecards_store import TimeCardsStore
from test_moses_schedule_lookup_620 import dispatch
from test_pds_conversation_615 import Conversation, ctx
from test_pds_document_activity_609 import ctx as report_data


@pytest.fixture
def office(dispatch,tmp_path):
    req,job,other=dispatch
    crm=req.app.state.crm_store=CRMStore(tmp_path)
    owner=crm.create_customer({"company_name":job["customer"]})
    alt=crm.create_customer({"company_name":other["customer"]})
    for c,mail in [(owner,"ours@example.test"),(alt,"other@example.test")]:
        crm.create_contact(dict(customer_id=c["id"],company_name=c["company_name"],name="Jamie Kim",email=mail))
    req.app.state.timecards_store=TimeCardsStore(tmp_path)
    return req,job,other


def test_contact_change_by_date_and_unchanged_other_customer(office):
    req,job,other=office
    c=Conversation(req,other["id"])
    reply=c.send("Change the contact for the Irvine Company job tomorrow to Jamie Kim.")
    assert "ours@example.test" in reply and "1126-67" in reply and "confirm" in reply,reply
    assert req.app.state.calendar_store.get_job(job["id"])["contact"]!="Jamie Kim"
    assert "Updated" in c.send("yes")
    assert req.app.state.calendar_store.get_job(job["id"])["email"]=="ours@example.test"
    assert req.app.state.calendar_store.get_job(other["id"])["email"]!="ours@example.test"


def test_create_contact_collect_then_confirm_and_deduplicate(office):
    req,job,_=office
    c=Conversation(req,job["id"])
    assert "Create this contact" in c.send("Hey Moses, could you change this job's contact to Alex Rivera")
    assert "email or phone" in c.send("yes")
    msg=c.send("alex@example.test, 619-555-0100")
    assert "Create customer contact" in msg and "confirm" in msg,msg
    crm=req.app.state.crm_store
    assert not [p for p in crm.list_contacts() if p["name"]=="Alex Rivera"]
    turn=c.payload("yes")
    with ThreadPoolExecutor(2) as pool:
        result=list(pool.map(lambda _:chat.chat(turn,req),range(2)))
    assert result[0]==result[1] and result[0]["updated_dispatch"]["phone"]=="619-555-0100"
    assert len([p for p in crm.list_contacts() if p["name"]=="Alex Rivera"])==1


def test_ticket_po_review_cancel_and_stale(office):
    req,job,_=office
    c=Conversation(req,job["id"])
    msg=c.send("The PO for this job on tomorrow's date is 123456. Update it.")
    assert "123456" in msg and "1126-67" in msg and "confirm" in msg,msg
    assert "Canceled" in c.send("no")
    store=req.app.state.calendar_store
    assert not store.get_job(job["id"])["po_number"]
    c.send("Update the PO for this job to CW-145")
    store.update_job(job["id"],dict(po_number="OFFICE-6"))
    assert "edited" in c.send("yes")
    assert store.get_job(job["id"])["po_number"]=="OFFICE-6"


def test_ticket_po_named_no_pointer_or_wrong_site(office):
    req,job,other=office
    c=Conversation(req)
    assert "confirm" in c.send("Set the customer PO for the Irvine Company job tomorrow to PO-45001")
    assert "PO-45001" in c.send("yes")
    assert req.app.state.calendar_store.get_job(job["id"])["po_number"]=="PO-45001"
    msg=Conversation(req,other["id"]).send("Set the PO for the North Milwaukee job tomorrow to ABC-29")
    assert "confirm" not in msg and "No matching" in msg,msg
    req.state.auth_role="tech"
    assert "Office access" in Conversation(req,job["id"]).send("Set the PO to 12345")


def test_leave_is_pending_and_repeats_do_not_create(office):
    req,_,_=office
    req.state.auth_role="tech"
    c=Conversation(req)
    msg=c.send("Request time off December 7 through December 9, reason: vacation")
    assert all(s in msg for s in ("2026-12-07","2026-12-09","pending","vacation")),msg
    assert not req.app.state.timeoff_store.list_items()
    assert "Submitted" in c.send("yes")
    row,=req.app.state.timeoff_store.list_items()
    assert row["status"]=="pending" and row["employee_name"]=="Jason Office"
    c.send("Request time off 12/8/2026")
    assert "overlapping" in c.send("yes")


def test_personal_timecard_turns_and_lunch(office):
    req,_,_=office
    as_drew(req)
    c=Conversation(req)
    msg=c.send("Fill in my time card for today, 7 AM to 3:30 PM")
    assert "lunch" in msg.lower(),msg
    msg=c.send("Lunch noon to 12:30 PM")
    assert all(s in msg for s in ("2026-12-01","07:00","15:30","12:00","12:30","confirm")),msg
    assert not req.app.state.timecards_store.list()
    assert "Saved" in c.send("yes")
    row,=req.app.state.timecards_store.list()
    assert not row["supervisor_approved"] and row["lunch_taken"] and row["end_time"]=="15:30"
    c.send("Log my timecard for today, 8 AM to 5 PM, no lunch")
    assert "already has" in c.send("yes")


def test_report_pin_scopes_and_period(report_data,monkeypatch):
    req=report_data.request
    req.session["accounting_pin_user"]=req.state.auth_user["id"]
    from report_pin_fixture import sample_pin
    pin = sample_pin()
    monkeypatch.setenv("PDS_OFFICE_REPORT_PIN", pin)
    for route in (reports.sales_tax,reports.sales_tax_csv):
        with pytest.raises(HTTPException) as exc:route(req,month="2026-12")
        assert exc.value.status_code==403
    with pytest.raises(HTTPException):reports.unlock(reports.PinInput(pin=pin[:-1]),req)
    reports.unlock(reports.PinInput(pin=pin),req)
    assert reports.sales_tax(req,month="2026-12")["payments_visible"]
    req.session.pop("accounting_pin_user")
    assert not reports.sales_tax(req,month="2026-12")["payments_visible"]
    assert reports.sales_tax_csv(req,month="2026-12").status_code==200
    reports.lock(req)
    with pytest.raises(HTTPException):reports.sales_tax_csv(req,month="2026-12")
    req.session["active_platform"]="sdc"
    with pytest.raises(HTTPException):reports.unlock(reports.PinInput(pin=pin),req)


def test_employee_sent_and_approved_intersection_and_clarification(report_data,monkeypatch):
    c=report_data
    monkeypatch.setattr(center,"office_today",lambda:date(2026,12,1))
    for number,sent,approved in [("RE00601",True,True),("RE00602",False,True),("RE00603",True,False)]:
        doc,job=c.add(number=number,employee="Steven Carpenter")
        job["approved"]=approved
        if sent:c.sent(doc)
    c.save()
    question="How many estimates did Steve send last month that were approved?"
    ans=Conversation(c.request).send(question)
    assert "Steven Carpenter sent 2" in ans and "1 of those" in ans and "RE00601" in ans and "RE00602" not in ans,ans
    c.users.append(dict(name="Stephen Bell",id="bell"));c.save()
    thread=Conversation(c.request)
    assert "Which employee" in thread.send(question)
    assert "1 of those" in thread.send("Steven Carpenter.")


def test_confident_estimate_matches_require_corroboration():
    part=dict(part_number="311S",id="p",description="311S overhead concealed door closer")
    spoken="Furnish and install a new 311 overhead concealed door closer"
    assert estimates.catalog_selections(spoken,[part])[0]["auto"]
    assert not estimates.catalog_selections("Install a 311",[part])[0]["auto"]
    assert not estimates.catalog_selections(spoken,[part,dict(part,id="other",part_number="311H")])[0]["auto"]


@pytest.mark.parametrize(("message","key","value"),[
    ("Set the job description to Re-secure the closer at the west entrance.","job_notes","Re-secure the closer at the west entrance."),
    ("Change this job's office notes to Call reception before arrival.","office_notes","Call reception before arrival."),
    ("Update this ticket's estimate number to RE00101.","estimate_number","RE00101"),
    ("Set the invoice number on this job to JS00031.","invoice_number","JS00031"),
    ("Mark this job complete.","status","Complete"),
    ("Mark this job complete quote.","status","Complete/Quote"),
    ("Move the Irvine Company job tomorrow to Parts on Order","status","Parts on Order"),
    ("Set the jobsite address to 100 Sample St, Vista CA 92084","address","100 Sample St, Vista CA 92084"),
])
def test_ticket_details_change_after_confirmation(office,message,key,value):
    req,job,_=office
    c=Conversation(req,job["id"])
    msg=c.send(message)
    assert "confirm" in msg and value in msg,msg
    assert req.app.state.calendar_store.get_job(job["id"]).get(key)!=value
    assert "Updated" in c.send("yes")
    assert req.app.state.calendar_store.get_job(job["id"])[key]==value


def test_tech_files_completion_by_site_and_visit_day(office):
    req,job,other=office
    store=req.app.state.calendar_store
    req.state.auth_role="tech"
    req.state.auth_user={"id":"u-d","name":"Drew Hill"}
    store.update_job(job["id"],{"assigned_employee_ids":["d"]})
    c=Conversation(req,other["id"])
    first=c.send("Can you do a completion form for the Irvine Company job on Wednesday, December 2nd?")
    assert "type of door" in first,first
    assert "time in" in c.send("Storefront door")
    assert "do on site" in c.send("8 AM to 10:30 AM")
    assert "parts" in c.send("Re-secured the damaged closer and tested the door.").lower()
    summary=c.send("One mounting bracket")
    assert job["job_number"] in summary and "2026-12-02" in summary and "confirm" in summary,summary
    assert not store.get_job(job["id"]).get("completion_forms")
    assert "Filed" in c.send("yes")
    row,=store.get_job(job["id"])["completion_forms"]
    assert row["technician_name"]=="Drew Hill" and row["parts_used"]=="One mounting bracket" and row["date"]=="2026-12-02"
    assert not store.get_job(other["id"]).get("completion_forms")
    assert "time in" not in Conversation(req,other["id"]).send("Do my completion form for the Tri-City job tomorrow")


def as_drew(request):
    request.state.auth_role="tech"
    request.state.auth_user={"id":"u-d","name":"Drew Hill"}


def test_personal_paperwork_matches_visit_date_and_tracks_missed_visits(office,monkeypatch):
    from app.routers import pds_personal_paperwork as work
    req,one,two=office
    as_drew(req)
    today=date(2026,12,3)
    monkeypatch.setattr(work,"office_today",lambda:today)
    store=req.app.state.calendar_store
    for order,job in enumerate((one,two),1):
        store.update_job(job["id"],{"assigned_employee_ids":["d","alfredo"],"status":"Complete","stop_order":str(order)})
    form=dict(date="2026-12-02",door_type="Storefront Door",technician_name="Alfredo Lemus",
              time_in="07:00",time_out="08:15",tech_notes="Adjusted and tested.")
    store.add_completion_form(one["id"],dict(form, technician_name="Drew Hill"))
    store.add_completion_form(two["id"],dict(form,date="2026-12-01"))
    missing=[t for t in work.reminders(req)["items"] if t["date"]=="2026-12-02"]
    assert [x["kind"] for x in missing]==["form","timecard"]
    assert missing[0]["number"]==two["job_number"]
    action=work.Resolution(date=today.replace(day=2),job_id=two["id"],visit_id="primary")
    assert work.did_not_visit(action,req)==work.did_not_visit(action,req)
    assert len([t for t in work.reminders(req)["items"] if t["date"]=="2026-12-02"])==1 and store.get_job(two["id"])["status"]=="Complete"
    req.state.auth_user={"id":"alfredo","name":"Alfredo Lemus"}
    assert any(x.get("job_id")==two["id"] for x in work.reminders(req)["items"])
    store.update_job(two["id"],{"date":"2026-12-04"})
    assert any(x.get("job_id")==two["id"] and x["date"]=="2026-12-02" for x in work.reminders(req)["items"])
    today=date(2026,12,5)
    assert {x["date"] for x in work.reminders(req)["items"] if x.get("job_id")==two["id"]}=={"2026-12-02","2026-12-04"}


def test_timecard_reminders_sick_and_vacation(office,monkeypatch):
    from app.routers import pds_personal_paperwork as work
    req,_,_=office
    as_drew(req)
    today=date(2026,12,7)
    monkeypatch.setattr(work,"office_today",lambda:today)
    def due_cards():
        return [t["date"] for t in work.reminders(req)["items"] if t["kind"]=="timecard"]
    assert due_cards()==["2026-12-04"]
    action=work.Resolution(date=date(2026,12,4))
    assert work.out_sick(action,req)==work.out_sick(action,req)
    sick,=req.app.state.timeoff_store.list_items()
    assert sick["status"]=="pending" and sick["reason"]=="sick"
    sick_card, = req.app.state.timecards_store.list()
    assert sick_card["is_sick"] and sick_card["linked_timeoff_id"] == sick["id"]
    assert sick_card["pto_hours"] == 0
    assert due_cards()==[]
    req.app.state.timeoff_store.create_item(dict(employee_name="Drew Hill",start_date="2026-12-07",end_date="2026-12-07",status="approved"))
    today=date(2026,12,9)
    assert due_cards()==["2026-12-08"]
    c=Conversation(req)
    assert "confirm" in c.send("Fill out my timecard for 2026-12-08, 7 AM to 3 PM, no lunch")
    reply=chat.chat(c.payload("yes"),req)
    assert reply.get("paperwork_changed") and due_cards()==[]
    with pytest.raises(HTTPException):work.out_sick(work.Resolution(date=date(2026,12,8)),req)
    req.session["active_platform"]="sdc"
    with pytest.raises(HTTPException):work.reminders(req)


def test_open_form_date_must_be_on_the_assigned_schedule(office):
    req,job,other=office
    as_drew(req)
    req.app.state.calendar_store.update_job(job["id"],{"assigned_employee_ids":["d"]})
    req.app.state.calendar_store.update_job(other["id"],{"assigned_employee_ids":["d"],"date":"2026-12-01"})
    message=Conversation(req,job["id"]).send("Do my completion form for this job today")
    assert "type of door" not in message and "confirm" not in message,message


def test_timecard_notice_waits_for_next_business_day_and_survives_weekend(office):
    from app.routers import pds_personal_paperwork as work
    req,_,_ = office
    as_drew(req)
    user,person = work.employee(req)
    ledger = {"start":"2026-12-31","skipped":[]}
    cards = [dict(employee_id="different-worker", technician_name=person["name"], date="2026-12-31")]
    def dates(on):
        items = work.pending(req,user,person,ledger,date.fromisoformat(on),{"jobs":[],"cards":cards,"leave":[]})
        return [item["date"] for item in items if item["kind"]=="timecard"]
    assert dates("2026-12-31")==[]
    assert dates("2027-01-01")==["2026-12-31"]
    assert dates("2027-01-02")==dates("2027-01-03")==["2026-12-31"]
    assert dates("2027-01-04")==["2026-12-31","2027-01-01"]
    cards.extend([dict(employee_id=user["id"],date="2026-12-31"),dict(employee_id=person["id"],date="2027-01-01")])
    assert dates("2027-01-04")==[]
    assert dates("2027-01-05")==["2027-01-04"]
