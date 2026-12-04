import json
from io import BytesIO
from zipfile import ZipFile

import pytest
from fastapi import HTTPException

from app.routers import pds_phone_intake as phone
from app.services import pds_business_mail as mail
from test_moses_office_662 import desk
from test_pds_business_mail_630 import office, turn, Conversation
from test_pds_conversation_615 import ctx
from test_pds_phone_and_chat_660 import calls


@pytest.mark.parametrize("kind", ["dispatch", "sales_lead"])
def test_rehearse_correct_confirm_and_retry(calls, kind):
    client, body, headers, store = calls
    url = "/pds-phone/practice-intake"
    body["args"]["kind"] = kind
    body["args"]["confirmed"] = False
    assert client.post(url, json=body, headers=headers).status_code == 422
    body["args"].update(confirmed=True, address="77 Corrected Way")
    assert client.post(url, json=body).status_code == 403
    for _ in range(2):
        res = client.post(url, json=body, headers=headers)
        assert res.status_code == 200, res.text
        result = res.json()
        assert result["practice"] and not result["saved"] and not result["appointment_confirmed"]
        assert result["readback"]["address"] == "77 Corrected Way" and "reference" not in result
    assert not any(j.get("created_by") == "pds-phone" for j in store.list_jobs())


@pytest.mark.parametrize("correction", [
    "Yeah, wait, send it to front@example.test instead",
    "Actually, send it to front@example.test",
    "Um, no, I meant send it to front@example.test instead.",
])
def test_spoken_recipient_correction_then_one_approval(office, correction):
    req, out = office
    c = Conversation(req)
    first = turn(c, "Draft an email to Sam Fox saying the entrance is ready.")
    revised = turn(c, correction)
    assert not out and revised.get("business_email_id") == first["business_email_id"]
    draft = mail.load(req, first["business_email_id"])
    assert draft["to"] == ["front@example.test"] and "entrance" in draft["body"]
    assert revised.get("task_decision")
    turn(c, "yes")
    assert len(out) == 1 and out[0]["to"] == ["front@example.test"]


def test_hold_then_review_without_cc(office):
    req, out = office
    c = Conversation(req)
    review = turn(c, "Email Sam Fox and CC Jason saying the parts are ready.")
    paused = turn(c, "Yeah, wait. Don't send it yet.")
    assert not paused.get("task_decision") and not out
    turn(c, "yes")
    assert not out
    revised = turn(c, "Actually, clear the CC")
    assert revised.get("task_decision")
    assert mail.load(req, review["business_email_id"])["cc"] == []
    turn(c, "yes")
    assert len(out) == 1 and not out[0].get("cc")


def test_staff_phone_report_access_and_trace(desk):
    req, _ = desk
    cal = req.app.state.calendar_store
    job = cal.create_job({"customer":"Fixture Only","date":"2026-12-07","created_by":"pds-phone","phone":"555-0100"})
    question = "What phone requests came in?"
    result = turn(Conversation(req), question)
    assert result["read_only"] and result["navigation"][0]["target"] == "receptionist"
    assert job["job_number"] in result["answer"] and "555-0100" not in result["answer"]
    for role in ("tech", "hybrid", "lead"):
        req.state.auth_role = role
        with pytest.raises(HTTPException) as denied:
            turn(Conversation(req), question)
        assert denied.value.status_code == 403


def test_office_starter_is_usable_and_schema_matches_provider(desk):
    req, _ = desk
    response = phone.starter(req)
    with ZipFile(BytesIO(response.body)) as kit:
        assert {"START-HERE.md","moses-prompt.txt","function-parameters.json"} <= set(kit.namelist())
        schema = json.loads(kit.read("function-parameters.json"))
        assert set(schema["required"]) == set(phone.Intake.model_fields)
        assert schema["properties"]["confirmed"]["type"] == "boolean"
        assert "/practice-intake" in kit.read("START-HERE.md").decode()
    req.state.auth_role = "tech"
    with pytest.raises(HTTPException):
        phone.starter(req)


def test_phone_links_only_confirmed_site_and_contact(desk, monkeypatch):
    req, customer = desk
    s = req.app.state
    s.address_store.create({"customer_id": customer["id"], "company_name":"Alexandria Properties",
                            "address":"9191 Town Center Drive, Suite 22"})
    monkeypatch.setenv("PDS_PHONE_AGENT_ID","agent_local")
    secret = "test-secret-" * 4
    monkeypatch.setenv("PDS_PHONE_INTAKE_SECRET", secret)
    body = phone.IntakeCall.model_validate({"call":{"call_id":"site-test","agent_id":"agent_local"},
        "args":{"kind":"dispatch","customer":"Alexandria Properties","address":"9191 Town Center Dr, Suite 22",
                "contact":"Dana Example","phone":"619-555-0199","job_notes":"Door will not close.","confirmed":True}})
    result = phone.intake(body,req,"Bearer "+secret)
    job = next(j for j in s.calendar_store.list_jobs() if j["job_number"]==result["reference"])
    assert job["customer_id"] == customer["id"] and job["address_id"] and job["contact_id"]
    assert job["phone"] == "619-555-0199" and "email" not in result and "address_id" not in result
    s.calendar_store.update_job(job["id"],{"job_notes":"Office clarified the issue"})
    assert phone.intake(body,req,"Bearer "+secret)["reference"] == result["reference"]
    body.call.call_id = "second-site-test"
    body.args.address = "9191 Town Center Dr"
    body.args.contact = "Unknown Caller"
    other = phone.intake(body,req,"Bearer "+secret)
    another = next(j for j in s.calendar_store.list_jobs() if j["job_number"]==other["reference"])
    assert not another.get("address_id") and not another.get("contact_id")
    assert another["address"] == "9191 Town Center Dr" and another["contact"] == "Unknown Caller"


@pytest.mark.parametrize(("query","title"), [
    ("Find a manual for the LCN 1461 CUSH","1461 CUSH arm installation"),
    ("Show me the installation manual for the Von Duprin 99 Rim","98/99 rim exit device"),
    ("Find the LCN 4040XP EDA instructions","4040XP EDA arm installation"),
])
def test_new_manual_lookup_is_model_specific(desk, query, title):
    from app.services import pds_technical_library as library
    req, _ = desk
    assert title in library.reference_reply(req,query)
