"""Customer followups create only private drafts from the newest substantive text."""
import pytest

from app.routers import pds_moses_center as center
from app.services import pds_business_mail, pds_reply_drafts as drafts
from test_moses_center_741 import decide
from test_pds_conversation_615 import ctx


def receive(req, subject, body):
    message = center.Input(sender="Example <sender@example.test>", subject=subject, body=body)
    center.store(req, message, "fixture", auto_route=True)
    row, = center.index(req)["items"]
    return row


def save(req, row, expected_topic=None, **params):
    calendar = req.app.state.calendar_store.path
    before = calendar.read_bytes()
    result = decide(req, row, "Draft reply", **params)
    saved = pds_business_mail.load(req, result["reply_id"])
    assert saved["status"] == "draft" and not saved.get("provider_id")
    assert result["state"] == "Review"
    assert before == calendar.read_bytes()
    info = center.original_recipients(req, row["id"])
    assert info["contextual_reply"]["topic"] == (expected_topic or row["contextual_reply"]["topic"])
    assert not info.get("approval_reply")
    return saved


def test_parts_dependent_visit_and_closure_without_approval(ctx):
    req, _ = ctx
    row = receive(req, "Re: Estimate #RE00830 - Example",
        "Friday morning early would be ideal if the parts arrive on time. "
        "We will be closed for the holiday from noon on 19Feb2027 and reopen on 27Feb2027. "
        "Please keep us updated on scheduling for Friday.\nOn Tuesday the office wrote:\n"
        "Approved RE00830. Our appointment is Monday.")
    assert row["contextual_reply"]["topic"] == "schedule"
    assert center.morning_update(req)["review_brief"]["actions"][0]["name"] == "Scheduling requests"
    body = save(req,row)["body"]
    assert all(value in body for value in ("early Friday morning", "parts", "at noon on February 19", "reopen February 27"))
    assert all(value not in body.lower() for value in ("approved", "scheduled for", "confirmed", "monday", "new system"))


def test_forwarded_key_request_draft_goes_only_to_customer(ctx):
    req, _ = ctx
    row = receive(req, "Fwd: Keys for two entries",
        "Could you look at this?\nFrom: Customer <person@example.test>\nSent: Last night\nTo: Office\n"
        "Subject: Duplicate key\nFollowing our call, could you arrange to have a duplicate key made "
        "for the side entry and the other door? We would appreciate having one key made.\n"
        "From: Prior sender <prior@example.test>\nThe key code is 12345.")
    assert row["contextual_reply"]["topic"] == "keys"
    saved = save(req, row)
    assert saved["to"] == ["person@example.test"]
    assert "one duplicate key open both doors?" in saved["body"] and "authorize" in saved["body"]
    assert not any(v in saved["body"] for v in ("12345", "we can make", "new system"))


@pytest.mark.parametrize("body,topic,phrase", [
    ("Could we schedule the installation on Tuesday if the parts are here?", "schedule", "Tuesday"),
    ("Could you check if you have an ETA for the parts?", "parts", "expected delivery"),
    ("Do you have tracking for this shipment?", "parts", "tracking information"),
    ("Could you give me a status update on the repair?", "status", "what’s been completed"),
    ("Do you work on automatic doors?", "question", "photo of the automatic door"),
])
def test_context_selects_reviewable_wording(body, topic, phrase):
    row = dict(subject="Follow-up", sender="buyer@example.test", kind="Question", body=body)
    meta, message = drafts.contextual(row)
    assert meta["topic"] == topic and phrase in message
    assert "new system" not in message


@pytest.mark.parametrize("body", [
    "Please disregard the key request.\nOn Tuesday the office wrote:\nCan you duplicate keys?",
    "Thanks!\n> We would like a duplicate key for the office.",
    "No need to schedule the visit. Can you cancel Wednesday?",
    "Thanks.\n-----Original Message-----\nFrom: Buyer <b@example.test>\nCan we schedule a visit for Friday?",
    "Thanks.\nFrom: Buyer <b@example.test>\nPlease schedule a visit Tuesday.",
    "Approved RE00015. Please schedule this for Thursday.",
])
def test_context_does_not_invent_a_new_request(body):
    assert drafts.contextual(dict(kind="Estimate correspondence",subject="Re: Estimate #RE00015",
                                  sender="buyer@example.test",body=body)) == (None, "")


@pytest.mark.parametrize("request_text,details",[
    ("Please send our future invoices to billing@example.test.", "where to send your invoices"),
    ("Our payment terms should be Net 45.", "payment terms"),
    ("Please correct the Bill To.\nBill To: Sample Firm\n42 Example St\nExample City, CA 90000", "billing address"),
    ("Please send invoices to billing@example.test. Our terms are Net 30.", "invoices and the payment terms"),
])
def test_billing_corrections_acknowledge_without_switching_recipients(ctx, request_text, details):
    req, _ = ctx
    row = receive(req, "Re: Invoice #JS00800", request_text)
    assert row["contextual_reply"]["topic"] == "billing"
    saved = save(req, row)
    assert saved["to"] == ["sender@example.test"]
    assert all(v in saved["body"] for v in ("switched to a new system", "Sorry for the mix-up", details))
    assert all(v not in str(saved["body"]) for v in ("billing@example.test", "Net 45", "90000", "already changed"))
    assert "billing@example.test" not in saved["cc"]


def test_ordinary_terms_question_has_no_apology(ctx):
    req, _ = ctx
    row = receive(req,"Payment terms", "Can you confirm our payment terms?")
    saved = save(req,row)
    assert "payment terms" in saved["body"] and "new system" not in saved["body"]


def test_selected_ticket_only_changes_reply_topic(ctx):
    req, job = ctx
    req.app.state.calendar_store.update_job(job["id"], dict(status="Parts on Order", office_notes="Internal note"))
    row = receive(req,"Re: Job 1126-77", "Do you have an update on our repair?")
    saved = save(req,row,expected_topic="parts", reply_job_id=job["id"])
    assert "expected delivery date" in saved["body"]
    assert "Internal note" not in saved["body"] and "Parts on Order" not in saved["body"]
