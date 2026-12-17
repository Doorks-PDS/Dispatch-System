"""Morning and on-demand summaries should agree and never perform office actions."""
from datetime import datetime

import pytest
from fastapi import HTTPException

from app.routers import pds_moses_center as center
from app.services.pds_morning_brief import summarize
from test_moses_daily_work_760 import say
from test_pds_conversation_615 import Conversation, ctx


def ticket(number, kind="Estimate request", **values):
    return dict(id=str(number), kind=kind, state="Review", routing_pending=True) | values


def test_actions_are_disjoint_and_skip_filed_or_superseded_work():
    rows = [
        ticket(1), ticket(2), ticket(3), ticket(4, estimate_review="site_visit"),
        ticket(5, "Service request"), ticket(6, "Service request"),
        ticket(7, "Service request", routing_pending=False, state="Approved"),
        ticket(8, routing_pending=False, my_reply={"status":"draft"}),
        ticket(9, routing_pending=False, my_reply={"status":"needs_review"}),
        ticket(10, routing_pending=False, reply_status="draft"),
        ticket(11, inbox_folder="Reviewed"), ticket(12, inbox_folder="Trash"),
        ticket(13, state="Resolved"), ticket(14, state="Denied"),
        ticket(15, "Work order correspondence", routing_pending=False, thread_key="T"),
        ticket(16, "Service request", thread_key="T"),
    ]
    brief = summarize(rows)
    assert brief["pending"] == 6
    assert brief["assignments"] == {
        "1":"Potential estimates", "2":"Potential estimates", "3":"Potential estimates",
        "4":"Potential sales leads", "5":"Potential dispatches", "6":"Potential dispatches",
        "7":"Replies to draft", "8":"Draft replies", "9":"Deliveries to verify", "15":"Job updates",
    }
    assert "6 new inquiries" in brief["spoken"]
    assert "3 potential estimates, 1 potential sales lead, 2 potential dispatches" in brief["spoken"]
    assert "1 draft reply" in brief["spoken"] and "1 delivery to verify" in brief["spoken"]
    assert sum(action["count"] for action in brief["actions"]) == len(brief["assignments"])


@pytest.mark.parametrize("kind,fields,expected", [
    ("Estimate request", {"job_id":"linked"}, "Job updates"),
    ("Estimate approval", {}, "Estimate approvals"),
    ("Estimate request", {"channel":"Phone"}, "Potential sales leads"),
    ("Service request", {"suggested_work":"Schedule"}, "Scheduling requests"),
    ("Service request", {"suggested_work":"Parts on Order"}, "Shipping updates"),
    ("Question", {"suggested_kind":"Supplier bill"}, "Supplier bills"),
    ("Schedule inquiry", {}, "Scheduling requests"),
    ("Customer purchase order", {}, "Purchase orders"),
    ("Financial statement", {}, "Accounting items"),
    ("Question", {}, "Customer questions"),
    ("Document request", {}, "Documents"),
])
def test_reminder_does_not_treat_every_message_as_a_new_job(kind, fields, expected):
    brief = summarize([ticket(1, kind, **fields)])
    assert brief["assignments"] == {"1":expected}
    assert brief["spoken"].startswith("You have 1 new inquiry.")


def test_admin_popup_and_chat_use_same_counts_without_exposing_details_in_speech(ctx,monkeypatch):
    req, _ = ctx
    class Morning(datetime):
        @classmethod
        def now(cls,tz=None):
            return datetime(2026,12,11,8,0,tzinfo=tz)
    monkeypatch.setattr(center,"datetime",Morning)
    for source, text in enumerate(("Please quote a closer.", "Please repair my storefront entry.")):
        center.store(req, center.Input(sender="Buyer <buyer@example.test>",subject="Private account "+str(source),
                                      body=text), str(source), auto_route=True)
    before = center.index(req)
    brief = before["review_brief"]
    assert brief["spoken"] == "You have 2 new inquiries. Review 1 potential estimate and 1 potential dispatch."
    c = Conversation(req)
    for phrase in ("Read my morning review", "What do I need to do in Moses Center?", "Give me a Moses Center summary"):
        response = say(c, phrase)
        assert response["read_only"] and response["review_summary"] == brief["spoken"]
        assert "Private account" in response["answer"]
    popup = center.morning_review(req)["review_brief"]
    assert popup["spoken"] == brief["spoken"] and popup["actions"] == brief["actions"]
    assert "assignments" not in popup and "Private account" not in str(popup)
    assert center.morning_review(req) == {"show":False}
    assert center.index(req)["items"] == before["items"]
    req.state.auth_role = "tech"
    with pytest.raises(HTTPException) as exc:
        say(c, "Read my morning review")
    assert exc.value.status_code == 403
