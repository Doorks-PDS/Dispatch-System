"""Multi-turn PDS office conversations through the production chat handler."""
import pytest

from app.routers import doorks_assistant as chat
from app.services import pds_desktop_references
from test_moses_schedule_lookup_620 import dispatch
from test_pds_conversation_615 import Conversation, ctx


def test_service_call_recap_correction_and_replayed_approval(ctx):
    request, _ = ctx
    store = request.app.state.calendar_store
    before = len(store.list_jobs())
    c = Conversation(request)
    assert "address" in c.send("Create a new job for Training Plaza.")
    assert "jobsite" in c.send("Why do you need that?")
    c.send("111 Training Ave")
    recap = c.send("Please recap the details.")
    assert "Training Plaza" in recap and "111 Training Ave" in recap
    c.send("The hinge is worn.")
    revised = c.send("Actually the address is 101 Training Ave and the contact is Priya.")
    assert "101 Training Ave" in revised and "Priya" in revised and "111 Training Ave" not in revised
    assert len(store.list_jobs()) == before
    approval = c.payload("yes")
    assert chat.chat(approval, request) == chat.chat(approval, request)
    jobs = [j for j in store.list_jobs() if j["customer"] == "Training Plaza"]
    assert len(jobs) == 1
    assert (jobs[0]["address"], jobs[0]["contact"], jobs[0]["job_notes"]) == ("101 Training Ave", "Priya", "The hinge is worn.")


@pytest.mark.parametrize("cancel", ["No, cancel.", "Never mind.", "No thanks.", "Please cancel that."])
def test_denial_ends_crew_review_and_later_yes_has_no_effect(dispatch, cancel):
    req, job, _ = dispatch
    c = Conversation(req)
    store = req.app.state.calendar_store
    before = store.get_job(job["id"])
    c.send("Schedule Steve and Alfredo for the Irvine Company tomorrow as their first job.")
    assert "Steven Carpenter" in c.send("Before I confirm, what are you going to change?")
    assert "cancel" in c.send(cancel).lower()
    assert "waiting for approval" in c.send("yes")
    assert store.get_job(job["id"]) == before


def test_crew_replacement_preserves_other_member_and_order(dispatch):
    req, job, _ = dispatch
    c = Conversation(req)
    store = req.app.state.calendar_store
    c.send("Schedule Steve and Alfredo for the Irvine Company tomorrow, first job.")
    preview = c.send("Actually use Drew Hill instead of Alfredo.")
    assert "Steven Carpenter and Drew Hill" in preview and "First job" in preview
    assert "Scheduled" in c.send("Yes, go ahead.")
    saved = store.get_job(job["id"])
    assert saved["assigned_employee_ids"] == ["steven", "d"]
    assert str(saved["stop_order"]) == "1"


def test_named_schedule_followup_and_missing_site(dispatch):
    req, one, two = dispatch
    for job in (one,two):
        req.app.state.calendar_store.update_job(job["id"],{"status":"Scheduled"})
    c = Conversation(req)
    c.send("What's on our schedule tomorrow?")
    specific = c.send("The Irvine Company one.")
    assert "#1126-67" in specific and "Tri-City" not in specific
    assert "1126-67 Demo St" in c.send("What's the address?")
    c.send("What's on our schedule tomorrow?")
    assert "No matching" in c.send("The Unknown Garage one.")


def test_exact_reference_and_fresh_lookup_permissions(ctx, monkeypatch):
    req, _ = ctx
    def references(_):
        return {"supplier_po:PO-00005": {"number":"017871", "confirmed":False}}
    monkeypatch.setattr(pds_desktop_references, "document_aliases", references)
    c = Conversation(req)
    lookup = "What QuickBooks number did we get for PO-00005?"
    result = c.send(lookup)
    assert "#017871" in result and "awaits confirmation" in result
    assert "no returned QuickBooks number on file for JS00029" in c.send("What about JS00029?")
    req.state.auth_role = "tech"
    denied = c.send(lookup)
    assert "Office access" in denied and "017871" not in denied


@pytest.mark.parametrize(("text", "indicator", "rate", "expected"), [
    ("What is the sales tax on $200?", "rate", "7.75 per cent", "$215.50"),
    ("Calculate sales tax on $200 at -8 percent.", "Check", "8 percent", "$216.00"),
    ("What is the sales tax on $200 at 7 percent or 8 percent?", "one tax rate", "7 percent", "$214.00"),
    ("What is the sales tax at 7 percent or 8 percent?", "subtotal", "What is the tax on $200 at 8 percent?", "$216.00"),
])
def test_tax_followup(ctx, text, indicator, rate, expected):
    c = Conversation(ctx[0])
    assert indicator in c.send(text)
    assert expected in c.send(rate)


def test_named_document_lookup_ignores_unrelated_open_ticket(dispatch):
    req, current, other = dispatch
    c = Conversation(req, current["id"])
    named = c.send("Which estimate is on the Tri-City Medical Center job?")
    assert other["job_number"] in named and current["job_number"] not in named
    ambiguous = Conversation(req, other["id"]).send("Which estimate is on the Irvine Company job?")
    assert "Which job number" in ambiguous and other["job_number"] not in ambiguous


def test_inventory_answer_uses_recorded_counts_and_office_permissions(ctx, monkeypatch):
    req, _ = ctx
    from app.routers import pds_van_stock
    monkeypatch.setattr(pds_van_stock, "overview", lambda req: {"catalog": [
        {"stock_recorded": False, "warehouse": None, "van_total": 1},
        {"stock_recorded": True, "warehouse": 4, "van_total": 2}]})
    question = Conversation(req).payload("How many parts are in inventory?")
    reply = chat.chat(question, req)["answer"]
    assert "2 catalog items" in reply and "4 warehouse units" in reply and "3 units" in reply
    req.state.auth_role = "tech"
    assert "Office access" in chat.chat(Conversation(req).payload("How many parts are in inventory?"), req)["answer"]
