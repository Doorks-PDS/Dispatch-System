from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.services import assistant_memory as memory, assistant_teaching as teaching, assistant_switch as switch
from app.routers.doorks_assistant import Message
from test_jesus_studio_697 import req


def test_lessons_remain_with_the_business_that_approved_them(req):
    assert "Open PDS" in teaching.handle(req,"Teach Moses: Keep the corrected visit order.")
    req.session["active_platform"]="pds"
    teaching.handle(req,"Teach Moses: Keep the corrected visit order.")
    cmd=req.state.assistant_review["approve"]
    teaching.handle(req,cmd)
    assert teaching.active_lessons(req,"pds")==["Keep the corrected visit order."]
    req.session["active_platform"]="sdc"
    assert not teaching.active_lessons(req,"sdc")
    assert "Open PDS" in teaching.handle(req,"Shared "+cmd)
    teaching.handle(req,"Teach Atlas: Track software test receipts.")
    teaching.handle(req,req.state.assistant_review["approve"])
    assert teaching.active_lessons(req,"sdc")==["Track software test receipts."]
    req.session["active_platform"]="pds"
    teaching.handle(req,cmd.replace("Approve","Retire"))
    assert not teaching.active_lessons(req,"pds")


def test_bins_and_scope(req):
    req.session["active_platform"]="pds"
    memory.save(req,"Dispatch handoffs","Late corrections","Use the last confirmed date.","")
    req.session["active_platform"]="sdc"
    assert "Dispatch handoffs" not in memory.catalog(req)
    memory.save(req,"Client research","First trial","Replay five cases.","")
    req.session["active_platform"]="pds"
    assert "Client research" not in memory.catalog(req)
    with pytest.raises(HTTPException):
        memory.save(req,"Dispatch handoffs","Late corrections","overwrite","")
    req.state.auth_role="lead"
    with pytest.raises(HTTPException):
        memory.save(req,"Shared","A","x","")


def test_switch_requires_real_workspace_and_keeps_history(req):
    origin="a"*32
    req.session["active_platform"]="pds"
    with pytest.raises(HTTPException) as denied:
        switch.respond(req,"Atlas",origin,"Show research pins","b"*32)
    assert denied.value.status_code==403
    assert not switch.history(req,"Moses",origin)["turns"]
    req.session["active_platform"]="sdc"
    r=switch.respond(req,"Atlas",origin,"Show research pins","b"*32)
    assert r["workspace"]=="sdc"
    assert switch.history(req,"Atlas",origin)["turns"][0]["question"]=="Show research pins"
    assert switch.respond(req,"Atlas",origin,"Show research pins","b"*32)["answer"]==r["answer"]
    with pytest.raises(HTTPException):
        switch.respond(req,"Atlas",origin,"different","b"*32)
    with pytest.raises(HTTPException):
        switch.respond(req,"Moses",origin,"Show conversation bins","b"*32)
    req.state.auth_user={"id":"other"}
    with pytest.raises(HTTPException):switch.history(req,"Atlas",origin)


def test_style_feedback_dedup_and_reverses(req):
    req.session["active_platform"]="pds"
    memory.note_feedback(req,"brief","1");memory.note_feedback(req,"brief","1")
    assert not memory.preference(req)
    memory.note_feedback(req,"brief","2")
    req.session["active_platform"]="sdc"
    assert "brief" in memory.preference(req)
    memory.note_feedback(req,"detailed","3");memory.note_feedback(req,"detailed","4")
    assert "detailed" in memory.preference(req)
    req.session["active_platform"]="pds"
    assert "brief" in memory.preference(req)


def test_long_turn_includes_final_change():
    text="Some background. "*1100+"Actually use the Monday visit."
    assert Message(message=text).message.endswith("Monday visit.")


def test_recall_only_within_the_current_business(req):
    from app.services.jesus_threads import root
    import json
    folder=root(req);folder.mkdir(parents=True,exist_ok=True)
    (folder/("c"*32+".json")).write_text(json.dumps({"turns":[{"question":"Discuss Indigo client software","answer":"Design a quote editor"}]}))
    req.session["active_platform"]="pds"
    msg=Message(message="Discuss Redwood site",task_context={"thread":"a"*32,"turn":"b"*32})
    memory.remember_office_turn(req,msg,{"answer":"Verify the opening."})
    assert not memory.search_chats(req,"Indigo")
    req.session["active_platform"]="sdc"
    assert memory.search_chats(req,"Indigo")[0]["assistant"]=="Atlas"
    assert not memory.search_chats(req,"Redwood")

def test_archive_keeps_old_delegations_out_of_new_atlas_context(req):
    import json
    from app.services import jesus_threads as chats
    thread="e"*32
    old={"id":"1"*32,"question":"Approve PDS 0123456789ab","answer":"Confidential fixture ticket in PDS"}
    folder=chats.root(req);folder.mkdir(parents=True,exist_ok=True)
    (folder/(thread+".json")).write_text(json.dumps({"id":thread,"title":"Earlier discussion","turns":[old],"updated":""}))
    assert chats.history(req,thread)["turns"]==[old]
    assert not memory.search_chats(req,"Confidential")
    seen=[]
    chats.respond(req,Message(message="How are you?",saved_thread=thread,saved_turn="b"*32),lambda msg,r:seen.append(msg.history) or {"answer":"Hello"})
    assert seen==[[]]


def test_model_setting_can_be_changed_for_just_the_studio(monkeypatch):
    from app.services.atlas_settings import chat_model
    monkeypatch.setenv("DOORKS_MOSES_MODEL","office-model")
    monkeypatch.setenv("ATLAS_CHAT_MODEL","studio-model")
    assert chat_model("sdc")=="studio-model" and chat_model("pds")=="office-model"
    monkeypatch.delenv("ATLAS_CHAT_MODEL")
    assert chat_model("sdc")=="office-model"
