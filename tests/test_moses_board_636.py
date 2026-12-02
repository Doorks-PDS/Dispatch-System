from app.routers import doorks_assistant as chat
from app.services import moses_reminder_notes as notes, moses_work_list, pds_conversation_tasks as tasks
from test_pds_office_634 import make_schedule, message
from test_moses_dispatch_time_632 import office
from test_moses_schedule_lookup_620 import dispatch
from test_pds_conversation_615 import Conversation, ctx

BRIEFING = ("All right, let's put together the scheduling for tomorrow. Tech 1 and 2, get their email ready together. "
    "Tech 1 is going to meet at the job site. Tech 2 is going to come to the shop and, you know, get parts and then go. "
    "And then for Tech 3 and 4, their first job, make sure they know that they got to be there at 7 a.m. "
    "And then Tech 6, make sure he heads to the supplier in San Diego and gets the part and then heads to his first job.")


def test_full_board_briefing_preserves_each_instruction(office,monkeypatch):
    req,job,_,_,sent=make_schedule(office,monkeypatch)
    # Four first-stop employees plus another assigned to the second job in the existing fixture.
    roster=req.app.state.calendar_store
    roster.update_job(job["id"],{"assigned_employee_ids":["steven","alfredo","rich","caleb","erick"]})
    c=Conversation(req)
    r,_=message(c,BRIEFING)
    assert "Tech 1, Tech 2, Tech 3, Tech 4, Tech 6" in r["answer"],r
    assert not r.get("task_decision") and not sent
    r,_=message(c,"Tech one is Steven, Tech 2 is Alfredo, and tech 3 is Richard.")
    assert "Who is assigned to Tech 4, Tech 6?" in r["answer"],r
    r,_=message(c,"Tech four is Caleb and Tech six is Erick")
    assert r.get("task_decision",{}).get("approve")=="Yes, save notes",r
    assert all(s in r["answer"] for s in ("Steven Carpenter","Alfredo Lemus","Richard Ebert","Caleb Lopez","Erick Garcia"))
    assert not roster.get_job(job["id"]).get("technician_notes") and not sent
    after,_=message(c,"yes")
    assert after["task_decision"]["approve"]=="Yes, send schedules" and not sent
    texts={p["employee"]:p["text"] for p in after["crew_previews"]}
    assert "meet at the job site" in texts["Steven Carpenter"]
    assert "shop and get parts" in texts["Alfredo Lemus"]
    assert {n for n,t in texts.items() if "7 am" in t}=={"Richard Ebert","Caleb Lopez"}
    assert {n for n,t in texts.items() if "supplier in San Diego" in t}=={"Erick Garcia"}
    done,turn=message(c,"yes")
    assert len(sent)==len(texts) and chat.chat(turn,req)==done and len(sent)==len(texts)


def test_actions_keep_job_and_do_not_share_approval(office):
    req,job,other=office
    c=Conversation(req,job["id"])
    first="Change this job description to Repair east pivot"
    second="update the PO for this job to TEST-808"
    asks=moses_work_list.split(first+" and separately "+second,tasks.intent)
    assert len(asks)==2,asks
    r,_=message(c,first+" and separately "+second)
    assert r.get("task_decision") and "Still queued" in r["answer"],r
    r,_=message(c,"next task")
    assert r.get("task_decision") and not req.app.state.calendar_store.get_job(job["id"]).get("po_number")
    r,_=message(c,"yes")
    assert any(ch["text"]=="next task" for ch in r["task_choices"])
    assert not req.app.state.calendar_store.get_job(job["id"]).get("po_number")
    c.job=other["id"]
    r,_=message(c,"next task")
    assert r.get("task_decision") and "TEST-808" in r["answer"] and job["job_number"] in r["answer"],r
    r,turn=message(c,"yes")
    assert chat.chat(turn,req)==r and req.app.state.calendar_store.get_job(job["id"])["po_number"]=="TEST-808"
    assert not req.app.state.calendar_store.get_job(other["id"]).get("po_number")
    assert "no queued requests" in c.send("next task")


def test_clear_queue_keeps_current_review_and_cannot_send(office,monkeypatch):
    req,job,_,_,sent=make_schedule(office,monkeypatch)
    c=Conversation(req,job["id"])
    a,_=message(c,"Prepare tomorrow's reminder emails. Alfredo meet at the shop. Separately, update the PO for this job to TEST-99")
    assert a.get("task_decision") and "Still queued" in a["answer"]
    r,_=message(c,"clear queued tasks")
    assert "Cleared 1" in r["answer"] and r.get("task_decision")
    c.send("cancel")
    assert not sent and not req.app.state.calendar_store.get_job(job["id"]).get("technician_notes")
    assert "no queued requests" in c.send("next task")


def test_compound_phrasing_and_message_length():
    assert not moses_work_list.split("Draft a supplier email: if approved, also create a new PO",tasks.intent)
    assert not moses_work_list.split("Attach a photo to this job and separately update this job description to Inspect closer",tasks.intent)
    assert not moses_work_list.split(BRIEFING,tasks.intent)
    assert chat.Message(message=BRIEFING*4).message.endswith(BRIEFING)
    assert not notes.matches("Move tomorrow’s appointment and update the customer contact")


def test_clarify_one_sentence_without_repeating_rest(office,monkeypatch):
    req,_,_,_,sent=make_schedule(office,monkeypatch)
    c=Conversation(req)
    r,_=message(c,"Prepare tomorrow's reminder emails. Richard meet at the shop. Alfredo, his route starts at the west entrance.")
    assert "I kept 1" in r["answer"] and not r.get("task_decision"),r
    r,_=message(c,"Alfredo go to the west entrance")
    assert "Richard Ebert" in r["answer"] and "west entrance" in r["answer"] and r.get("task_decision") and not sent
