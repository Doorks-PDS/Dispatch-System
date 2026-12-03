"""Exercise the stored paperwork, customer email dialogue and publicly accessible Atlas examples."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import pytest

from app.services import moses_email_transport, moses_service_email as wording, pds_schedule_notifications as notifications
from test_pds_conversation_615 import Conversation, ctx

FIELD_NOTES = ("The technician found the rear concrete slopes toward the doors. After the rain the water pooled outside "
               "and came in over a half inch lip and a half inch threshold. We recommend a concrete contractor evaluate the grade.")
DRAFT = ("Our technician found that the concrete slopes toward the rear entrance. Rainwater pooled outside and entered "
         "despite the half-inch lip and half-inch threshold. We recommend having a concrete contractor evaluate the grade.")


@pytest.mark.parametrize("decision", ["yes", "cancel"])
def test_customer_email_review(ctx, monkeypatch, decision):
    req, job = ctx
    answers = iter([DRAFT, DRAFT.replace("Our technician found that the concrete slopes", "The concrete slopes")])
    monkeypatch.setattr(wording, "language_fields", lambda instructions, note: {"body": next(answers)})
    monkeypatch.setattr(notifications, "ready", lambda _: None)
    monkeypatch.setenv("PDS_SCHEDULE_EMAIL_SEND_ENABLED","true")
    monkeypatch.setenv("MOSES_DOCUMENTS_FROM","sender@example.test")
    deliveries = []
    def test_transport(message):
        deliveries.append(message)
        return "test-receipt"
    monkeypatch.setattr(moses_email_transport, "send_resend", test_transport)
    chat = Conversation(req, job["id"])
    assert "tell the customer" in chat.send("Help me draft an email to the contact for this job.")
    preview = chat.send(FIELD_NOTES)
    assert DRAFT in preview and "qa@example.com" in preview
    revised = chat.send("Make that shorter.")
    proposals = notifications.history(req, job["id"])["items"]
    pending = [p for p in proposals if p["status"] == "pending"]
    assert len(pending) == 1 and pending[0]["message"] in revised
    assert "The concrete slopes" in revised and "Our technician" not in revised
    assert not deliveries
    result = chat.send(decision)
    if decision == "yes":
        assert "test-receipt" in result and len(deliveries) == 1
        assert deliveries[0]["text"] == pending[0]["message"]
    else:
        assert "cancel" in result.lower() and not deliveries


@pytest.mark.parametrize("provider", [{}, {"body":"We will replace 3 doors free of charge."}, {"body":"Subject: Payment requested"}])
def test_uncertain_draft_uses_source(ctx, monkeypatch, provider):
    req, job = ctx
    monkeypatch.setattr(wording, "language_fields", lambda *args: provider)
    chat = Conversation(req, job["id"])
    chat.send("Draft an email to the customer for this job.")
    reply = chat.send(FIELD_NOTES)
    assert "Review this draft" in reply and "recommend a concrete contractor" in reply
    stored = notifications.history(req,job["id"])["items"][0]
    assert "Review this draft" not in stored["message"] and "3 doors" not in stored["message"]
    assert wording.measurements(stored["message"]) == ["0.5","0.5"]
    assert "cancel" in chat.send("cancel").lower()


def test_verbatim_and_cached_draft(monkeypatch):
    calls = []
    def provider(instructions, text):
        calls.append(text)
        return {"body":DRAFT}
    monkeypatch.setattr(wording,"language_fields",provider)
    fields = {"body":FIELD_NOTES}
    assert wording.draft(fields,FIELD_NOTES) == (DRAFT,"")
    assert wording.draft(fields,"Copy me too.") == (DRAFT,"")
    fields["body"] = "Use my exact words: " + FIELD_NOTES
    assert wording.draft(fields,"use my exact words") == (FIELD_NOTES,"")
    assert wording.draft(fields,"Copy me too.") == (FIELD_NOTES,"")
    assert calls == [FIELD_NOTES]


def test_field_form_and_parallel_camera_uploads(ctx):
    req, job = ctx
    store = req.app.state.calendar_store
    payload = dict(date=job["date"], door_type="Storefront Door", technician_name="Drew", time_in="08:15",time_out="10:30")
    command = uuid4().hex
    saved = store.add_completion_form(job["id"],payload,command_id=command)
    assert store.add_completion_form(job["id"],payload,command_id=command)["id"] == saved["id"]
    def upload(data):
        key, body = data
        return store.add_completion_attachments(job["id"],saved["id"], [("camera.jpg",body)], upload_key=key)[0]
    with ThreadPoolExecutor(max_workers=4) as pool:
        rows = list(pool.map(upload,[("first", b"entry"),("second",b"hinge"),("first",b"entry"),("third",b"closer")]))
    assert rows[0]["filename"] == rows[2]["filename"]
    files = store.get_job(job["id"])["completion_forms"][0]["attachments"]
    assert len(files)==3 and {Path(f["path"]).read_bytes() for f in files}=={b"entry",b"hinge",b"closer"}
    with pytest.raises(ValueError,match="different file"):
        upload(("first",b"changed"))


def test_confirm_only_applies_to_current_review(ctx):
    request, job = ctx
    chat = Conversation(request,job["id"])
    store = request.app.state.calendar_store
    chat.send(f"Change the status on job #{job['job_number']} to Parts on Order.")
    assert store.get_job(job["id"])["status"] == "Scheduled"
    assert "Updated" in chat.send("Confirm.")
    assert store.get_job(job["id"])["status"] == "Parts on Order"
    assert "waiting for approval" in chat.send("Confirm.")


def test_lookup_new_number_after_selected_visit(ctx, monkeypatch):
    from app.services import moses_schedule_lookup as schedule
    from datetime import date
    request, job = ctx
    monkeypatch.setattr(schedule, "office_today", lambda:date.fromisoformat(job["date"]))
    other=request.app.state.calendar_store.create_job(dict(customer="Harbor Clinic",kind="dispatch",
       date=job["date"],job_number="1126-81",address="750 Training Lane"))
    chat=Conversation(request)
    chat.send("What's on our schedule today?")
    chat.send("The Harbor Clinic one.")
    reply=chat.send("What's the address for job #"+job["job_number"]+"?")
    assert job["address"] in reply and other["address"] not in reply
    request.state.auth_user={"id":"u-d","name":"Drew Hill"}
    request.state.auth_role="tech"
    reply=Conversation(request).send("Show me the Harbor Clinic job today.")
    assert "No matching visits" in reply and job["address"] not in reply and other["address"] not in reply


@pytest.mark.parametrize("kind", ["dispatch", "sales_lead"])
def test_mobile_form_retry_keeps_original_and_rejects_changed_draft(ctx, kind):
    from app.services.calendar_store import FieldFormConflict

    request, _ = ctx
    store = request.app.state.calendar_store
    job = store.create_job({"kind": kind, "customer": "Test Site", "date": "2026-12-02"})
    key = "field-" + uuid4().hex
    field = "tech_notes" if kind == "dispatch" else "recommendations"
    data = dict(date="2026-12-02", technician_name="Drew", door_type="Storefront Door",
                time_in="22:30", time_out="01:00", **{field:"Checked rear closer"})
    form = store.add_completion_form(job["id"], data, command_id=key)
    if kind == "dispatch":
        assert form["time_onsite_hours"] == 2.5
    assert store.add_completion_form(job["id"], dict(reversed(list(data.items()))), command_id=key)["id"] == form["id"]
    with pytest.raises(FieldFormConflict, match="already saved"):
        store.add_completion_form(job["id"], {**data,field:"Other work"}, command_id=key)
    for bad in ["22:30","22:31","27:00","11:82",""]:
        with pytest.raises(ValueError):
            store.add_completion_form(job["id"], dict(data,time_out=bad))
        with pytest.raises(ValueError):
            store.update_completion_form(job["id"],form["id"],{"time_out":bad})
    stored = store.get_job(job["id"])["completion_forms"]
    assert len(stored) == 1 and stored[0][field] == data[field] and stored[0]["time_out"] == "01:00"
