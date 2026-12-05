"""Multi-turn field language through the office chat, using isolated calendar records."""
import pytest

from test_moses_office_662 import Dialog, ctx, desk


@pytest.mark.parametrize("turns", [
    ["Shift the North Harbor job from Mon, 12/7 to Wed, 12/9."],
    ["Move North Harbor from December 7 to six days from now."],
    ["Can you move North Harbor from 12/7 to 12/9?"],
    ["Move the North Harbor job to Wednesday, December 9 from Monday, December 7."],
    ["Move the North Harbor visit from Monday December 7 to Wednesday December 9 please."],
    ["Move North Harbor to December 9."],
    ["Move the job to December 9.", "North Harbor on 12/7."],
    ["Move the North Harbor visit from December 7.", "Move it to December 9."],
    ["Move the job from December 7 to December 9.", "North Harbor."],
])
def test_chat_moves(desk, turns):
    req,_=desk
    store=req.app.state.calendar_store
    job=store.create_job(dict(customer="North Harbor",date="2026-12-07"))
    other=store.create_job(dict(customer="South Harbor",date="2026-12-07"))
    thread=Dialog(req)
    for text in turns:
        result=thread.turn(text)
    assert result.get("task_decision") and "2026-12-07 → 2026-12-09" in result["answer"]
    assert store.get_job(job["id"])["date"]=="2026-12-07"
    thread.turn("yes confirm")
    assert store.get_job(job["id"])["date"]=="2026-12-09"
    assert store.get_job(other["id"])["date"]=="2026-12-07"


@pytest.mark.parametrize("prompt",["Create an estimate for Alexandria Properties","Draft a proposal for Alexandria Properties"])
def test_estimate_without_ticket(desk,prompt):
    req,_=desk
    thread=Dialog(req)
    ask=thread.turn(prompt)
    assert "work" in ask["answer"].lower() and "ticket" not in ask["answer"].lower()
    draft=thread.turn("Replace the main entrance closer.")
    assert draft["standalone_estimate"]["customer"]=="Alexandria Properties"
    assert "closer" in draft["standalone_estimate"]["scope"]

def test_distinguishes_two_dates_and_accepts_correction(desk):
    req,_=desk
    store=req.app.state.calendar_store
    first=store.create_job(dict(customer="North Harbor",date="2026-12-07"))
    other=store.create_job(dict(customer="North Harbor",date="2026-12-08"))
    chat=Dialog(req)
    answer=chat.turn("Move North Harbor to December 9.")["answer"]
    assert "2026-12-07" in answer and "2026-12-08" in answer
    assert chat.turn("It's on 12/7.")["task_decision"]
    corrected=chat.turn("Actually, make it December 10.")
    assert "2026-12-07 → 2026-12-10" in corrected["answer"]
    chat.turn("Cancel this task")
    assert store.get_job(first["id"])["date"]=="2026-12-07"
    assert store.get_job(other["id"])["date"]=="2026-12-08"

def test_point_back_to_unresolved_visit(desk):
    req,_=desk
    store=req.app.state.calendar_store
    first=store.create_job(dict(customer="Harbor Center",date="2026-12-07"))
    second=store.create_job(dict(customer="Harbor Center",date="2026-12-08"))
    chat=Dialog(req)
    assert "current date" in chat.turn("Move Harbor Center to 12/10.")["answer"]
    review=chat.turn("Move that one from December 8.")
    assert "2026-12-08 → 2026-12-10" in review["answer"] and second["job_number"] in review["answer"]
    corrected=chat.turn("Move the same visit to 12/11.")
    assert "2026-12-08 → 2026-12-11" in corrected["answer"]
    chat.turn("Yes confirm")
    assert store.get_job(first["id"])["date"]=="2026-12-07"
    assert store.get_job(second["id"])["date"]=="2026-12-11"
