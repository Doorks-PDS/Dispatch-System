import gzip
import json
from types import SimpleNamespace
import pytest
from fastapi import HTTPException
from app.routers import doorks_assistant as router
from app.services import assistant_center as center, assistant_knowledge as graph, assistant_memory as memory
from app.services import pds_estimate_intake as intake
from test_field_studio_698 import req
from test_dispatch_desk_691 import office, dispatch, ctx
from test_moses_dispatch_board_637 import setup_day
from test_pds_office_634 import message
from test_pds_conversation_615 import Conversation


def test_customer_location_and_complete_closer(dispatch,monkeypatch):
    r,_,_=dispatch
    r.app.state.crm_store=SimpleNamespace(list_customers=lambda:[{"id":"fixture","company_name":"Alexandria Properties"}])
    monkeypatch.setattr(intake,"_read_parts_catalog",lambda path:{"items":[dict(id="plate",part_number="4040XP-18",description="LCN closer mounting plate"),dict(id="track",part_number="4040XPT-3034",description="Track") ]})
    monkeypatch.delenv("OPENAI_API_KEY",raising=False)
    chat=Conversation(r)
    chat.send("Help me build an estimate.")
    ask=chat.send("Alexandria Properties, and it's gonna be their 10935 Alexandria Way location.")
    assert "Alexandria Properties" in ask and "10935" not in ask
    result,_=message(chat,"We're gonna finish and install two LCN 4040 XPs.")
    card=result["standalone_estimate"]
    assert card["customer"]=="Alexandria Properties" and card["address"]=="10935 Alexandria Way"
    assert result["estimate_review"]["customer_id"]=="fixture"
    group=result["estimate_review"]["parts"][0]
    assert group["qty"]==2 and not group["options"]
    assert "furnish and install" in result["answer"].lower() and "Add the jobsite address" not in result["answer"]


@pytest.mark.parametrize("status",["Dispatch","Scheduled"])
def test_named_job_crew_and_date(office,monkeypatch,status):
    c,store,*_=setup_day(office,monkeypatch)
    job=store.create_job(dict(customer="Sanford Burnham Institute",status=status,kind="dispatch",job_number="1226-70",date="2026-12-04"))
    if status=="Scheduled":store.update_job(job["id"],dict(assigned_employee_ids=["rich"],published_stop_order="2"))
    response,_=message(c,"Move the Sanford Burnham job to Monday and schedule Alfredo.")
    assert response.get("task_decision") and "Alfredo" in response["answer"] and "2026-12-07" in response["answer"],response
    assert "Saved 1" in c.send("yes")
    actual=store.get_job(job["id"])
    assert actual["date"]=="2026-12-07" and actual["assigned_employee_ids"]==["alfredo"]


def test_bins_link_history_and_scope(req,monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY",raising=False)
    books=graph.books()
    assert len(books)==11
    assert sum(len(c["cases"]) for b in books.values() for c in b["chapters"])==2000
    assert all(sum(graph.practice_count(b,c) for c in b["chapters"])>=2000 for b in books.values())
    from pathlib import Path
    source = Path(graph.__file__).resolve().parents[1] / "knowledge" / "workflows.tsv"
    authored = {line.split("|",1)[0] for line in source.read_text().splitlines()}
    loaded = [c["path"] for b in books.values() for c in b["chapters"]]
    assert set(loaded)==authored and len(loaded)==len(authored)
    assert "Software delivery / Testing / Document lifecycle" in authored
    assert graph.permitted("Software delivery / Testing / Document lifecycle","sdc")
    assert not graph.permitted("Software delivery / Testing / Document lifecycle","pds")
    p="Business / Estimates / Pricing / Parts / Manufacturers"
    req.session["active_platform"]="pds"
    note=center.Note(path=p+" / Local practice",title="Match the complete unit",guidance="Keep the full closer distinct from its plate.",related=["Purchasing / Catalog"])
    first=center.apply(req,"pds",note)
    note.revision=first["revision"];note.guidance="Keep the plate separate and verify the complete closer."
    center.apply(req,"pds",note)
    with pytest.raises(HTTPException):center.apply(req,"pds",note)
    data=center.browse(req,"pds",note.path)
    assert data["notes"][0]["history"][0]["text"].startswith("Keep the full")
    assert note.path in center.browse(req,"pds","Purchasing / Catalog")["related"]
    new=p+" / Reviewed ordering"
    center.move(req,"pds",center.Move(path=note.path,destination=new,snapshot=data["snapshot"]))
    assert center.browse(req,"pds",new)["notes"][0]["history"][-1]["path"]==note.path
    assert memory.recall(req,query="Verify plate complete closer")
    assert "Brand studio" not in memory.recall(req)["available"]
    with pytest.raises(HTTPException):center.browse(req,"sdc")
    req.session["active_platform"]="sdc"
    with pytest.raises(HTTPException) as missing:
        center.browse(req,"sdc",new)
    assert missing.value.status_code==404
    ref=center.browse(req,"sdc","Brand studio / Experiments / Recognition")["source"]
    assert ref["test"] and ref["url"].startswith("https://doi.org/")
    req.state.auth_role="lead";req.session["active_platform"]="pds"
    with pytest.raises(HTTPException):center.apply(req,"pds",note)


def test_real_retrieval_and_guide(req):
    req.session["active_platform"]="pds"
    r=memory.recall(req,query="mailroom closer leaks oil")
    assert any("mailroom closer leaks oil" in row["situation"].lower() for row in r),r
    field=router.saved_chat(router.Message(message="Open PDS field guide"),req)
    assert all(len(row["chapter"])==3 for row in field["guide_views"])
    req.state.auth_role="tech"
    assert router.field_guide_pdf(req).body.startswith(b"%PDF")
    assert not any(row["key"]=="quickbooks" for row in router.saved_chat(router.Message(message="Open PDS field guide"),req)["guide_views"])


def test_automatic_suggestion_then_review(req):
    from app.services.assistant_coaching import observe
    req.session["active_platform"]="pds"
    for i in ("a","b"):
        payload=router.Message(message="You missed the crew I scheduled.",task_context={"thread":"d"*32,"turn":i*32})
        observe(req,payload)
    result=center.browse(req,"pds")
    pending=result["pending"]
    assert len(pending)==1 and not result["notes"]
    item=pending[0]
    note=center.Note(path=item["path"],title=item["title"],guidance=item["proposal"])
    accepted=center.decide(req,"pds",item["id"],True,note)
    assert accepted==center.decide(req,"pds",item["id"],True,note)
    assert len(center.browse(req,"pds",note.path)["notes"])==1
    assert center.browse(req,"pds")["reviewed"][0]["status"]=="accepted"


def test_multiple_named_jobs_keep_date_and_crew(office,monkeypatch):
    c,store,*_=setup_day(office,monkeypatch)
    for i in range(2):store.create_job(dict(customer="Sanford Burnham Lab",status="Dispatch",kind="dispatch",
                             job_number="1226-"+str(81+i),address=f"{i+1} North Road",date="2026-12-04"))
    result,_=message(c,"Move the Sanford Burnham job to Monday and schedule Drew.")
    assert len(result["task_choices"])>=2
    picked=c.send("the second one")
    if "Who is" in picked:
        picked=c.send("Drew Watson")
    assert "2026-12-07" in picked and "Drew" in picked,picked
