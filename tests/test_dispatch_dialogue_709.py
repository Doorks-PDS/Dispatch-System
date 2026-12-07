from datetime import date
from uuid import uuid4
from unittest.mock import Mock
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.routers import doorks_assistant as chat
from app.routers.calendar import remove_attachment
from app.services import assistant_dialogue as dialogue, pds_service_history as history
from app.services.pds_spoken_reference import job_number, street_key
from test_pds_conversation_615 import ctx, Conversation


@pytest.mark.parametrize("spoken",["11 26-77.", "job number eleven twenty-six dash seventy seven",
    "eleven twenty six dash seven seven", "ticket #1126–77", "one one two six dash seven seven"])
def test_completion_number_in_context(ctx, spoken):
    request,job=ctx
    c=Conversation(request)
    assert "Which visit" in c.send("I need to do my completion form.")
    result=c.send(spoken)
    assert "Which visit" not in result and "Which ticket" not in result
    assert job_number(spoken)=="1126-77"
    assert "Example" in result or "door" in result.lower()


def test_duplicate_customer_and_dictated_street(ctx):
    r,other=ctx
    store=r.app.state.calendar_store
    for house in ("10935", "10399"):
        store.create_job(dict(kind="dispatch",date="2026-11-29",customer="Example Management",address=house+" Example Way"))
    text="Example Management, one zero nine three five Example Way is the address."
    assert street_key(text)=="10935 example way"
    from app.services.pds_conversation_tasks import find_job
    task={"kind":"form"}
    job,question=find_job(r,task,text,other["id"])
    assert job["address"]=="10935 Example Way" and not question
    job,question=find_job(r,{"kind":"form"},"Example Management, 10001 Example Way","")
    assert not job and "10001" in question


def test_invoice_side_question_selection(ctx):
    r,job=ctx
    store=r.app.state.calendar_store
    store.update_job(job['id'],{"status":"Complete"})
    c=Conversation(r)
    assert "customer" in c.send("Create an invoice.")
    result=chat.chat(c.payload("What are the jobs that have the status complete? Let me choose from there."),r)
    assert result['ticket_view']['cards'][0]['id']==job['id']
    c.version=result['task_version']
    answer=c.send('Option 1')
    assert 'Which customer' not in answer and 'Which visit' not in answer
    assert store.get_job(job['id']).get('invoice_number') in (None,'')


def test_followup_reloads_visible_ticket(ctx):
    r,job=ctx
    store=r.app.state.calendar_store
    store.update_job(job["id"],{"customer":"Temika Test Group","status":"Parts on Order"})
    # Use a synthetic prior row, then change its status.
    previous=[{"role":"assistant","content":"#1126-77 Temika Test Group: Scheduled"}]
    data=dialogue.from_recent_tickets(r,"What's going on with the Tamika Test Group?",previous)
    assert data['matches'][0]['id']==job['id'] and 'Parts on Order' in data['answer']
    r.state.auth_role='tech';r.state.auth_user={'id':'unrelated'}
    with pytest.raises(HTTPException) as denied:
        dialogue.from_recent_tickets(r,"What's going on with the Tamika Test Group?",previous)
    assert denied.value.status_code==403


def test_team_tasks_use_the_paperwork_queue(ctx,monkeypatch):
    r,_=ctx
    from app.routers import pds_personal_paperwork
    from app.services.pds_office_review import answer
    monkeypatch.setattr(pds_personal_paperwork,"team",lambda r:dict(date="2026-12-01",groups=[
        dict(name="Taylor",tasks=[{"kind":"timecard"},{"kind":"task"}])],shared=[{}]))
    result=answer(r,"What is on the to-do list for all the employees?",None)
    assert "Taylor" in result["answer"] and "timecard" in result["answer"] and "Shared" in result["answer"]


def test_site_history_week_and_name(ctx,monkeypatch):
    r,_=ctx
    monkeypatch.setattr(history,"office_today",lambda:date(2026,12,7))
    for day in ["2026-11-25","2026-12-02","2026-12-07"]:
        r.app.state.calendar_store.create_job(dict(kind="dispatch",date=day,customer="Royal Property Management QA",address="120 Test Way"))
    words="What happened at Royal Properties from last week?"
    assert history.kind(words)=="service_history"
    result,_=history.lookup(r,words,None)
    assert "Dec 02" in result["answer"] and "Nov 25" not in result["answer"] and "Dec 07" not in result["answer"]


def test_delete_exact_file_and_wrong_ticket(ctx):
    r,job=ctx
    store=r.app.state.calendar_store
    old,new=store.add_job_attachments(job['id'],[('camera.jpg',b'one'),('camera.jpg',b'two')])
    other=store.create_job(dict(kind="dispatch",date="2026-12-02",customer="Other Test"))
    from uuid import UUID
    with pytest.raises(HTTPException) as denied:
        remove_attachment(r,other["id"],UUID(old["attachment_id"]),None,None)
    assert denied.value.status_code==404
    assert remove_attachment(r,job['id'],UUID(old["attachment_id"]),None,None)["ok"]
    assert [f["attachment_id"] for f in store.get_job(job["id"])["attachments"]]==[new["attachment_id"]]
    from pathlib import Path
    assert not Path(old["path"]).exists() and Path(new["path"]).read_bytes()==b'two'
    with pytest.raises(HTTPException):
        remove_attachment(r,job['id'],UUID(old["attachment_id"]),None,None)


@pytest.mark.parametrize('platform',['pds','sdc'])
def test_dialogue_public_search_and_sources(ctx,monkeypatch,platform):
    import openai
    r,_=ctx
    r.session["active_platform"]=platform
    assert dialogue.social_reply(r,"Hey, how are you doing?",platform)
    assert "unavailable" in dialogue.public_search(r,"Search the web for public clock standards",platform)["answer"]
    monkeypatch.setenv('OPENAI_API_KEY','fixture')
    monkeypatch.setenv('DOORKS_MOSES_WEB_SEARCH_ENABLED','true')
    client=Mock()
    cite=SimpleNamespace(type="url_citation",title="Clock",url="https://example.org/clock")
    client.responses.create.return_value=SimpleNamespace(output=[SimpleNamespace(type="web_search_call",status="completed"),
        SimpleNamespace(type="message",content=[SimpleNamespace(type="output_text",text="Fixture answer",annotations=[cite])])])
    monkeypatch.setattr(openai,"OpenAI",lambda **_:client)
    result=dialogue.public_search(r,"Search the web for public clock standards",platform)
    assert result['research_sources'][0]['url']==cite.url and client.responses.create.call_args.kwargs['input']=="public clock standards"
    private=dialogue.public_search(r,"Google job number 1126-77",platform)
    assert private['internal_lookup']
    if platform=='pds':
        assert private['matches'][0]['job_number']=='1126-77'
    else:
        assert not private.get('matches')
    assert client.responses.create.call_count==1


@pytest.mark.parametrize("greeting",["Hey", "Hello Atlas!", "How are you doing today?", "Good morning!"])
def test_studio_multi_turn_replay(ctx,monkeypatch,greeting):
    from app.routers.doorks_assistant import saved_chat,Message
    r,_=ctx
    monkeypatch.setenv("DOORKS_ASSISTANT_OWNER_ID",r.state.auth_user["id"])
    r.scope={"type":"http","app":r.app}
    r.session['active_platform']='sdc'
    thread=uuid4().hex
    def turn(text):
        payload=Message(message=text,saved_thread=thread,saved_turn=uuid4().hex)
        result=saved_chat(payload,r)
        assert saved_chat(payload,r)['answer']==result['answer']
        return result
    assert turn(greeting)['answer']
    assert "unavailable" in turn("Research online: public clock standards")['answer']
    result=turn("Can you create a research notebook form?")
    assert result.get("studio_form",{}).get("fields"),result


def test_old_camera_duplicates_and_completion_scope(ctx):
    import json
    from pathlib import Path
    r,job=ctx
    store=r.app.state.calendar_store
    (file,)=store.add_job_attachments(job['id'],[('camera.jpg',b'original')])
    data=json.loads(store.path.read_text())
    row=next(j for j in data['jobs'] if j['id']==job['id'])
    row['attachments']=[{k:v for k,v in file.items() if k!='attachment_id'} for _ in range(2)]
    store._save(data)
    first,second=store.get_job(job['id'])['attachments']
    form=store.add_completion_form(job['id'],{'date':'2026-12-07','tech_notes':'Test work','technician_name':'QA Tech','door_type':'Other','time_in':'08:00','time_out':'09:00','parts_used':'None','additional_recommendations':'None'})
    (photo,)=store.add_completion_attachments(job['id'],form['id'],[('camera.jpg',b'visit')])
    assert first['attachment_id']!=second['attachment_id']
    store.remove_attachment(job['id'],first['attachment_id'],can_edit=lambda j:True)
    assert Path(file['path']).read_bytes()==b'original'
    store.remove_attachment(job['id'],photo['attachment_id'],form['id'],can_edit=lambda j:True)
    assert not Path(photo['path']).exists() and Path(file['path']).is_file()
    assert len(store.get_job(job['id'])['completion_forms'])==1
