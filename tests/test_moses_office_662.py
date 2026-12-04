"""Office transcripts through the chat entry point and disposable PDS stores."""
from datetime import date
import json

import pytest

from app.routers import doorks_assistant as chat, pds_phone_intake
from app.services import moses_schedule_lookup as schedule
from app.services.address_store import AddressStore
from app.services.crm_store import CRMStore
from test_pds_conversation_615 import ctx, Conversation


class Dialog(Conversation):
    def turn(self, text, edits=None):
        payload = self.payload(text)
        if edits:
            payload.task_context.draft_edits = edits
        reply = chat.chat(payload, self.r)
        self.version = reply.get("task_version", self.version)
        print(text, "→", reply["answer"])
        return reply


@pytest.fixture
def desk(ctx, tmp_path, monkeypatch):
    req, _ = ctx
    state = req.app.state
    monkeypatch.setenv("DOORKS_MOSES_PDS_PART_ACTIONS_ENABLED","true")
    state.crm_store = CRMStore(tmp_path)
    state.address_store = AddressStore(tmp_path)
    company = state.crm_store.create_customer({"company_name":"Alexandria Properties"})
    state.address_store.create({"address":"9191 Town Center Drive, San Diego, CA","customer_id":company["id"],"company_name":company["company_name"]})
    state.crm_store.create_contact({"customer_id":company["id"],"name":"Dana Example","email":"dana@example.test","cell_phone":"619-555-0142"})
    other = state.crm_store.create_customer({"company_name":"Another Company"})
    state.crm_store.create_contact({"customer_id":other["id"],"name":"Outside Person","email":"other@example.test"})
    monkeypatch.setattr(schedule, "office_today", lambda:date(2026,12,3))
    return req, company


@pytest.mark.parametrize("question",[
    "The new job for Alexandria Properties address is 9191 Town Center Drive, San Diego, California, and they have the main entrance doors having issues.",
    "Create a new job for the customer Alexandria Properties at the address 9191 Town Center Drive. Their main entrance door will not lock."])
def test_linked_draft_and_saved_job(desk, question):
    req, customer = desk
    thread = Dialog(req)
    result = thread.turn(question)
    form = result["field_draft"]
    assert form["linked_customer"] and form["values"]["contact"]=="Dana Example"
    assert form["values"]["address"]=="9191 Town Center Drive, San Diego, CA"
    assert "entrance" in form["values"]["job_notes"] and "Outside Person" not in str(form)
    assert not any(row.get("customer_id")==customer["id"] for row in req.app.state.calendar_store.list_jobs())
    saved=thread.turn("yes confirm")
    assert saved["navigation"][0]["target"]=="job"
    job=req.app.state.calendar_store.get_job(saved["navigation"][0]["job_id"])
    assert job["customer_id"]==customer["id"] and job["address_id"] and job["contact_id"]
    assert job["email"]=="dana@example.test"


def test_multiple_contacts_require_choice(desk):
    req, company=desk
    req.app.state.crm_store.create_contact({"customer_id":company["id"],"name":"Second Person","phone_number":"619-555-1234"})
    dialog=Dialog(req)
    form=dialog.turn("Create a new job for Alexandria Properties at 9191 Town Center Drive. The entrance jams.")["field_draft"]
    assert set(form["choices"]["contact"])=={"Dana Example","Second Person"}
    assert not form["values"]["contact"]
    review=dialog.turn("Review my changes",{"contact":"Second Person"})["field_draft"]
    assert review["values"]["phone"]=="619-555-1234"
    dialog.turn("cancel this task")
    assert len(req.app.state.calendar_store.list_jobs())==1


@pytest.mark.parametrize("which",["move","uncertain","generic"])
def test_moves_use_the_listed_visits(desk,which):
    req,_=desk
    store=req.app.state.calendar_store
    for name in ["Lloyd Pest Control","Futuristics Machine"]:
        j=store.create_job({"customer":name,"date":"2026-12-07"})
        store.update_job(j["id"],{"assigned_employee_ids":["d"]})
    thread=Dialog(req)
    if which=="move":
        review=thread.turn("Move this futuristic job on Monday, December 7 to Tuesday, December 8")
        assert "task_decision" in review and "Futuristics Machine" in review["answer"]
        thread.turn("yes confirm")
        assert store.get_job(j["id"])["date"]=="2026-12-08" and store.get_job(j["id"])["assigned_employee_ids"]==["d"]
    elif which=="uncertain":
        reply=thread.turn("Moved to Lloyd Pass job tents on December 7 Monday to this Friday")
        assert "Lloyd Pest Control" in reply["answer"] and "schedule_card" not in reply and not reply.get("task_decision")
    else:
        thread.turn("move job to new date")
        reply=thread.turn("Monday the 7th")
        assert "Futuristics Machine" in reply["answer"] and "Lloyd Pest Control" in reply["answer"]


@pytest.mark.parametrize("text",["add description to 311s in part list","need to edit the 311s overhead concealed part"])
def test_catalog_write_uses_confirm(desk,text):
    req,_=desk
    path=req.app.state.data_dir/"parts_catalog.json"
    rows={"items":[{"id":"311","manufacturer":"International Door Controls","part_number":"311S","description":"Overhead concealed closer","item_type":"part"}]}
    path.write_text(json.dumps(rows))
    thread=Dialog(req)
    first=thread.turn(text)
    assert "311S" in first["answer"] and "Which dispatch ticket" not in first["answer"]
    reply=thread.turn("single acting")
    assert reply.get("task_decision") and "single acting" not in path.read_text()
    thread.turn("yes confirm")
    assert "single acting" in json.loads(path.read_text())["items"][0]["description"]


def test_standalone_exit_device_repair(desk):
    req,company=desk
    thread=Dialog(req)
    thread.turn("Create an estimate I have change your properties to furnish and install 8600 and Missouri exit device Mosesson send message")
    thread.turn("no job ticket nosy send message Send message")
    result=thread.turn("Alexandria properties")
    assert "manufacturer and model" in result["answer"] and "standalone_estimate" not in result
    result=thread.turn("Adams Rite 8600 exit device")
    assert result["estimate_review"]["customer_id"]==company["id"]
    assert "Adams Rite 8600" in result["answer"]
    assert all(w not in result["answer"].casefold() for w in ("missouri","send message","<door location"))


def test_receptionist_counts_only_phone_intake_and_checks_employee_role(desk,monkeypatch):
    from fastapi import HTTPException
    req,_=desk
    monkeypatch.delenv("PDS_PHONE_INTAKE_SECRET",raising=False)
    before=pds_phone_intake.office_status(req)
    assert not before["configured"] and before["received"]==0
    req.app.state.calendar_store.create_job({"customer":"Caller","date":"2026-12-07","created_by":"pds-phone","email":"private@example.test"})
    status=pds_phone_intake.office_status(req)
    assert status["received"]==1 and status["recent"][0]["customer"]=="Caller"
    assert "private@example.test" not in str(status)
    req.state.auth_role="tech"
    with pytest.raises(HTTPException) as blocked:
        pds_phone_intake.office_status(req)
    assert blocked.value.status_code==403


def test_eforce_sources_are_searchable_with_model_links(desk):
    from app.services import pds_technical_library as library
    docs,links=library._seed(desk[0])
    matches=[d for d in docs.values() if d["manufacturer"]=="Adams Rite" and "eforce" in d["title"].lower()]
    assert len(matches)>=2
    response=library.reference_reply(desk[0],"Find the Adams Rite e-force manuals")
    assert "eForce 150 Keyless Entry installation" in response and "3090-150 Keyless Entry product sheet" in response
    for doc in matches:
        assert doc["document_type"] in library.DOCUMENT_TYPES
        assert any(link["document_id"]==doc["id"] for link in links)


def test_directory_choices_follow_the_selected_account(desk):
    from fastapi import HTTPException
    req,company=desk
    req.app.state.crm_store.create_contact({"customer_id":company["id"],"name":"Second Example"})
    result=chat.intake_directory(req,"Alexandria Properties","Dana Example")
    assert result["linked"] and result["values"]["phone"]=="619-555-0142"
    assert "Outside Person" not in result["choices"]["contact"]
    other=chat.intake_directory(req,"Another Company","Dana Example")
    assert not other["values"]["email"] and not other["values"]["phone"]
    req.session["active_platform"]="sdc"
    with pytest.raises(HTTPException) as blocked:
        chat.intake_directory(req,"Alexandria Properties")
    assert blocked.value.status_code==403


@pytest.mark.parametrize('spoken', [
    "Move the foresight sports job number 1126–44 to today's date Mozza send message",
    "Move the four Saint sports job number 1126–44 Today's date",
])
def test_spoken_number_reschedule_then_cancel(desk, spoken):
    req,_ = desk
    store=req.app.state.calendar_store
    job=store.create_job({'customer':'Foresight Sports','job_number':'1126-44','date':'2026-11-11'})
    thread=Dialog(req)
    review=thread.turn(spoken)
    assert review.get('task_decision') and 'Foresight Sports' in review['answer']
    assert '2026-11-11' in review['answer']
    thread.turn('Cancel this task')
    assert store.get_job(job['id'])['date']=='2026-11-11'


def test_spoken_move_retains_number_on_numeric_day(desk):
    req,_=desk
    thread=Dialog(req)
    thread.turn("Move the foresight sports job number 1126–442 to today's date Mozza send message")
    reply=thread.turn("11/11/26")
    assert '1126-442' in reply['answer'] and '2026-11-11' in reply['answer']
    reply=thread.turn("no its on 11/11/26 and I want to move it to today's date")
    assert '1126-442' in reply['answer'] and '2026-11-11' in reply['answer']


def test_weekend_sales_lead_move_resolves_both_dates_and_kind(desk):
    req,_=desk
    store=req.app.state.calendar_store
    sales=store.create_job(dict(customer='Lilac Foods',kind='sales_lead',date='2026-12-12'))
    dispatch=store.create_job(dict(customer='Lilac Foods',kind='dispatch',date='2026-12-12'))
    thread=Dialog(req)
    answer=thread.turn("Move the Lilac Foods sales lead that's on Saturday the 12th to Sunday the 13th.")
    assert answer.get('task_decision') and '2026-12-12 → 2026-12-13' in answer['answer']
    assert sales['job_number'] in answer['answer']
    thread.turn('Yes.')
    assert store.get_job(sales['id'])['date']=='2026-12-13'
    assert store.get_job(dispatch['id'])['date']=='2026-12-12'


@pytest.mark.parametrize('count',[1,2])
def test_yes_after_customer_suggestion(desk,count):
    req,_=desk
    store=req.app.state.calendar_store
    jobs=[store.create_job(dict(customer=f'Lilac Foods {n}',kind='sales_lead',date='2026-12-12')) for n in range(count)]
    thread=Dialog(req)
    thread.turn('Move the Lilac mystery sales lead to Sunday the 13th.')
    question=thread.turn("It’s currently on Saturday, December 12th.")
    assert not question.get('task_decision') and 'Lilac Foods' in question['answer']
    reply=thread.turn('Yes.')
    if count==1:
        assert reply.get('task_decision') and '2026-12-12 → 2026-12-13' in reply['answer']
    else:
        assert not reply.get('task_decision') and '2.' in reply['answer']
    thread.turn('cancel this task')
    assert all(store.get_job(j['id'])['date']=='2026-12-12' for j in jobs)


@pytest.mark.parametrize('today,text,expected', [
    (date(2026,12,4),'Saturday the 12th','2026-12-12'),
    (date(2026,12,28),'Friday the 1st','2027-01-01'),
    (date(2026,12,4),'Friday the 12th',''),
    (date(2026,12,4),'Sunday the 32nd',''),
])
def test_weekday_ordinal_resolution(monkeypatch,today,text,expected):
    from app.services.moses_visit_moves import parse_day
    monkeypatch.setattr(schedule,'office_today',lambda:today)
    assert parse_day(text,'destination')==expected
