from datetime import datetime
import pytest
from app.services import pds_invoice_tracker as tracker
from test_moses_office_662 import Dialog, ctx, desk


@pytest.mark.parametrize("question,expected", [
    ("When do automatic invoice reminders go out?", "7:00 AM Pacific"),
    ("Hey Moses, quick question, who gets copied on overdue invoice reminders?", "office@prioritydoors.com"),
    ("How often are payment reminders sent?", "opted in"),
    ("How do I split one receipt between fuel and tools?", "each charge"),
    ("Where can I change a category on a receipt?", "Receipt Upload"),
    ("How do I move a job from Monday to Tuesday?", "proposed move"),
    ("Where can I see unpaid invoices?", "Accounts Receivable"),
    ("Can you tell me how to turn off payment reminders?", "pause that invoice"),
    ("What does Moses do on my time card?", "start, finish and lunch"),
    ("Can I create an invoice without a job ticket?", "job ticket is optional"),
    ("Do we need a job number to start a purchase order?", "supplier and items"),
    ("How can I fill out a recommendation form?", "To-Do List"),
    ("How can Moses help with takeoffs?", "measurements"),
])
def test_general_questions_do_not_start_a_task(desk,question,expected):
    response=Dialog(desk[0]).turn(question)
    assert expected.casefold() in response["answer"].casefold()
    assert response.get("read_only") and not response.get("task_decision")


def test_side_question_preserves_pending_draft(desk):
    thread=Dialog(desk[0])
    thread.turn("Start an estimate")
    side=thread.turn("Can I make an estimate without a job ticket?")
    assert side["read_only"]
    resume=next(c["text"] for c in side["task_choices"] if c["text"].startswith("resume"))
    thread.turn(resume)
    thread.turn("Alexandria Properties")
    result=thread.turn("Replace the front door closer.")
    assert result["standalone_estimate"]["customer"]=="Alexandria Properties"


@pytest.mark.parametrize("stamp,hours",[
    ("2026-03-07T15:00:00+00:00",23), ("2026-10-31T14:00:00+00:00",25),
    ("2026-12-04T14:00:00+00:00",1), ("2026-07-04T13:00:00+00:00",1),
])
def test_morning_clock(stamp,hours):
    assert tracker.seconds_until_morning(datetime.fromisoformat(stamp))==hours*3600


def test_office_recipients_are_case_insensitively_unique():
    from app.services.moses_email_transport import merged_cc
    assert merged_cc(["Invoice@prioritydoors.com"],["a@example.test","Office@PriorityDoors.com","A@example.test"],tracker.OFFICE_COPIES)==["a@example.test","Office@PriorityDoors.com"]


def test_app_lifecycle_starts_and_stops_the_morning_clock(monkeypatch):
    from threading import Event
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from datetime import timezone
    started = Event()
    class Seven(datetime):
        @classmethod
        def now(cls,tz=None):
            return cls(2026,12,4,15,0,tzinfo=timezone.utc).astimezone(tz)
    app=FastAPI()
    monkeypatch.setattr(tracker,'datetime',Seven)
    monkeypatch.setattr(tracker,'morning_batch',lambda req: started.set() if req.app is app else None)
    tracker.install_reminder_clock(app)
    with TestClient(app):
        assert started.wait(timeout=5)
    assert app.state.invoice_reminder_clock.done()
