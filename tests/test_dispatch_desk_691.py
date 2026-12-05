"""Exercise office dictation through the normal chat endpoint with an isolated roster."""
import pytest
from app.services import pds_desktop_items as items
from app.services.pds_visit_slot import primary_visit
from test_moses_dispatch_board_637 import setup_day
from test_moses_dispatch_time_632 import office
from test_moses_schedule_lookup_620 import dispatch
from test_pds_conversation_615 import Conversation, ctx


@pytest.mark.parametrize("crew_turn", [
    "Okay, so Richard and Alfredo are working together",
    "Pair Richard and Alfredo together",
    "Richard and Alfredo will be riding together",
])
def test_walk_the_board(office,monkeypatch,crew_turn):
    c,store,one,two,sent=setup_day(office,monkeypatch)
    assert "Which day" in c.send("Hey Moses, you know, I'm gonna set the schedule")
    day=c.send("Tomorrow")
    assert "Needs scheduling" in day and "Field staff without" in day and "Caleb" in day
    assert "Which job" in c.send(crew_turn)
    assert "Which job" in c.send("Their note to send them is use the east entrance")
    preview=c.send("Their first stop is #1126-67")
    assert all(x in preview for x in ("Richard Ebert","Alfredo Lemus","east entrance","First job")),preview
    assert "Which crew or stop" in c.send("Okay, that's ready, move on down the line")
    assert "without a stop" in c.send("Who else is open?")
    preview=c.send("Their second stop is Tri-City")
    assert "Second job" in preview and "First job" in preview and not sent
    assert not primary_visit(store.get_job(one["id"]))["employee_ids"]
    assert "Saved 2" in c.send("yes")
    assert primary_visit(store.get_job(one["id"]))["crew_note"]=="use the east entrance"
    assert not primary_visit(store.get_job(two["id"])).get("crew_note")
    assert not sent


def test_unstructured_caller_and_correction(office):
    req,job,_=office
    crm=req.app.state.crm_store
    company=next(c for c in crm.list_customers() if c["company_name"]==job["customer"])
    crm.create_contact(dict(customer_id=company["id"],company_name=company["company_name"],name="Dana Rivera",email="dana@example.test"))
    c=Conversation(req)
    before=len(req.app.state.calendar_store.list_jobs())
    answer=c.send("Hey Moses, I just got off the phone with Dana Rivera. She said the rear door sticks.")
    assert "jobsite" in answer,answer
    preview=c.send("700 Main Street, Vista, CA")
    assert all(value in preview for value in ("Dana Rivera",company["company_name"],"rear door sticks","700 Main Street")),preview
    corrected=c.send("Actually, the address is 702 Main Street, Vista, CA")
    assert "702 Main" in corrected and "700 Main" not in corrected
    assert len(req.app.state.calendar_store.list_jobs())==before
    c.send("yes")
    new=next(j for j in req.app.state.calendar_store.list_jobs() if j.get("contact")=="Dana Rivera")
    assert new["customer"]==company["company_name"] and new["email"]=="dana@example.test"
    assert new["caller_name"]=="Dana Rivera" and new["caller_contact_id"]==new["contact_id"]


def test_shared_caller_needs_only_company(office):
    req,job,other=office
    c=Conversation(req)
    msg=c.send("I just got a call from Jamie Kim, she says the lobby closer is leaking.")
    assert "Which company called?" in msg and job["customer"] in msg and other["customer"] in msg,msg
    assert "jobsite" in c.send(other["customer"])
    preview=c.send("800 Oak Ave, Vista")
    assert "leaking" in preview and "other@example.test" in preview and "ours@example" not in preview


def test_recurring_charge_keys_distinguish_single_and_crew():
    assert items.reusable_key(dict(code="TRIP"))==items.reusable_key(dict(code="Trip Charge"))
    assert items.reusable_key(dict(code="LABOR",description="Single Tech Labor")) != items.reusable_key(dict(code="CREW",description="Crew Tech Labor"))
    assert not items.reusable_key(dict(code="Misc",description="Custom service"))

def test_same_turn_date_crew_and_recorded_absences(office,monkeypatch):
    c,store,one,two,sent=setup_day(office,monkeypatch)
    records=[dict(employee_id="caleb",employee_name="Caleb Lopez",reason="sick",status="approved"),
             dict(employee_id="erick",employee_name="Erick Garcia",reason="holiday",status="approved")]
    for record in records:
        record.update(start_date="2026-12-02",end_date="2026-12-02")
    monkeypatch.setattr(c.r.app.state.timeoff_store,"list_items",lambda **kwargs:records)
    assert "Which day" in c.send("Let's work through the dispatch board")
    answer=c.send("Tomorrow, pair Richard and Alfredo together")
    assert "first for Richard, Alfredo?" in answer
    assert "Caleb Lopez (sick)" in answer and "Erick Garcia (holiday)" in answer
    free=answer.split("Field staff without a stop or recorded leave: ")[1].splitlines()[0]
    assert "Caleb" not in free and "Erick" not in free
    assert "Which stop" in c.send("Send them to Tri-City")
    assert "First job" in c.send("first")
    assert not primary_visit(store.get_job(two["id"]))["employee_ids"] and not sent
