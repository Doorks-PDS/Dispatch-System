from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.services import assistant_memory as memory, assistant_teaching as teaching, assistant_switch as switch
from app.routers.doorks_assistant import Message
from test_jesus_studio_697 import req


def test_approved_moses_lesson_follows_jesus_and_retirement(req):
    teaching.handle(req,"Teach Moses: Keep the corrected visit order.")
    cmd=req.state.assistant_review["approve"]
    assert not teaching.active_lessons(req,"sdc")
    teaching.handle(req,cmd)
    assert teaching.active_lessons(req,"sdc")==["Keep the corrected visit order."]
    teaching.handle(req,"Teach Jesus: Track software test receipts.")
    teaching.handle(req,req.state.assistant_review["approve"])
    req.session["active_platform"]="pds"
    assert teaching.active_lessons(req,"pds")==["Keep the corrected visit order."]
    teaching.handle(req,cmd.replace("Shared Approve","Retire"))
    req.session["active_platform"]="sdc"
    assert teaching.active_lessons(req,"sdc")==["Track software test receipts."]


def test_bins_and_scope(req):
    req.session["active_platform"]="pds"
    note=memory.save(req,"Dispatch handoffs","Late corrections","Use the last confirmed date.","")
    req.session["active_platform"]="sdc"
    assert memory.recall(req,"Dispatch handoffs")[0]["revision"]==note["revision"]
    memory.save(req,"Client research","First trial","Replay five cases.","")
    req.session["active_platform"]="pds"
    assert "Client research" not in memory.catalog(req)
    with pytest.raises(HTTPException):
        memory.save(req,"Dispatch handoffs","Late corrections","overwrite","")
    req.state.auth_role="lead"
    with pytest.raises(HTTPException):
        memory.save(req,"Shared","A","x","")


def test_switch_separate_history_and_authority(req):
    req.session["active_platform"]="pds"
    before=req.session.copy()
    origin="a"*32
    r=switch.respond(req,"Jesus",origin,"Show research pins","b"*32)
    assert r["workspace"]=="sdc" and req.session==before
    assert switch.history(req,"Jesus",origin)["turns"][0]["question"]=="Show research pins"
    assert not switch.history(req,"Moses",origin)["turns"]
    assert switch.respond(req,"Jesus",origin,"Show research pins","b"*32)["answer"]==r["answer"]
    with pytest.raises(HTTPException):
        switch.respond(req,"Jesus",origin,"different","b"*32)
    req.session["active_platform"]="sdc"
    assert switch.respond(req,"Moses",origin,"Show conversation bins","b"*32)["workspace"]=="pds"
    req.state.auth_user={"id":"other"}
    with pytest.raises(HTTPException):switch.history(req,"Jesus",origin)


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


def test_recall_upward_only(req):
    from app.services.jesus_threads import root
    import json
    folder=root(req);folder.mkdir(parents=True,exist_ok=True)
    (folder/("c"*32+".json")).write_text(json.dumps({"turns":[{"question":"Discuss Indigo client software","answer":"Design a quote editor"}]}))
    req.session["active_platform"]="pds"
    msg=Message(message="Discuss Redwood site",task_context={"thread":"a"*32,"turn":"b"*32})
    memory.remember_office_turn(req,msg,{"answer":"Verify the opening."})
    assert not memory.search_chats(req,"Indigo")
    req.session["active_platform"]="sdc"
    assert memory.search_chats(req,"Indigo")[0]["assistant"]=="Jesus"
    assert memory.search_chats(req,"Redwood")[0]["assistant"]=="Moses"
