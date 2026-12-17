"""Replay provider deliveries and calendar actions using disposable PDS stores."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.routers import pds_moses_center as center
from app.services import moses_pds_document_email as mail
from app.services.document_approvals_store import DocumentApprovalsStore
from app.services.pds_visit_slot import open_work_bucket
from test_pds_conversation_615 import ctx

INBOX = "inbox@example.test"
CLIENT = "buyer@example.test"
SITE = "42 Example Street"


@pytest.fixture
def office(ctx, monkeypatch):
    req, _ = ctx
    req.state.auth_user["email"] = "office@example.test"
    state = req.app.state
    state.document_approvals_store = DocumentApprovalsStore(state.data_dir)
    monkeypatch.setenv("PDS_INBOUND_MOSES", INBOX)
    monkeypatch.setenv("MOSES_PDS_DOCUMENT_SEND_ENABLED", "true")
    monkeypatch.setenv("MOSES_EMAIL_PROVIDER", "resend")
    monkeypatch.setenv("RESEND_API_KEY", "re_test_only")
    monkeypatch.setattr("app.services.moses_email_transport.send_resend_attachment", lambda *a, **kw: "fixture")
    return req


def issue(req, linked=True, kind="dispatch"):
    state = req.app.state
    job = state.calendar_store.create_job(dict(kind=kind, customer="Sample", address=SITE, email=CLIENT,
        date=date.today().isoformat(), status="Quote Sent")) if linked else {}
    doc = state.documents_store.create_pdf("estimate", dict(customer="Sample", address=SITE, service_address=SITE,
        job_id=job.get("id", ""), work="Proposal Includes - Replace the door closer."))
    proposal = mail.propose(req, "estimate", doc["number"], dict(to=CLIENT))["proposal"]
    assert mail.decide(req, proposal["id"], True)["sent"]
    return doc, {"subject": "Re: " + proposal["subject"], "text": "Approved " + doc["number"],
                 "from": CLIENT, "to": [INBOX], "authentication": {"dmarc": "pass"}}


def deliver(req, monkeypatch, message, twice=False):
    event = dict(type="email.received", data=dict(email_id=str(uuid4()), to=[INBOX]))
    monkeypatch.setattr(center, "provider", lambda path: message)
    receipt = center.receive(req, event)
    if twice:
        assert center.receive(req, event) == {"tracked": True}
    return next(r for r in center.index(req)["items"] if r["id"] == receipt["id"])


@pytest.mark.parametrize("linked,kind", [(True, "dispatch"), (True, "sales_lead"), (False, "dispatch")])
def test_approved_reply_creates_or_moves_one_unscheduled_ticket(office, monkeypatch, linked, kind):
    state = office.app.state
    doc, email = issue(office, linked, kind)
    email["text"] += ". Please invoice against PO #456.\nOn Monday the office wrote:\n> old message"
    initial = len(state.calendar_store.list_jobs())
    row = deliver(office, monkeypatch, email, twice=True)
    assert row["state"] == "Approved" and row["auto_open_work"]
    assert row["history"][-1]["action"].startswith("Prepared Open Work ")
    assert row["history"][-1]["actor"] == "Moses"
    job = state.calendar_store.get_job(row["job_id"])
    assert job["approved"] and open_work_bucket(job) == "dispatch"
    assert not job.get("scheduled_date") and not job.get("assigned_employee_ids")
    assert job["po_number"] == "PO456"
    assert job["description"] == "Replace the door closer."
    assert job["email"] == CLIENT
    assert not row["reply_id"] and not row.get("approved_order_sends")
    assert state.document_approvals_store.get_all()["items"]["estimate:" + doc["number"]]["approved"]
    recap = center.morning_update(office)
    group, = recap["completed"]["groups"]
    assert group["label"] == "Job in Open Work"
    assert group["items"][0]["job_id"] == job["id"]
    assert job["job_number"] in group["items"][0]["title"]
    assert recap["received"]["items"][0]["status"] == "Handled by Moses"
    assert "ready_work" not in recap
    repeated = deliver(office, monkeypatch, email)
    assert repeated["state"] == "Review" and not repeated["job_id"]
    assert len(state.calendar_store.list_jobs()) == initial + int(not linked)
    assert not center.ready_work(office)["approvals"]


@pytest.mark.parametrize("patch", [
    {"authentication": None}, {"authentication": {"dmarc": "fail"}},
    {"authentication": {}, "headers": {"Authentication-Results": "dmarc=pass"}},
    {"from": "other@example.test"}, {"from": "buyer@example.test, other@example.test"},
    {"to": ["elsewhere@example.test"], "cc": [INBOX]}, {"headers": {"Auto-Submitted": "auto-replied"}},
    {"created_at": "2020-01-01T12:00:00Z"}, {"html": "<div hidden>Approved</div>"},
    {"html": "<div>Approved if you lower the price.</div>"}, {"text": "Approved only if done today."},
    {"text": "Approved.\nThanks,\nWait for my written go ahead before starting."},
    {"text": "See below.\n> Approved"}, {"text": "Approved RE99888"},
])
def test_unverified_or_ambiguous_mail_stays_in_review(office, monkeypatch, patch):
    doc, email = issue(office)
    state = office.app.state
    before = state.calendar_store.path.read_bytes()
    row = deliver(office, monkeypatch, {**email, **patch})
    assert row["state"] == "Review" and not row["job_id"]
    assert state.calendar_store.path.read_bytes() == before
    assert not state.document_approvals_store.get_all()["items"]
    if patch == {"authentication": None}:
        card, = center.ready_work(office)["approvals"]
        assert card["description"] == "Replace the door closer." and card["address"] == SITE


@pytest.mark.parametrize("changed", ["pdf", "expired", "new_estimate", "other_site", "scheduled", "cancelled", "po"])
def test_recheck_current_document_and_ticket(office, monkeypatch, changed):
    state = office.app.state
    doc, email = issue(office)
    if changed == "pdf":
        (state.documents_store.dir / doc["filename"]).write_bytes(b"%PDF-changed")
    elif changed == "expired":
        rows = mail._load(mail._file(office))
        rows[0]["completed_at"] = (datetime.now(timezone.utc) - timedelta(days=31)).isoformat()
        mail._save(mail._file(office), rows)
    else:
        patch = {"new_estimate": {"sent_quote_number": "RE99888"}, "other_site": {"address": "10 Another Street"},
                 "scheduled": {"status": "Scheduled"}, "cancelled": {"status": "Cancelled"},
                 "po": {"po_number": "PO1"}}[changed]
        state.calendar_store.update_job(doc["job_id"], patch)
        if changed == "po":
            email["text"] += ". Please invoice against PO2."
    before = state.calendar_store.path.read_bytes()
    row = deliver(office, monkeypatch, email, twice=True)
    assert row["state"] == "Review" and not row["job_id"]
    assert state.calendar_store.path.read_bytes() == before
    assert not state.document_approvals_store.get_all()["items"]


def test_unconditional_short_reply_and_matching_html(office, monkeypatch):
    _, message = issue(office)
    message.update(text="Approved.", html="<p>Approved.</p>")
    row = deliver(office, monkeypatch, message)
    assert row["auto_open_work"] and row["job_id"]


@pytest.mark.parametrize("collision", ["site", "po", "estimate"])
def test_approval_never_opens_a_second_ticket_for_a_potential_match(office, monkeypatch, collision):
    doc, message = issue(office, False)
    fields = {"site": {"address": "42 Example St, Unit 3"}, "po": {"po_number": "PO456"},
              "estimate": {"estimate_number": doc["number"]}}[collision]
    message["text"] += ". Please invoice against PO456."
    calendar = office.app.state.calendar_store
    calendar.create_job(dict(customer="Sample", date=date.today().isoformat(), **fields))
    before = calendar.path.read_bytes()
    row = deliver(office, monkeypatch, message)
    assert row["state"] == "Review" and not row["job_id"]
    assert calendar.path.read_bytes() == before


def test_simultaneous_provider_redelivery(office, monkeypatch):
    state = office.app.state
    doc, message = issue(office, False)
    event = dict(type="email.received", data=dict(email_id=str(uuid4()), to=[INBOX]))
    monkeypatch.setattr(center, "provider", lambda path: message)
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert all(result["tracked"] for result in pool.map(lambda _:center.receive(office,event),range(4)))
    row, = center.index(office)["items"]
    assert row["auto_open_work"]
    assert len([job for job in state.calendar_store.list_jobs() if job.get("estimate_number") == doc["number"]]) == 1


@pytest.mark.parametrize("subject,scope,bucket,action", [
    ("Service request", "Please repair the sticking entrance door.", "dispatch", "Approve job"),
    ("Estimate request", "Please quote a new entrance door.", "sales_lead", "Approve lead"),
])
def test_prepared_drafts_are_read_only_until_saved_and_exclude_duplicates(office, monkeypatch, subject, scope, bucket, action):
    state = office.app.state
    message = {"subject": subject, "text": f"Customer: Sample\nAddress: {SITE}\n{scope}", "from": CLIENT, "to": [INBOX]}
    deliver(office, monkeypatch, message)
    row = deliver(office, monkeypatch, message)
    assert not row["routing_pending"] and row["state"] == "Review" and not row["job_id"]
    assert row["scope"] == scope
    assert row["ready_work"]["bucket"] == bucket
    dbpath = state.data_dir / "moses_intake.sqlite3"
    before = state.calendar_store.path.read_bytes(), dbpath.read_bytes()
    assert center.ready_work(office)[bucket] == [row["ready_work"]]
    assert before == (state.calendar_store.path.read_bytes(), dbpath.read_bytes())
    saved = center.review(office, row["id"], center.Decision(**row, action=action))
    job = state.calendar_store.get_job(saved["job_id"])
    assert open_work_bucket(job) == bucket
    assert not center.ready_work(office)[bucket]


@pytest.mark.parametrize("role,workspace", [("tech","pds"), ("office","pds"), ("office_admin","sdc")])
def test_ready_cards_are_private(office, role, workspace):
    office.state.auth_role = role
    office.session["active_platform"] = workspace
    with pytest.raises(HTTPException) as exc:
        center.ready_work(office)
    assert exc.value.status_code == 403
