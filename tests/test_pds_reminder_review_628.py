"""Regression cases for the shared To-Do and Weekly Dispatch review."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

from app.services import pds_crew_reminders as crew
from test_pds_quick_reminders_624 import office, BASE, DAY


def test_eight_prior_emails_one_eligible_text_and_an_updated_stop(office, monkeypatch):
    client, req, jobs, sent = office
    people = crew.contacts(req)
    ids = ["Richard", "Steven", "Erick", "Drew", "Alfredo", "Caleb", "Jason", "Aurelio"]
    for i, person in enumerate(ids):
        people[person] = dict(name=person, email=f"{person}@example.test", sms=f"+1619555010{i}")
    monkeypatch.setattr(crew, "contacts", lambda _: people)
    monkeypatch.setattr(crew, "channel_ready", lambda req, c, d:
                        "Text opt-in required" if c=="sms" and d!=people["Jason"]["sms"] else "")
    monkeypatch.setenv("PDS_TWILIO_NUMBER", "+16195550199")
    jobs[0].update(assigned_employee_ids=ids, crew_note="Meet at the shop")
    payload = dict(day=DAY, channels=["email", "sms"])
    client.post(BASE+"remind", json={**payload, "channels":["email"]}).raise_for_status()
    assert len(sent)==8
    preview = client.post(BASE+"reminder-preview", json=payload).json()
    assert preview["opt_in_number"]=="+16195550199"
    rows = preview["results"]
    assert all(r["submitted_at"].endswith("Z") for r in rows if r["status"]=="Already submitted")
    assert all(r["provider_reference"]=="test-receipt" and r["contact_label"]==people[r["person_id"]]["email"]
               for r in rows if r["status"]=="Already submitted")
    assert all(r["contact_label"]=="••• "+people[r["person_id"]]["sms"][-4:] for r in rows if r["channel"]=="sms")
    assert sum(r["status"]=="Already submitted" for r in rows)==8
    assert sum(r["status"]=="Text opt-in required" for r in rows)==7
    ready = [(r["person_id"], r["channel"]) for r in rows if r["status"]=="Ready"]
    assert ready==[("Jason","sms")]
    approved = {**payload, "fingerprint":preview["fingerprint"], "approved_deliveries":ready}
    with ThreadPoolExecutor(2) as pool:
        for response in pool.map(lambda _:client.post(BASE+"remind",json=approved),range(2)):
            response.raise_for_status()
    assert len(sent)==9 and sent[-1][:2]==("sms", people["Jason"]["sms"])
    assert "Meet at the shop" in sent[-1][3]
    assert all(r["status"]!="Ready" for r in client.post(BASE+"reminder-preview",json=payload).json()["results"])
    jobs[0]["technician_notes"]["Richard"]="Bring the closer."
    changed = client.post(BASE+"reminder-preview", json=payload).json()
    assert [(r["person_id"],r["channel"]) for r in changed["results"] if r["status"]=="Ready"]==[("Richard","email")]
    assert client.post(BASE+"remind",json=approved).status_code==409
    assert len(sent)==9


def test_preview_limits_the_send_if_another_run_changes_the_ledger(office):
    client, req, jobs, sent = office
    payload = dict(day=DAY, channels=["email"])
    client.post(BASE+"remind",json={**payload,"recipient_ids":["Drew"]}).raise_for_status()
    preview=client.post(BASE+"reminder-preview",json=payload).json()
    # A second office session sends Drew a changed schedule, then dispatch reverts the change.
    jobs[0]["crew_note"]="Different stop"
    client.post(BASE+"remind",json={**payload,"recipient_ids":["Drew"]}).raise_for_status()
    jobs[0]["crew_note"]="Use the east gate."
    result=client.post(BASE+"remind",json={**payload,"fingerprint":preview["fingerprint"],
                                           "approved_deliveries":[["Jason","email"]]}).json()
    assert {r["person_id"]:r["status"] for r in result["results"]}=={"Drew":"Outside reviewed send","Jason":"Submitted"}
    assert len(sent)==3


def test_missing_receipt_does_not_offer_another_send(office, monkeypatch):
    client, req, _, _ = office
    payload = dict(day=DAY, channels=["email"],recipient_ids=["Drew"])
    monkeypatch.setattr(crew,"submit",lambda *_:None)
    receipt=client.post(BASE+"remind",json=payload).json()["results"][0]
    assert receipt["status"]=="Check provider before resending"
    with closing(crew.database(req)) as db:
        assert db.execute("SELECT status FROM reminders").fetchone()[0]=="review"
    monkeypatch.setattr(crew,"submit",lambda *_: (_ for _ in ()).throw(AssertionError("duplicate attempt")))
    assert client.post(BASE+"remind",json=payload).json()["results"]==[receipt]


def test_moses_with_no_eligible_messages_finishes_without_asking_for_approval(office):
    client, req, _, sent = office
    client.post(BASE+"remind",json=dict(day=DAY,channels=["email"])).raise_for_status()
    task={"kind":"crew","fields":{"day":DAY,"channels":["email"]}}
    reply=crew.conversation(req,task,"Email the crew their schedule",False)
    assert task["finished"] and "Nothing ready to send" in reply and "confirm" not in reply
    assert len(sent)==2
