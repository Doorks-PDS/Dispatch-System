import json
from unittest.mock import Mock
import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from app.routers import doorks_assistant as router
from app.services import assistant_center as center, assistant_knowledge as graph
from app.services import assistant_links as links, assistant_memory as memory, jesus_radar as radar
from test_field_studio_698 import req

RELEASE = "Research library / Discovery / Track a release"
IMPORT = "Research library / Engineering / Import preview and recovery"
RECEIVE = "PDS operations / Purchasing / Partial shipment"
QUEUE = "PDS operations / Dispatch / Parts readiness"


def test_curated_references_resolve_in_both_directions(req):
    nodes=graph.outline("sdc")
    cards=links.library()["cards"]
    assert len(cards)>=25
    net=links.network("sdc",[])
    for path,card in cards.items():
        assert path in nodes and len(card["links"])>=2
        assert card["evidence"] and card["test"] and card["guidance"] and card["question"]
        if path.startswith("Research library"):
            assert links.card_reference(path)["source"].startswith("https://")
        for edge in card["links"]:
            assert edge["path"] in nodes and net[edge["path"]][path]
    route=center.route(req,"sdc",RELEASE,IMPORT)
    assert len(route["steps"])==2 and route["steps"][-1]["path"]==IMPORT
    req.session["active_platform"]="pds"
    assert QUEUE in center.browse(req,"pds",RECEIVE)["related"]
    assert RELEASE not in json.dumps(center.browse(req,"pds",RECEIVE))
    with pytest.raises(HTTPException):center.route(req,"pds",RECEIVE,RELEASE)


def test_real_chat_references_and_workspace_boundaries(req):
    result=router.saved_chat(router.Message(message="Search the bins for Datasette alpha catalog import preview"),req)
    assert "github.com/simonw/datasette/releases" in result["answer"]
    assert "Connected through" in result["answer"] and result["conversation_bins"]
    req.session["active_platform"]="pds"
    reply=router.saved_chat(router.Message(message="Search the bins for partial shipment outstanding PO"),req)
    assert "Research library" not in json.dumps(reply) and "Connected through" in reply["answer"]
    assert "receiv" in reply["answer"].lower()


def test_natural_note_keeps_connections_and_source(req,monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY",raising=False)
    req.session["active_platform"]="pds"
    draft=center.organize(req,"pds",center.Idea(path=QUEUE,words="If just one closer arrives, keep the second opening waiting on its PO."))
    assert draft["related"] and "second opening" in draft["guidance"]
    newpath="PDS operations / Office notes / Partial arrival"
    url="https://example.org/fixture/receiving"
    note=center.Note(path=newpath,title="Verify the second opening",guidance=draft["guidance"],related=[QUEUE],citation=url)
    saved=center.apply(req,"pds",note)
    hits=memory.recall(req,query="Verify the second opening")
    assert any(row.get("source")==url for row in hits)
    assert newpath in center.browse(req,"pds",QUEUE)["related"]
    memory.save(req,newpath,note.title,"Verify receipt again.",saved["revision"])
    details=center.browse(req,"pds",newpath)["notes"][0]
    assert details["citation"]==url and details["history"][0]["citation"]==url and details["related"]==[QUEUE]
    with pytest.raises(ValidationError):center.Note(path=QUEUE,title="X",guidance="Y",citation="javascript:alert(1)")


def test_inbox_can_filter_review_and_start_a_trial(req,monkeypatch):
    monkeypatch.setattr(radar,"fetch",Mock(side_effect=lambda name,url:[
        ("Alpha import improvement","https://github.com/simonw/datasette/releases/tag/demo","2026-12-01")
    ]))
    radar.refresh(req.app.state.data_dir)
    summary=center.browse(req,"sdc","Research library")["intake"]
    assert "doorks" in summary["projects"] and len(summary["checks"])==len(radar.SOURCES)
    page=router.knowledge_research_intake(req,"Datasette",0)
    lead=page["items"][0]
    assert page["count"]==1 and lead["path"]==IMPORT and not lead["seed"]
    assert not router.knowledge_research_intake(req,"Datasette",8)["items"]
    assert "Saved research pin" in router.start_research_trial(router.ResearchTrial(project="doorks",research_id=lead["id"]),req)["receipt"]
    assert not center.browse(req,"sdc",IMPORT)["notes"]
    center.apply(req,"sdc",center.Note(path=IMPORT,title="Local CSV pilot",guidance="Compare preview counts on a fixture.",citation=lead["url"]))
    assert center.browse(req,"sdc",IMPORT)["notes"][0]["citation"]==lead["url"]
    req.session["active_platform"]="pds"
    with pytest.raises(HTTPException):router.knowledge_research_intake(req)
    assert "Local CSV pilot" not in json.dumps(memory.recall(req,query="Local CSV pilot"))
