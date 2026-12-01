from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from app.routers import doorks_assistant as chat, pds_scheduling as api
from app.services import pds_crew_reminders as reminders
from app.services.job_history import display_jobs
from app.services.pds_visit_slot import primary_visit
from test_moses_schedule_lookup_620 import dispatch
from test_pds_conversation_615 import Conversation, ctx

DAY = "2026-12-02"
TWO = "Schedule Richard and Alfredo for tomorrow's Cushman Wakefield job."
VOICE = "schedule cushion and Wakefield job tomorrow for Richard and Alfredo second job"


@pytest.fixture
def office(dispatch):
    req, _, _ = dispatch
    people = req.app.state.employees_store.list()
    people.append({"id": "richard", "name": "Richard Ebert", "role": "tech"})
    for person in people:
        person.update(login_user_id=person["id"], email=person["id"]+"@example.test")
    req.app.state.users_store = SimpleNamespace(list_users=lambda: people)
    store = req.app.state.calendar_store
    fields = {"customer": "Cushman & Wakefield", "date": DAY, "kind": "dispatch",
              "job_number": "1226-18", "address": "41 Grove Road"}
    store.create_job({**fields, "date": "2026-12-01", "job_number": "1226-17"})
    return req, store, store.create_job(fields)


@pytest.mark.parametrize(("prompt", "ids", "order"), [
    (TWO, ["richard", "alfredo"], ""),
    ("Schedule Richard Ebert and Alfredo Lemus for tomorrow's Cushman & Wakefield job.", ["richard", "alfredo"], ""),
    ("Schedule Richard for tomorrow's Cushman Wakefield job.", ["richard"], ""),
    (VOICE, ["richard", "alfredo"], "2"),
    ("Can you assign Richard and Alfredo to tomorrow’s Cushman and Wakefield visit?", ["richard", "alfredo"], ""),
])
def test_review_each_transcript_then_confirm_once(office, prompt, ids, order):
    req, store, job = office
    c = Conversation(req)
    preview = c.send(prompt)
    assert all(x in preview for x in ("Cushman & Wakefield", "#1226-18", "2026-12-02", "Richard Ebert", "confirm")), preview
    assert ("Alfredo Lemus" in preview) == ("alfredo" in ids)
    assert not store.get_job(job["id"]).get("assigned_employee_ids")
    payload = c.payload("yes")
    assert chat.chat(payload, req) == chat.chat(payload, req)
    saved = store.get_job(job["id"])
    assert saved["assigned_employee_ids"] == ids and str(saved.get("stop_order") or "") == order


def test_same_day_only_offer_cushman_and_keep_crew_when_user_says_yes(office):
    req, store, _ = office
    second = store.create_job({"customer":"Cushman and Wakefield", "kind":"dispatch", "address":"82 Broad Ave",
                               "job_number":"1226-19", "date":DAY})
    c = Conversation(req)
    choices = c.send(VOICE)
    assert all(k in choices for k in ("Which visit", "1226-18", "1226-19"))
    assert all(k not in choices for k in ("Irvine", "Tri-City", "1226-17"))
    assert c.send("yes") == choices
    review = c.send("#1226-19")
    assert all(k in review for k in ("#1226-19", "Richard Ebert and Alfredo Lemus", "Second job"))
    assert "Scheduled" in c.send("yes")
    assert store.get_job(second["id"])["stop_order"] == "2"


def test_unknown_customer_never_falls_back_and_ambiguous_tech_keeps_crew(office):
    req, store, job = office
    assert "No matching visit" in Conversation(req).send(TWO.replace("Cushman Wakefield","Missing Customer"))
    req.app.state.employees_store.list().append({"id":"rb","name":"Richard Brown","role":"tech","login_user_id":"rb"})
    c = Conversation(req)
    assert "Which Richard" in c.send(TWO)
    assert "Which Richard" in c.send("yes")
    assert "Richard Ebert and Alfredo Lemus" in c.send("Richard Ebert")
    assert not store.get_job(job["id"]).get("assigned_employee_ids")


def test_reads_permissions_and_fresh_instruction(office):
    req, store, job = office
    c = Conversation(req)
    assert "No matching visits" in c.send("What's on Richard's schedule tomorrow?")
    assert "Second job" in c.send(VOICE)
    new = c.send("Schedule Richard for tomorrow's Cushman Wakefield job.")
    assert "Alfredo" not in new and "Second job" not in new and "confirm" in new
    req.state.auth_role = "tech"
    assert "office access" in c.send("yes").lower()
    assert not store.get_job(job["id"]).get("assigned_employee_ids")


def test_notes_in_chat_calendar_and_actual_delivery_envelopes(office, monkeypatch):
    req, store, job = office
    c = Conversation(req)
    prompt = TWO + " Crew note: Use the east gate. Richard should pick up the <closer> at the shop. Alfredo should go straight to the jobsite."
    review = c.send(prompt)
    assert all(k in review for k in ("Richard Ebert: pick up", "Alfredo Lemus: go straight", "Whole crew: Use the east gate"))
    assert not store.get_job(job["id"]).get("crew_note")
    assert "Scheduled" in c.send("yes")
    monkeypatch.setattr(reminders, "channel_ready", lambda *args:"")
    people = {i: {"name":i,"sms":i+"-phone","email":i+"@example.test"} for i in ("richard","alfredo")}
    monkeypatch.setattr(reminders, "contacts", lambda _:people)
    sent = {}
    def submit(channel, address, day, body):
        assert address not in sent
        sent[address] = body
        return "accepted"
    monkeypatch.setattr(reminders,"submit",submit)
    preview = reminders.run(req, DAY, ["email","sms"])
    assert not sent
    reminders.run(req, DAY, ["email","sms"], send=True, expected=preview["fingerprint"])
    assert len(sent)==4
    for i, included, excluded in [("richard","pick up","go straight"),("alfredo","go straight","pick up")]:
        email = sent[i+"@example.test"]
        for text in [email["text"],email["html"],sent[i+"-phone"]]:
            assert "Use the east gate" in text and included in text and excluded not in text
    assert "&lt;closer&gt;" in sent["richard@example.test"]["html"]
    assert all(r["status"]=="Already submitted" for r in reminders.run(req,DAY,["email","sms"])["results"])
    req.state.auth_role="tech"
    req.state.auth_user={"id":"richard","name":"Richard Ebert"}
    assert "go straight" not in str(api.my_jobs(req, DAY))
    assert "pick up" in str(api.my_jobs(req, DAY))
    spoken = Conversation(req).send("What is on my schedule tomorrow?")
    assert "pick up" in spoken and "Use the east gate" in spoken and "go straight" not in spoken
    assert "technician_notes" not in display_jobs(req,[store.get_job(job["id"])])[0]


def test_instruction_edits_versioning_returns_and_recipient_changes(office):
    req,store,job = office
    ident=job["id"]
    def save(visit, expected=None, **fields):
        return api.save_visit(ident,visit,api.VisitChange(expected=expected,**fields),req)["job"]
    saved = save("primary",primary_visit(job),date=DAY,employee_ids=["richard","alfredo"],
                 crew_note="East gate",technician_notes={"richard":"Shop first"})
    initial = primary_visit(saved)
    ret = str(uuid4())
    saved = save(ret, date="2026-12-04", employee_ids=["alfredo"], crew_note="Meet supplier")
    assert "East gate" not in str(reminders.itineraries(req,"2026-12-04"))
    assert "Meet supplier" not in str(reminders.itineraries(req,DAY))
    c=Conversation(req)
    assert "Bring hinges" in c.send("Add a crew note to tomorrow's Cushman Wakefield job: Bring hinges")
    assert "Saved technician instructions" in c.send("yes")
    assert store.get_job(ident)["assigned_employee_ids"]==["richard","alfredo"]
    with pytest.raises(HTTPException,match="visit changed"):
        save("primary", initial, date=DAY, crew_note="Wrong overwrite")
    with pytest.raises(HTTPException,match="assigned"):
        save("primary",primary_visit(store.get_job(ident)),date=DAY,technician_notes={"nobody":"Secret"})
    changed=save("primary", primary_visit(store.get_job(ident)), date=DAY, employee_ids=["alfredo"])
    assert not changed.get("technician_notes")
    assert changed["crew_note"]=="Bring hinges"


def test_reminder_preview_expires_when_note_changes(office,monkeypatch):
    req,store,job=office
    c=Conversation(req)
    c.send(TWO); c.send("yes")
    monkeypatch.setattr(reminders,"channel_ready",lambda *args:"")
    preview=reminders.run(req,DAY,["email"])
    assert "pick up" in c.send("Add a crew note to tomorrow's Cushman Wakefield job: Richard should pick up the hinges")
    c.send("yes")
    with pytest.raises(HTTPException,match="changed"):
        reminders.run(req,DAY,["email"],send=True,expected=preview["fingerprint"])


def test_long_sms_keeps_every_instruction():
    body="Priority Door Systems\n"+" ".join("stop-"+str(i)+" 🧰"*15 for i in range(130))
    parts=reminders.sms_messages(body)
    restored=" ".join(part.split("\n",1)[1] for part in parts)
    assert body.split()==restored.split()
    assert all(len(part.encode("utf-16-le"))//2<=1500 for part in parts)


def test_whole_crew_plus_named_note_and_unnamed_pickup(office):
    req,store,job=office
    c=Conversation(req)
    c.send(TWO)
    reply=c.send("One of them should pick up hinges at the supplier.")
    assert "Who on this crew" in reply and "confirm" not in reply
    preview=c.send("Alfredo")
    assert "Alfredo Lemus: pick up" in preview and "Richard Ebert and Alfredo Lemus" in preview
    c.send("yes")
    other=Conversation(req)
    preview=other.send("Add a crew note to tomorrow’s Cushman Wakefield job: Use the rear entrance. Richard should meet at the shop.")
    assert "Whole crew: Use the rear entrance" in preview and "Richard Ebert: meet at the shop" in preview
    other.send("yes")
    saved=store.get_job(job["id"])
    assert saved["technician_notes"]["alfredo"].startswith("pick up hinges")
    assert saved["technician_notes"]["richard"].startswith("meet at the shop")


def test_crew_revision_and_numeric_stop(office):
    req,store,job=office
    c=Conversation(req)
    assert "Second job" in c.send(VOICE.replace("second","2nd"))
    reply=c.send("Actually, just Richard")
    assert "Richard Ebert" in reply and "Alfredo" not in reply and "Second job" in reply
    c.send("yes")
    assert store.get_job(job["id"])["assigned_employee_ids"]==["richard"]


def test_note_only_leaves_tentative_assignment_and_draft_planning_intact(office):
    req,store,job=office
    store.update_job(job["id"], {"assigned_employee_ids":["richard"], "assignment_tentative":True,
                                 "scheduled_date":"2026-12-08","planned_employee_ids":["alfredo"]})
    c=Conversation(req)
    assert "Collect parts" in c.send("Add a crew note to tomorrow's Cushman Wakefield job: Collect parts")
    assert "Saved technician instructions" in c.send("yes")
    saved=store.get_job(job["id"])
    assert saved["assignment_tentative"] and saved["status"]==job["status"]
    assert saved["planned_employee_ids"]==["alfredo"] and saved["scheduled_date"]=="2026-12-08"
    assert not reminders.itineraries(req,DAY)


def test_note_only_change_reopens_only_affected_recipient(office,monkeypatch):
    req,_,_=office
    c=Conversation(req);c.send(TWO);c.send("yes")
    monkeypatch.setattr(reminders,"channel_ready",lambda *args:"")
    monkeypatch.setattr(reminders,"submit",lambda *args:"simulated")
    reminders.run(req,DAY,["email"],send=True)
    c.send("Add a crew note to tomorrow's Cushman Wakefield job: Richard should pick up closers")
    c.send("yes")
    result={r['employee']:r['status'] for r in reminders.run(req,DAY,["email"])['results']}
    assert result=={"Richard Ebert":"Ready","Alfredo Lemus":"Already submitted"}


@pytest.mark.parametrize("prompt", [
    "Schedule the Cushman Wakefield job #1226-18 tomorrow for Richard and Alfredo as their second job.",
    "Schedule job #1226-18 tomorrow for Richard and Alfredo second job.",
    TWO + " Crew note: Do not stop at the shop.",
])
def test_number_and_note_do_not_displace_crew(office,prompt):
    req,_,_=office
    reply=Conversation(req).send(prompt)
    assert all(word in reply for word in ("Cushman & Wakefield","Richard Ebert and Alfredo Lemus","confirm")), reply


def test_long_notes_are_actually_submitted_to_one_sms_recipient(monkeypatch):
    from twilio import rest
    sent = []
    def record(**kw):
        sent.append(kw)
        return SimpleNamespace(sid="SM" + str(len(sent)))
    monkeypatch.setattr(rest,"Client",lambda *a,**kw:SimpleNamespace(messages=SimpleNamespace(create=record)))
    for key in ("TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN", "PDS_TWILIO_NUMBER"):
        monkeypatch.setenv(key,"local-fixture")
    body="Office schedule\n"+" ".join("Instruction-"+str(i) for i in range(200))
    receipt=reminders.submit("sms","+16195550111",DAY,body)
    assert [part["body"] for part in sent] == reminders.sms_messages(body)
    assert len(sent)==len(receipt.split(","))>1
    assert {part["to"] for part in sent}=={"+16195550111"}
