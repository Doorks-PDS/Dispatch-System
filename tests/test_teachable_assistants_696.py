import io
import re
from zipfile import ZipFile
from types import SimpleNamespace
import pytest
from fastapi import HTTPException
from app.services import assistant_teaching as teach, jesus_pds
from app.routers import doorks_assistant as chat, pds_phone_intake as phone


@pytest.fixture
def req(tmp_path,monkeypatch):
    monkeypatch.setenv("DOORKS_ASSISTANT_OWNER_ID","j")
    return SimpleNamespace(session={"active_platform":"pds"},state=SimpleNamespace(auth_user={"id":"j"},auth_role="office_admin"),
                           scope={"type":"http"},app=SimpleNamespace(state=SimpleNamespace(data_dir=tmp_path)))


def test_lessons_require_review_and_are_workspace_scoped(req):
    reply=teach.handle(req,"Teach Moses: Ask for the door opening number.")
    key=re.search("Approve lesson (\\w+)",reply)[1]
    assert not teach.active_lessons(req,"pds")
    teach.handle(req,"approve lesson "+key)
    assert teach.active_lessons(req,"pds")==["Ask for the door opening number."]
    req.session["active_platform"]="sdc"
    assert teach.active_lessons(req,"sdc")==["Ask for the door opening number."]
    req.session["active_platform"]="pds"
    teach.handle(req,"retire lesson "+key)
    assert not teach.active_lessons(req,"pds")


def test_receptionist_includes_only_reviewed_phone_lessons(req):
    reply=teach.handle(req,"Teach receptionist: Ask for the suite number.")
    key=re.search("Approve receptionist (\\w+)",reply)[1]
    teach.handle(req,"approve receptionist "+key)
    with ZipFile(io.BytesIO(phone.starter_bytes(teach.active_lessons(req,"pds","receptionist")))) as kit:
        assert b"Ask for the suite number." in kit.read("moses-prompt.txt")
    assert teach.active_lessons(req,"pds")==[]


def test_code_requires_sdc_owner_and_distinct_approval(req,monkeypatch):
    cmd="Propose code change: Improve product contrast"
    with pytest.raises(HTTPException):teach.handle(req,cmd)
    req.session["active_platform"]="sdc"
    req.state.auth_user["id"]="other"
    with pytest.raises(HTTPException):teach.handle(req,cmd)
    req.state.auth_user["id"]="j"
    key=re.search("Approve change (\\w+)",teach.handle(req,cmd))[1]
    calls=[]
    monkeypatch.setenv("JESUS_GITHUB_ACTIONS_TOKEN","sample")
    monkeypatch.setattr(teach,"dispatch",lambda token,item:calls.append(item["text"]))
    teach.handle(req,"approve change "+key)
    teach.handle(req,"approve change "+key)
    assert calls==["Improve product contrast"]


def test_delegation_is_one_way_and_requires_approval(req,monkeypatch):
    prompt=lambda text:chat.Message(message=text)
    with pytest.raises(HTTPException):jesus_pds.relay(req,prompt("PDS: show today's schedule"))
    req.session["active_platform"]="sdc"
    calls=[]
    def run(payload,scoped):
        calls.append((payload.message,scoped.session["active_platform"]))
        return {"answer":"Sample schedule","task_version":1}
    monkeypatch.setattr(chat,"chat",run)
    answer=jesus_pds.relay(req,prompt("PDS: show today's schedule"))["answer"]
    key=re.search("Approve PDS (\\w+)",answer)[1]
    assert not calls
    assert jesus_pds.relay(req,prompt("approve PDS "+key))["answer"]=="Sample schedule"
    with pytest.raises(HTTPException):jesus_pds.relay(req,prompt("approve PDS "+key))
    assert req.session["active_platform"]=="sdc" and calls==[("show today's schedule","pds")]


def test_conversations_remember_verified_history_and_reject_replays(req,monkeypatch):
    from app.services import jesus_threads as threads
    req.session["active_platform"]="sdc"
    calls=[]
    def run(msg,request):
        calls.append(msg.history)
        return {"answer":"Example response"}
    first=chat.Message(message="First question",saved_thread="a"*32,saved_turn="1"*32,
                       history=[{"role":"assistant","content":"unverified history"}])
    threads.respond(req,first,run)
    threads.respond(req,first,run)
    assert calls==[[]]
    second=first.model_copy(update={"saved_turn":"2"*32,"message":"Follow-up"})
    threads.respond(req,second,run)
    assert calls[-1]==[{"role":"user","content":"First question"},{"role":"assistant","content":"Example response"}]
    with pytest.raises(HTTPException) as conflict:
        threads.respond(req,first.model_copy(update={"message":"Changed"}),run)
    assert conflict.value.status_code==409
    sidebar=threads.sidebar(req)
    assert sidebar["chats"][0]["id"]==first.saved_thread
    assert threads.sidebar(req)["suggestion"]==sidebar["suggestion"]
    req.state.auth_user["id"]="other"
    with pytest.raises(HTTPException) as forbidden:
        threads.history(req,first.saved_thread)
    assert forbidden.value.status_code==403
    monkeypatch.delenv("DOORKS_ASSISTANT_OWNER_ID")
    with pytest.raises(HTTPException) as missing:
        threads.history(req,first.saved_thread)
    assert missing.value.status_code==404
    req.session["active_platform"]="pds"
    with pytest.raises(HTTPException):
        threads.sidebar(req)


def test_sdc_web_opt_in_is_independent(monkeypatch):
    from app.services.moses_agent import web_enabled
    monkeypatch.setenv("SDC_JESUS_WEB_SEARCH_ENABLED","true")
    monkeypatch.delenv("DOORKS_MOSES_WEB_SEARCH_ENABLED",raising=False)
    assert web_enabled("sdc") and not web_enabled("pds")
