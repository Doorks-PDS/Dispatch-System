"""Account-scoped chat on disposable invoices, receipts and supplier bills."""

import json
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.routers import doorks_assistant as chat
from app.services import assistant_filing_chat as filing, jesus_vision, sdc_mail_intake as inbox, sdc_spending
from test_meta_ad_receipts_813 import BODY, store, records
from test_office_followups_813 import turn
from test_pds_conversation_615 import ctx as ctx
from test_sdc_atlas_inbox_772 import req as req, make


@pytest.fixture
def queue(monkeypatch):
    from app.services import pds_po_review_queue

    rows = [
        dict(
            status="review",
            id="one",
            job_id="A",
            job_number="1226-3",
            customer="Alpha",
            number="JS00822",
            po_number="X-100",
        ),
        dict(
            status="reupload",
            id="two",
            job_id="B",
            job_number="1226-4",
            customer="Beta",
            number="JS00823",
            po_number="Y-200",
        ),
        dict(status="unmatched", id="three", warning="Two invoices match the sender.", number="", job_id=""),
    ]
    monkeypatch.setattr(pds_po_review_queue, "reviews", lambda req: rows)
    return rows


@pytest.mark.parametrize(
    "text",
    [
        "Hey Moses, did the customer email back the revised PO?",
        "Who has sent back an updated purchase order?",
        "Show customer PO replies on the draft board",
        "Any PO updates?",
    ],
)
def test_moses_links_current_review_and_uses_only_verified_job_ids(ctx, queue, text):
    r, _ = ctx
    before = r.app.state.calendar_store.path.read_bytes()
    result = turn(r, uuid4().hex, text)
    assert result["read_only"] and "1 to review" in result["answer"] and "1 unmatched" in result["answer"]
    assert "JS00822" in result["answer"] and "Proposed PO X-100" in result["answer"]
    assert "JS00823" in result["answer"] and "Reupload invoice" in result["answer"]
    board, *jobs = result["navigation"]
    assert board["target"] == "billing_board" and board["kind"] == "invoice" and board["drafts"] is True
    assert [j["job_id"] for j in jobs] == ["A", "B"]
    assert before == r.app.state.calendar_store.path.read_bytes()


def test_moses_filter_live_queue_by_invoice_ticket_and_followup(ctx, queue):
    r, _ = ctx
    ids = uuid4().hex
    one = turn(r, ids, "Any updated POs for JS00822?")
    assert "Alpha" in one["answer"] and "Beta" not in one["answer"]
    second = turn(r, ids, "Which invoices need re-uploading?")
    assert "Beta" in second["answer"] and "Alpha" not in second["answer"]
    payload = chat.Message(
        message="What about job 1226-4?", history=[{"role": "assistant", "content": second["answer"]}]
    )
    assert "Beta" in chat.saved_chat(payload, r)["answer"]
    queue.clear()
    assert "No matches" in chat.saved_chat(payload, r)["answer"]


@pytest.mark.parametrize("role", ["office", "lead", "tech", "hybrid"])
def test_moses_private_inbound_access_is_admin_only(ctx, role):
    r, _ = ctx
    r.state.auth_role = role
    result = turn(r, uuid4().hex, "Show customer PO replies")
    assert "administrator" in result["answer"] and not result["navigation"]


@pytest.mark.parametrize(
    "text",
    [
        "Send a PO update request to the customer",
        "Change job PO to XY-1234",
        "Check my supplier PO updates and tracking",
        "Find Atlas shipment orders",
        "Review invoice JS12345",
    ],
)
def test_existing_routes_are_left_alone(ctx, text):
    r, _ = ctx
    assert filing.handle(r, chat.Message(message=text), "pds") is None


def test_atlas_rechecks_posted_receipts_and_duplicate_links(req):
    receipt = store(req)
    copy = store(req)
    assert receipt["state"] == "Filed" and copy["state"] == "Linked expense"
    initial = records(req)
    thread = uuid4().hex
    answer = turn(req, thread, "Atlas, did my Meta bills get uploaded to expenses?")
    assert answer["read_only"] and "1 filed" in answer["answer"] and "1 linked" in answer["answer"]
    assert "$25.00" in answer["answer"] and "$50.00" not in answer["answer"]
    assert "12345" not in answer["answer"] and "87654321" not in answer["answer"]
    assert {n["target"] for n in answer["navigation"]} == {"atlas_inbox", "sdc_expenses", "atlas_ticket"}
    assert turn(req, thread, "Open the second one")["navigation"][0]["case_id"] == receipt["id"]
    assert "Filed in Expenses" in turn(req, thread, "Where did it go?")["answer"]
    assert "No new entry" in turn(req, thread, "Just duplicates")["answer"]
    assert len(initial) == 1 and initial == records(req)
    sdc_spending.paths(req)[0].write_text("[]")
    missing = turn(req, thread, "Did you file my Facebook ad receipts?")
    assert "2 to review" in missing["answer"] and "Filed in Expenses" not in missing["answer"]


def test_atlas_explains_holds_and_keeps_the_same_ticket(req, monkeypatch):
    held = store(req, BODY.replace("54321-12345", "").replace("Dec 24", "Dec 23"))
    store(req)
    monkeypatch.setattr(
        inbox, "listing", lambda *a, **kw: pytest.fail("A status check must never retry filing")
    )
    thread = uuid4().hex
    result = turn(req, thread, "Check Meta ad receipts")
    assert "1 to review" in result["answer"]
    held_list = turn(req, thread, "Which ones still need review?")
    assert held_list["navigation"][0]["case_id"] == held["id"]
    assert "transaction ID" in turn(req, thread, "Why is it stuck?")["answer"]
    with inbox.database(req) as db:
        db.execute("INSERT INTO inbox_folders VALUES (?,'Trash')", (held["id"],))
    stale = turn(req, thread, "Show me the original")
    assert "no longer available" in stale["answer"] and all("case_id" not in n for n in stale["navigation"])


def test_forwarded_bills_do_not_get_confused_with_paid_expenses(req):
    ticket = make(req)
    store(req)
    result = turn(req, uuid4().hex, "Atlas, where are the bills I forwarded today?")
    assert "Received today" in result["answer"] and "$140.52" in result["answer"]
    assert "$25.00" not in result["answer"] and result["navigation"][0]["case_id"] == ticket
    assert result["navigation"][-1]["target"] == "sdc_bills"
    assert "atlas@team.resend.app" in turn(req, uuid4().hex, "Where should I forward bills?")["answer"]


def test_finance_context_does_not_cross_threads_or_roles(req):
    held = store(req, BODY.replace("54321-12345", "").replace("Dec 24", "Dec 23"))
    thread = uuid4().hex
    assert held["id"] in json.dumps(turn(req, thread, "Did our Meta ad receipts get filed?"))
    other = chat.Message(message="Why is it stuck?", saved_thread=uuid4().hex, saved_turn=uuid4().hex)
    req.state.atlas_mail_context = {}
    assert filing.handle(req, other, "sdc") is None
    req.state.auth_role = "office"
    with pytest.raises(HTTPException) as caught:
        turn(req, thread, "Check Meta ad receipts")
    assert caught.value.status_code == 403


def test_photo_reading_discloses_its_limits_and_original_forwarding_destination(req, monkeypatch):
    seen = []
    monkeypatch.setattr(jesus_vision, "read_image", lambda raw, q: seen.append(q) or "Total paid $25.00.")
    text = jesus_vision.inspect(req, b"synthetic", "File the Meta bill")
    assert "atlas@team.resend.app" in text and "No expense or bill was filed" in text
    assert "budget or threshold" in seen[-1] and not records(req)
    assert jesus_vision.inspect(req, b"synthetic", "Describe the door") == "Total paid $25.00."
    assert seen[-1] == "Describe the door"


def test_moses_reports_blocked_without_offering_stale_job_or_reupload(ctx, queue):
    r, _ = ctx
    queue[1]["blocked"] = "The invoice changed after review."
    answer = turn(r, uuid4().hex, "Did they send the PO back?")
    assert "1 blocked" in answer["answer"] and "changed after review" in answer["answer"]
    assert "0 to reupload" in answer["answer"] and "Updated PO" not in answer["answer"]
    assert all(link.get("job_id") != "B" for link in answer["navigation"])
    follow = chat.Message(
        message="Which ones still need reupload?", history=[dict(role="assistant", content=answer["answer"])]
    )
    assert "No matches" in chat.saved_chat(follow, r)["answer"]


def test_moses_unavailable_po_queue_does_not_claim_empty(ctx, queue, monkeypatch):
    from app.services import pds_po_review_queue

    r, _ = ctx

    def unavailable(req):
        raise HTTPException(503, "synthetic")

    monkeypatch.setattr(pds_po_review_queue, "reviews", unavailable)
    answer = turn(r, uuid4().hex, "Show PO replies")
    assert "couldn’t verify" in answer["answer"] and answer["navigation"][0]["drafts"]


def test_atlas_forward_filter_rechecks_real_bill_and_expense_ledgers(req):
    from test_atlas_receipts_822 import BILL, RECEIPT, ADMIN

    store(req)
    for doc in (BILL, RECEIPT):
        assert store(req, doc, subject="FW: Document", sender=ADMIN, automatic=True)["state"] == "Filed"
    thread = uuid4().hex
    result = turn(req, thread, "I just forwarded receipts and bills")
    assert "2 forwarded documents" in result["answer"] and "2 filed" in result["answer"], result
    assert "Filed in Supplier bills" in result["answer"] and "Filed in Expenses" in result["answer"]
    assert "$25.00" not in result["answer"] and "$49.95" in result["answer"] and "$32.15" in result["answer"]
    bills = turn(req, thread, "What about bills?")
    assert "$49.95" not in bills["answer"] and "$32.15" in bills["answer"]
    ad = turn(req, thread, "Did the Meta receipts get filed?")
    assert "$25.00" in ad["answer"] and "$49.95" not in ad["answer"]
    other = turn(req, thread, "What about other receipts?")
    assert "$25.00" not in other["answer"] and "$49.95" in other["answer"]


def test_atlas_can_explain_receipt_date_without_exposing_ids(req, monkeypatch):
    from test_atlas_receipts_822 import incoming, SUMMARY

    ticket = incoming(req, monkeypatch, SUMMARY)
    thread = uuid4().hex
    result = turn(req, thread, "Have you posted my Instagram bills?")
    assert "1 filed" in result["answer"] and ticket["id"] == result["navigation"][0]["case_id"]
    detail = turn(req, thread, "Where did it go?")["answer"]
    assert "original Meta receipt date" in detail
    assert "887733332211" not in detail and "1234" not in detail


def test_moses_review_and_reupload_also_shows_unapproved_changes(ctx, queue):
    r, _ = ctx
    answer = turn(r, uuid4().hex, "Any updated POs to review and reupload?")["answer"]
    assert "Proposed PO X-100" in answer and "Updated PO Y-200" in answer


def test_missing_inbox_is_not_reported_as_empty_or_created_by_lookup(req):
    path = req.app.state.data_dir / "business_workspaces" / "sdc" / "atlas_inbox.sqlite"
    assert not path.exists()
    answer = turn(req, uuid4().hex, "Where are the Meta receipts?")["answer"]
    assert "couldn’t verify" in answer and not path.exists()
