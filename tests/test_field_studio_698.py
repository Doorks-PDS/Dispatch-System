from types import SimpleNamespace
from pathlib import Path
import pytest
from fastapi import HTTPException

from app.routers.doorks_assistant import Message,saved_chat
from app.services import assistant_guides as guides, assistant_efficiency as metrics, jesus_forms, jesus_threads
from app.services.assistant_playbook import retrieve
from app.services.moses_workspaces import VIEWS

@pytest.fixture
def req(tmp_path,monkeypatch):
    monkeypatch.setenv("DOORKS_ASSISTANT_OWNER_ID","j")
    return SimpleNamespace(session={"active_platform":"sdc"},state=SimpleNamespace(auth_role="office_admin",auth_user={"id":"j"}),
        app=SimpleNamespace(state=SimpleNamespace(data_dir=tmp_path)))

@pytest.mark.parametrize("role",["tech","lead","hybrid","office","office_admin"])
def test_pds_directory_matches_registered_views(req,role):
    req.session["active_platform"]="pds"
    req.state.auth_role="lead" if role=="hybrid" else role
    req.state.auth_user["role"]=role
    result=saved_chat(Message(message="Show me the Doorks field guide"),req)
    assert {v["key"] for v in result["guide_views"]}=={k for k,s in VIEWS.items() if role in s[3]}
    assert set(guides.VIEW_NOTES)==set(VIEWS)
    assert ("QuickBooks Hub" in result["answer"])==(role=="office_admin")

def test_form_stays_in_owning_conversation_and_survives_retry(req):
    q=Message(message="Create a marketing form: Brand, Audience",saved_thread="a"*32,saved_turn="b"*32)
    reply=saved_chat(q,req)
    assert reply["studio_form"]["fields"]==["Brand","Audience"]
    assert jesus_forms.complete(req,q.saved_thread,q.saved_turn,["Atlas","Managers"])["studio_form"]["values"]==["Atlas","Managers"]
    assert saved_chat(q,req)["studio_form"]["values"]==["Atlas","Managers"]
    with pytest.raises(HTTPException) as changed:
        jesus_forms.complete(req,q.saved_thread,q.saved_turn,["SDC","Managers"])
    assert changed.value.status_code==409
    seen=[]
    follow=Message(message="Summarize",saved_thread=q.saved_thread,saved_turn="c"*32)
    jesus_threads.respond(req,follow,lambda msg,request:seen.extend(msg.history) or {"answer":"ok"})
    assert "Managers" in str(seen)
    req.session["active_platform"]="pds"
    with pytest.raises(HTTPException):jesus_forms.complete(req,q.saved_thread,q.saved_turn,["X","Y"])

def test_feedback_counts_distinct_turns_only(req):
    for index in range(3):
        msg=Message(message="slow",saved_thread="a"*32,saved_turn=str(index)*32)
        for _ in range(2):metrics.record(req,msg,{"clarification":True},11)
    rows=metrics.findings(Path(req.app.state.data_dir),"sdc")
    assert len(rows)==2 and all("3 of 3" in r["evidence"] for r in rows)
    assert "slow" not in str(req.state.auth_user)

def test_reask_pending_question_keeps_options(req):
    def ask(text,n):return saved_chat(Message(message=text,saved_thread="a"*32,saved_turn=str(n)*32),req)
    original=ask("Build a new Atlas dashboard for Jesus. Not for Jesus.",1)
    repeat=ask("Wait, ask me that again",2)
    assert original["clarification"]==repeat["clarification"]

@pytest.mark.parametrize(("query","title"),[("wiring diagram","Electrical diagram selection"),("latch speed","Closer adjustment by phase"),("CBRE NTE","Facilities work orders"),("quickbooks mapping","QuickBooks Desktop handoff")])
def test_guide_topics(query,title):
    assert retrieve("pds",query,1)[0]["topic"]==title


def test_closer_adjustment_requires_matching_sheet(req):
    q=Message(message="How do I adjust a 4040XP closer?",saved_thread="d"*32,saved_turn="e"*32)
    prompt=saved_chat(q,req)
    assert "Pull side" in prompt["clarification"]["choices"]
    req.state=SimpleNamespace(auth_user={"id":"j"},auth_role="office_admin")
    follow=q.model_copy(update={"message":"Pull side","saved_turn":"f"*32})
    assert guides.CLOSER_SHEET in saved_chat(follow,req)["answer"]


def test_build_activity_uses_selected_repo(req,monkeypatch):
    from app.services import jesus_terminal
    monkeypatch.setenv("JESUS_CLIENT_REPOSITORIES",'{"shop":"sample/shop"}')
    def read(repo,path):
        assert repo=="sample/shop" and "jesus-review.yml" in path
        return {"workflow_runs":[dict(display_title="Jesus review abc",conclusion=None,status="queued",id=25,run_attempt=2,html_url="https://github.com/sample/shop/actions/runs/25")]}
    monkeypatch.setattr(jesus_terminal,"github",read)
    text=jesus_terminal.run(req,"shop","builds")
    assert "queued" in text and "jesus/review-25-2" in text
