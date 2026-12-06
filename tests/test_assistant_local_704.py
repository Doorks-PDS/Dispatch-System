import json
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace
import pytest
from fastapi import HTTPException
from app.services import assistant_activity as activity, assistant_center as center, assistant_knowledge as graph
from app.services import assistant_practice as practice, assistant_memory as memory, jesus_radar as radar, assistant_digest as digest
from app.routers import doorks_assistant as router
from test_field_studio_698 import req


def test_unbound_admin_center_has_private_notebook(req,monkeypatch):
    private="Research library / Owner findings"
    center.apply(req,"sdc",center.Note(path=private,title="Owner only",guidance="Private original"))
    monkeypatch.delenv("DOORKS_ASSISTANT_OWNER_ID")
    req.state.auth_user={"id":"another"}
    assert "Research library" in [r["path"] for r in center.browse(req,"sdc")["children"]]
    assert private not in router.knowledge_paths("sdc",req)["paths"]
    assert not center.browse(req,"sdc","Research library")["intake"]["projects"]
    note=center.Note(path="Research library / Local tests",title="My note",guidance="Keep dates attached")
    center.apply(req,"sdc",note)
    assert center.browse(req,"sdc",note.path)["notes"][0]["text"]==note.guidance
    monkeypatch.setenv("DOORKS_ASSISTANT_OWNER_ID","j")
    with pytest.raises(HTTPException):center.browse(req,"sdc")
    req.session["active_platform"]="pds"
    with pytest.raises(HTTPException):center.browse(req,"sdc")


def test_practice_is_addressable_and_separate_from_facts(req):
    for path,n in [("PDS operations / Dispatch / Stop order",12288),
                   ("Research library / Evidence / Trace a claim",122880)]:
        assert practice.size(path)==n
        first=graph.details("sdc",path,0,1)
        last=graph.details("sdc",path,n-1,5)
        assert first["question"] and first["generated_count"]==n
        assert len(last["examples"])==1 and first["examples"]!=last["examples"]
    hits=memory.recall(req,query="compare models latency baseline")[:3]
    assert len(memory.compact_context(hits))<len(json.dumps(hits))
    response=router.saved_chat(router.Message(message="Remind me how we handle partial shipments"),req)
    assert response.get("read_only") and "receiv" in response["answer"].lower()


def test_daily_batch_budget_local_retrieval_and_revision(req,monkeypatch):
    now=datetime(2026,12,7,tzinfo=timezone.utc)
    flag=["First"]
    monkeypatch.setattr(radar,"fetch",lambda name,url:[(flag[0]+" idempotency receipt",url,"")])
    calls=[]
    def analyze(batch):
        calls.append(batch)
        return [digest.Finding(id=item["id"],interpretation="Published change, untested.",test="Replay fixture") for item in batch]
    monkeypatch.setenv("OPENAI_API_KEY","local-test-only")
    monkeypatch.setattr(digest,"interpret",analyze)
    radar.refresh(req.app.state.data_dir,now)
    radar.refresh(req.app.state.data_dir,now+timedelta(hours=12))
    assert len(calls)==1 and 0<len(calls[0])<=12
    assert all(set(item)=={"id","publisher","excerpt"} for item in calls[0])
    assert radar.intake_view(req.app.state.data_dir)["digest"]["processed"]==len(calls[0])
    assert any("Published change" in r["guidance"] for r in radar.local_research_rows(req.app.state.data_dir,"sdc"))
    public=radar.local_research_rows(req.app.state.data_dir,"pds")
    assert public and all(r["source"] in [item[0] for item in radar.PDS_SOURCES.values()] for r in public)
    flag[0]="Updated"
    radar.refresh(req.app.state.data_dir,now+timedelta(days=1))
    assert len(calls)==2
    state=json.loads(radar.path(req.app.state.data_dir).read_text())
    assert any(r.get("revisions") for r in state["entries"].values())


def test_activity_scoped_real_events(req):
    turn="a"*32
    with activity.tracking(req,turn):
        memory.recall(req,query="supplier quote")
        assert "knowledge bins" in activity.read(req,turn)
        req.state.auth_user={"id":"other"}
        assert not activity.read(req,turn)
        req.state.auth_user={"id":"j"}
        req.session["active_platform"]="pds"
        assert not activity.read(req,turn)
    assert activity.current.get() is None


def test_case_reference_round_trip_and_correction(req):
    req.session["active_platform"]="pds"
    path="PDS operations / Accounting / QuickBooks Web Connector"
    original=center.browse(req,"pds",path,offset=12287)["examples"][0]
    ref=original["record_id"]
    retrieved=memory.recall(req,query=ref.lower())[0]
    assert retrieved["situation"]==original["situation"]
    center.apply(req,"pds",center.Note(path=path,title=ref,guidance="Check the dated acknowledgement for this fixture."))
    assert memory.recall(req,query=ref)[0]["kind"]=="Reviewed practice"
    assert center.browse(req,"pds",path,offset=12287)["examples"][0]["guidance"].startswith("Check the dated")
    private=practice.prefix("Research library / Evidence / Trace a claim")+"-1"
    assert not memory.recall(req,query=private)


def test_digest_retains_valid_rows_and_provides_local_guide(monkeypatch):
    rows=[{"id":"paper","interpretation":"An attributed result","test":"Repeat the measurement"},
          {"id":"missing-test","interpretation":"Incomplete"}]
    assert [row.id for row in digest.parse_findings(json.dumps({"findings":rows}))]==["paper"]
    state={"entries":{"paper":{"fingerprint":"a","source":"Research","title":"Grounded answers",
                               "seen":"2026-12-06","topic":"Search and memory"}}}
    monkeypatch.setenv("OPENAI_API_KEY","fixture")
    def unavailable(batch):
        raise digest.DigestUnavailable("provider HTTP 429")
    monkeypatch.setattr(digest,"interpret",unavailable)
    digest.update(state,"2026-12-06",lambda:None)
    assert "429" in state["digest"]["status"] and state["digest"]["processed"]==0
    assert "retrieves a source" in radar.reading_guide(state["entries"]["paper"])
