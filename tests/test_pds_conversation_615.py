from concurrent.futures import ThreadPoolExecutor
from datetime import date
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from app.routers import doorks_assistant as chat, pds_van_stock as vans
from app.services import pds_conversation_tasks as tasks, socal_addresses
from app.services.address_store import AddressStore
from app.services.calendar_store import CalendarStore
from app.services.documents_store import DocumentsStore
from app.services.timeoff_store import TimeOffStore


@pytest.fixture
def ctx(tmp_path, monkeypatch):
    monkeypatch.setenv("DOORKS_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(tasks, "office_today", lambda: date(2026, 11, 30))
    people = [
        {"id": "d", "name": "Drew Hill", "role": "tech", "login_user_id": "u-d"},
        {"id": "d2", "name": "Drew Jones", "role": "tech"},
        {
            "id": "j",
            "name": "Jason Office",
            "role": "office_admin",
            "login_user_id": "u-j",
        },
    ]
    s = SimpleNamespace(
        data_dir=tmp_path,
        project_root=tmp_path,
        employees_store=SimpleNamespace(list=lambda: people),
        calendar_store=CalendarStore(tmp_path),
        timeoff_store=TimeOffStore(tmp_path),
        documents_store=DocumentsStore(tmp_path),
    )
    r = SimpleNamespace(
        app=SimpleNamespace(state=s),
        state=SimpleNamespace(
            auth_user={"id": "u-j", "name": "Jason Office"}, auth_role="office_admin"
        ),
        session={"active_platform": "pds"},
    )
    s.require_key = lambda *args: r.state.auth_role
    job = s.calendar_store.create_job(
        {
            "customer": "Example Co",
            "kind": "dispatch",
            "date": "2026-11-30",
            "job_number": "1126-77",
            "address": "123 Main St",
            "email": "qa@example.com",
        }
    )
    s.calendar_store.update_job(
        job["id"],
        {
            "assigned_employee_ids": ["d"],
            "status": "Scheduled",
            "email": "qa@example.com",
        },
    )
    (tmp_path / "parts_catalog.json").write_text(
        json.dumps(
            {
                "items": [
                    {
                        "id": "p",
                        "part_number": "DS-22",
                        "description": "Door stop",
                        "price": "12.00",
                        "item_type": "part",
                    }
                ]
            }
        )
    )
    (tmp_path / "pricing.json").write_text(
        json.dumps(
            {
                "trip": 175,
                "fuel": 20,
                "labor": 175,
                "crew_labor": 235,
                "tax": 7.75,
                "default_terms": "Net 30",
            }
        )
    )
    return r, job


class Conversation:
    def __init__(self, r, job_id=""):
        self.r = r
        self.thread = uuid4().hex
        self.version = 0
        self.job = job_id

    def payload(self, text):
        return chat.Message(
            message=text,
            task_context={
                "thread": self.thread,
                "turn": uuid4().hex,
                "job_id": self.job,
                "version": self.version,
            },
        )

    def send(self, text):
        response = chat.chat(self.payload(text), self.r)
        self.version = response["task_version"]
        return response["answer"]


def test_named_sick_followups_replay_and_conflict(ctx):
    r, _ = ctx
    c = Conversation(r)
    assert "full name" in c.send("Drew is out sick today")
    assert "Drew Hill" in c.send("Drew Hill")
    stale = c.payload("yes")
    assert "2026-12-01" in c.send("actually tomorrow for two days")
    assert "2026-12-02" in chat.chat(stale, r)["answer"]
    assert not r.app.state.timeoff_store.list_items()
    confirm = c.payload("yes")
    with ThreadPoolExecutor(3) as pool:
        receipts = list(pool.map(lambda _: chat.chat(confirm, r), range(3)))
    assert receipts[0] == receipts[1] == receipts[2]
    [row] = r.app.state.timeoff_store.list_items()
    assert (
        row["employee_id"] == "d"
        and row["status"] == "approved"
        and row["start_date"] == "2026-12-01"
    )


def test_self_leave_and_other_actor(ctx):
    r, _ = ctx
    c = Conversation(r)
    assert "Jason" in c.send("I'm out sick today")
    confirm = c.payload("yes")
    r.state.auth_user = {"id": "u-d", "name": "Drew Hill"}
    r.state.auth_role = "tech"
    assert "unavailable" in chat.chat(confirm, r)["answer"]
    c = Conversation(r)
    assert "office approval" in c.send("I'm out sick today")
    assert "Pending" in c.send("yes")
    assert r.app.state.timeoff_store.list_items()[0]["employee_id"] == "d"
    c = Conversation(r)
    assert "own" in c.send("Drew Jones is sick today")


def test_current_ticket_field_form(ctx):
    r, job = ctx
    r.state.auth_user = {"id": "u-d", "name": "Drew Hill"}
    r.state.auth_role = "tech"
    c = Conversation(r, job["id"])
    assert "type of door" in c.send("Do my completion form for this job")
    assert "time in" in c.send("storefront door")
    assert "do on site" in c.send("8 am to 10:30 am")
    assert "parts" in c.send("Adjusted the closer and tested the door").lower()
    summary = c.send("none")
    assert "Scheduled" in summary and "08:00–10:30" in summary
    assert "Filed" in c.send("yes")
    j = r.app.state.calendar_store.get_job(job["id"])
    assert (
        len(j["completion_forms"]) == 1
        and j["completion_forms"][0]["time_onsite_hours"] == 2.5
    )
    assert j["status"] == "Scheduled"
    r.app.state.calendar_store.update_job(job["id"], {"assigned_employee_ids": []})
    assert "job number you can access" in Conversation(r, job["id"]).send(
        "Do my completion form"
    )


def test_estimate_numbered_only_after_review(ctx):
    r, job = ctx
    c = Conversation(r, job["id"])
    assert "work" in c.send("Build this estimate").lower()
    assert "part" in c.send("Repair the bottom pivot").lower()
    summary = c.send(
        "No parts, single technician, 2 hours, 1 trip, 1 fuel surcharge, no freight, tax 7.75%"
    )
    assert "$545.00" in summary, summary
    assert not r.app.state.documents_store.list_documents(job_id=job["id"])
    assert "Saved estimate RE" in c.send("yes")
    [doc] = r.app.state.documents_store.list_documents(job_id=job["id"])
    assert "Repair the bottom pivot" in doc["work"] and doc["number"].startswith("RE")


def test_direct_receipt_and_transfer_are_different(ctx):
    r, _ = ctx
    c = Conversation(r)
    assert "warehouse" in c.send("Receive 8 units of DS-22 into the warehouse")
    assert "receipt" in c.send("yes")
    vans.set_up_van(vans.VanSetup(employee_id="d"), r)
    assert "Drew Hill" in c.send(
        "Receive 2 units of DS-22 directly into Drew Hill's van"
    )
    assert "receipt" in c.send("yes")
    assert "warehouse" in c.send(
        "Load 3 units of DS-22 from the warehouse into Drew Hill's van"
    )
    c.send("yes")
    view = vans.overview(r)
    assert view["catalog"][0]["warehouse"] == 5
    assert view["vans"][0]["items"][0]["quantity"] == 5


def test_notification_confirm_only(ctx, monkeypatch):
    from app.services import (
        pds_schedule_notifications as notify,
        moses_email_transport as transport,
    )

    r, job = ctx
    c = Conversation(r, job["id"])
    calls = []
    monkeypatch.setenv("PDS_SCHEDULE_EMAIL_SEND_ENABLED", "true")
    monkeypatch.setenv("MOSES_DOCUMENTS_FROM", "qa@example.com")
    monkeypatch.setattr(notify, "ready", lambda *args: None)
    monkeypatch.setattr(
        transport, "send_resend", lambda msg: calls.append(msg) or "fake-provider-id"
    )
    summary = c.send("Update this customer that we're heading there in 20 minutes")
    assert "20 minutes" in summary and "qa@example.com" in summary and not calls
    confirm = c.payload("yes, send it")
    assert "fake-provider-id" in chat.chat(confirm, r)["answer"]
    chat.chat(confirm, r)
    assert len(calls) == 1
    assert "scheduler for SMS" in Conversation(r, job["id"]).send(
        "Text this customer we're heading over"
    )


@pytest.mark.parametrize(
    "q,expected",
    [
        ("1600 Pacific Highway, San Diego", "92101"),
        ("1 Civic Center Plaza, Irvine", "92606"),
        ("200 S Anaheim Blvd, Anaheim", "92805"),
        ("4080 Lemon, Riverside", "925"),
    ],
)
def test_regional_matches(q, expected):
    assert any(x["zip"].startswith(expected) for x in socal_addresses.suggest(q))
    assert not socal_addresses.suggest("123 Main Street, Denver")


def test_scoped_sites_before_dedup(tmp_path, monkeypatch):
    monkeypatch.setenv("DOORKS_DATA_DIR", str(tmp_path))
    store = AddressStore(tmp_path)
    store.path.write_text(
        json.dumps(
            {
                "items": [
                    {"id": n, "customer": owner, "address": site}
                    for n, owner, site in [
                        ("1", "A", "Common St"),
                        ("2", "B", "Common St"),
                        ("3", "A", "A only"),
                        ("4", "B", "B only"),
                    ]
                ]
            }
        )
    )
    assert store.customer_sites("B") == ["B only", "Common St"]
    assert store.customer_sites("C") == []


def test_proposal_followup_and_provider_receipt(ctx, monkeypatch):
    from app.services import moses_email_transport as transport

    r, job = ctx
    c = Conversation(r, job["id"])
    for k, v in {
        "MOSES_EMAIL_PROVIDER": "resend",
        "RESEND_API_KEY": "re_offline_615",
        "MOSES_DOCUMENTS_FROM": "noreply@example.test",
        "MOSES_PDS_DOCUMENT_SEND_ENABLED": "true",
        "MOSES_PDS_ESTIMATES_REPLY_TO": "office@example.test",
        "MOSES_PDS_GENERAL_EMAIL": "office@example.test",
    }.items():
        monkeypatch.setenv(k, v)
    calls = []

    class Provider:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, *args):
            return b'{"id":"offline-proposal-615"}'

    def send(req, timeout):
        calls.append(req)
        return Provider()

    monkeypatch.setattr(transport, "urlopen", send)
    c.send("Prepare an estimate")
    c.send("Adjust the door")
    summary = c.send(
        "no parts, single technician, 1 hour, 1 trip, 1 fuel surcharge, no freight, tax 7.75%"
    )
    assert "total" in summary
    saved = c.send("yes")
    assert "Saved estimate RE" in saved
    c.job = ""
    preview = c.send("Send this proposal")
    assert "qa@example.com" in preview and ".pdf" in preview and not calls, preview
    receipts = c.payload("yes send it")
    answer = chat.chat(receipts, r)["answer"]
    assert "offline-proposal-615" in answer, answer
    assert chat.chat(receipts, r)["answer"] == answer and len(calls) == 1


def test_technician_estimate_and_office_send_review(ctx, monkeypatch):
    r, job = ctx
    for k, v in {
        "MOSES_EMAIL_PROVIDER": "resend",
        "RESEND_API_KEY": "offline",
        "MOSES_DOCUMENTS_FROM": "writer@example.test",
        "MOSES_PDS_ESTIMATES_REPLY_TO": "dispatch@example.test",
        "MOSES_PDS_DOCUMENT_SEND_ENABLED": "true",
    }.items():
        monkeypatch.setenv(k, v)
    r.state.auth_role = "tech"
    r.state.auth_user = {"id": "u-d", "name": "Drew Hill"}
    c = Conversation(r, job["id"])
    assert "work" in c.send("Build this estimate").lower()
    c.send("Adjust the bottom pivot")
    summary = c.send(
        "no parts, single technician, 1 hour, no trips, no fuel, no freight, tax 7.75%"
    )
    assert "total $175.00" in summary.lower(), summary
    assert "Saved estimate" in c.send("yes")
    assert "office review" in c.send("Send this proposal")
    r.app.state.calendar_store.update_job(job["id"], {"assigned_employee_ids": []})
    assert "job number you can access" in Conversation(r, job["id"]).send(
        "Build this estimate"
    )


def test_unfamiliar_phrasing_can_prepare_but_not_approve(ctx, monkeypatch):
    r, _ = ctx
    c = Conversation(r)
    monkeypatch.setattr(
        tasks, "language_fields", lambda *_: {"kind": "sick", "approve": True}
    )
    reply = c.send("Drew Jones caught the flu and needs off today")
    assert "Drew Jones" in reply and "confirm" in reply
    assert not r.app.state.timeoff_store.list_items()


def test_common_site_keeps_both_customer_owners(tmp_path, monkeypatch):
    monkeypatch.setenv("DOORKS_DATA_DIR", str(tmp_path))
    store = AddressStore(tmp_path)
    store.create({"customer": "Customer A", "address": "100 Plaza"})
    store.create({"customer": "Customer B", "address": "100 Plaza"})
    assert (
        store.customer_sites("Customer A")
        == store.customer_sites("Customer B")
        == ["100 Plaza"]
    )


@pytest.mark.parametrize(
    "wording",
    [
        "Jason is out sick today",
        "I'm out sick today",
        "I was out sick today",
        "Im out sick today",
    ],
)
def test_sick_call_with_office_login_only(ctx, wording):
    r, _ = ctx
    r.app.state.employees_store = SimpleNamespace(list=lambda: [])
    user = {
        "id": "u-j",
        "role": "office_admin",
        "name": "Jason Brewster",
        "active": True,
    }
    r.state.auth_user = user
    r.app.state.users_store = SimpleNamespace(list_users=lambda: [user])
    c = Conversation(r)
    assert "Jason Brewster" in c.send(wording)
    assert "Approved sick leave" in c.send("yes")
    [saved] = r.app.state.timeoff_store.list_items()
    assert saved["employee_id"] == user["id"] and saved["employee_name"] == user["name"]


def test_sick_call_name_answer_and_unmatched_recovery(ctx):
    r, _ = ctx
    r.app.state.employees_store = SimpleNamespace(list=lambda: [])
    r.app.state.users_store = SimpleNamespace(
        list_users=lambda: [
            {
                "id": "u-j",
                "role": "office_admin",
                "name": "Jason Brewster",
                "active": True,
            },
            {"id": "old", "role": "tech", "name": "Gone Person", "active": False},
        ]
    )
    c = Conversation(r)
    assert "Which employee" in c.send("Someone called out sick tomorrow")
    missing = c.send("Gone")
    assert (
        "couldn’t match" in missing
        and "Jason Brewster" in missing
        and "Gone Person" not in missing
    )
    review = c.send("Jason")
    assert "Jason Brewster" in review and "2026-12-01" in review
    assert "Approved sick leave" in c.send("yes")
