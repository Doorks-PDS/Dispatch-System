from uuid import uuid4

from app.routers import doorks_assistant as chat
from test_moses_schedule_lookup_620 import dispatch
from test_pds_conversation_615 import Conversation, ctx


def test_open_ticket_uses_current_saved_visit_and_requires_a_separate_yes(dispatch):
    req, job, _ = dispatch
    c = Conversation(req, job["id"])
    message = c.payload("Hey Moses, move this job to Friday.")
    message.task_context.visit_id = "primary"
    preview = chat.chat(message, req)
    assert "The Irvine Company" in preview["answer"] and "2026-12-04" in preview["answer"]
    assert preview["task_decision"]["approve"] and not preview.get("schedule_changed")
    assert req.app.state.calendar_store.get_job(job["id"])["date"] == job["date"]
    c.version = preview["task_version"]
    confirmation = c.payload("Yes.")
    receipt = chat.chat(confirmation, req)
    assert receipt["schedule_changed"] and req.app.state.calendar_store.get_job(job["id"])["date"] == "2026-12-04"
    assert chat.chat(confirmation, req) == receipt


def test_selected_return_visit_does_not_move_the_primary(dispatch):
    req, job, _ = dispatch
    store = req.app.state.calendar_store
    ident = uuid4().hex
    store.save_visit(job["id"], ident, {"date":"2026-12-03","employee_ids":["alfredo"],"order":"1","time":""}, None, {})
    c = Conversation(req, job["id"])
    message = c.payload("Move this visit to Friday.")
    message.task_context.visit_id = ident
    review=chat.chat(message, req)
    assert "2026-12-03 → 2026-12-04" in review["answer"]
    c.version=review["task_version"]
    assert "Moved" in c.send("yes")
    fresh=store.get_job(job["id"])
    assert fresh["date"]==job["date"] and fresh["schedule_visits"][0]["date"]=="2026-12-04"


def test_overview_clarifies_this_job_and_remembers_destination(dispatch):
    req, job, _ = dispatch
    c=Conversation(req)
    assert "Which job" in c.send("Move this job to Friday.")
    assert "2026-12-04" in c.send("The Irvine Company tomorrow")
    assert req.app.state.calendar_store.get_job(job["id"])["date"]==job["date"]
