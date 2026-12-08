import json
from io import BytesIO
from types import SimpleNamespace
from uuid import uuid4
from unittest.mock import Mock
import pytest
from fastapi import HTTPException

from app.routers.doorks_assistant import Message, saved_chat
from app.services import assistant_teaching, jesus_studio
from app.services.jesus_threads import history
from test_pds_conversation_615 import ctx, Conversation
from test_jesus_studio_697 import req


def studio_chat(request, thread=None):
    thread = thread or uuid4().hex
    def send(text, turn=None):
        request.state=SimpleNamespace(auth_user={"id":"owner"},auth_role="office_admin")
        return saved_chat(Message(saved_thread=thread,saved_turn=turn or uuid4().hex,message=text),request)
    return send


@pytest.mark.parametrize("business,expected", [("a plumbing company","dispatch"),("a salon","booking"),
    ("a retail business","stock"),("a fabrication shop","production"),("a tutoring business","transaction")])
def test_brief_to_reviewed_client_build(req,monkeypatch,business,expected):
    monkeypatch.delenv("OPENAI_API_KEY",raising=False)
    monkeypatch.setenv("JESUS_CLIENT_REPOSITORIES",'{"demo":"business/demo"}')
    monkeypatch.setenv("JESUS_GITHUB_ACTIONS_TOKEN","fixture")
    dispatch=Mock()
    monkeypatch.setattr(assistant_teaching,"dispatch",dispatch)
    thread=uuid4().hex
    send=studio_chat(req,thread)
    assert expected in send("Help me design an app for "+business)["answer"]
    text="Actually, remove billing for the pilot. Add a technical library linked to each service."
    turn=uuid4().hex
    revision=send(text,turn)
    assert send(text,turn)["answer"]==revision["answer"]
    assert len(history(req,thread)["business_design"]["requirements"])==2
    send("Hey Atlas!")
    assert text in send("Where did we leave off?")["answer"]
    assert "Which connected project" in send("Hand this off")["answer"]
    assert business not in studio_chat(req)("Hey Atlas!")["answer"]
    reviewed=send("use demo")
    assert business in reviewed["answer"] and text in reviewed["answer"] and "business/demo" in reviewed["answer"]
    assert dispatch.call_count==0
    approve=reviewed["assistant_review"]["approve"]
    assert "submitted" in send(approve)["answer"]
    assert "submitted" in send(approve)["answer"] and dispatch.call_count==1
    item=dispatch.call_args.args[1]
    assert item["repo"]=="business/demo" and text in item["draft"]["content"]
    assert "release_after_tests" not in item


def test_model_design_keeps_owner_edits_and_omits_unrelated_chat(req,monkeypatch):
    from app.routers import doorks_assistant as router
    monkeypatch.setenv("OPENAI_API_KEY","fixture")
    model=Mock(return_value={"output":[{"content":[{"type":"output_text","text":"Test the booking and repair handoff."}]}]})
    monkeypatch.setattr(router,"_request_model",model)
    send=studio_chat(req)
    assert "Test the booking" in send("Plan software for a repair company")["answer"]
    send("Hello Atlas")
    send("Include a parts catalog")
    prompt=model.call_args.args[0]
    assert "parts catalog" in prompt["input"] and "repair company" in prompt["input"] and "Hello" not in prompt["input"]
    assert prompt["store"] is False


def test_project_provider_receipts(req,monkeypatch):
    monkeypatch.setenv("JESUS_CLIENT_REPOSITORIES",'{"demo":"example/demo"}')
    monkeypatch.setenv("JESUS_CLIENT_RENDER_SERVICES",'{"demo":"srv-demo"}')
    monkeypatch.setenv("RENDER_SERVICE_ID","srv-other")
    for env in ["JESUS_GITHUB_ACTIONS_TOKEN","JESUS_RENDER_READ_TOKEN","OPENAI_API_KEY"]:
        monkeypatch.setenv(env,"fixture-private")
    monkeypatch.setenv("DOORKS_MOSES_MODEL","sample-model")
    urls=[]
    def open_fake(call,timeout):
        url=call.full_url
        urls.append(url)
        body=({"state":"active"} if "github" in url else {"id":"sample-model"} if "openai" in url else
              [{"deploy":{"status":"live","commit":{"id":"b"*40}}}])
        return BytesIO(json.dumps(body).encode())
    monkeypatch.setattr(jesus_studio,"build_opener",lambda *_:SimpleNamespace(open=open_fake))
    send=studio_chat(req)
    for provider in ["GitHub","Render","OpenAI"]:
        assert "fixture-private" not in send(f"Check {provider} for demo")["answer"]
    assert "/repos/example/demo/" in urls[0] and "/srv-demo/" in urls[1] and urls[2].endswith("models/sample-model")
    monkeypatch.delenv("JESUS_CLIENT_RENDER_SERVICES")
    assert "unavailable for demo" in send("Verify Render for demo")["answer"] and len(urls)==3
    assert "OPENAI_API_KEY" in send("How do I connect OpenAI?")["answer"]
    assert "ATLAS_CLIENT_RENDER_SERVICES" in send("How do I connect Render?")["answer"]


def office_chat(request):
    c=Conversation(request)
    def send(text):
        result=saved_chat(c.payload(text),request)
        c.version=result.get("task_version",c.version)
        return result
    return send


@pytest.mark.parametrize("opening",["Give me the morning handoff","What should we tackle first today?",
    "What's on our plate this morning?", "Can I get an office briefing?"])
def test_shift_to_ticket_to_document(ctx,opening):
    r,j=ctx
    store=r.app.state.calendar_store
    store.update_job(j["id"],{"status":"Complete","completion_forms":[{"tech_notes":"Aligned the entrance."}]})
    from test_pds_document_followup_721 import accept_handoff
    accept_handoff(store, j["id"], "estimate")
    send=office_chat(r)
    handoff=send(opening)
    assert handoff["ticket_view"]["cards"][0]["id"]==j["id"],handoff
    assert "Invoices to prepare · 1" in handoff["answer"]
    assert "1" in send("Show me just invoices")["answer"]
    assert j["job_number"] in send("Open the first ticket")["answer"]
    assert "Aligned the entrance" in send("Why that one?")["answer"]
    result=send("Draft an invoice for that job")
    assert j["customer"] in result["answer"] or j["job_number"] in result["answer"],result
    assert not store.get_job(j["id"]).get("invoice_number")


def test_handoff_paging_current_evidence_and_permissions(ctx):
    r,job=ctx
    store=r.app.state.calendar_store
    for i in range(8):
        j=store.create_job(dict(customer=f"Test site {i}",date="2026-12-01",kind="dispatch",job_number=f"1226-{i+1}"))
        store.update_job(j["id"],{"status":"Parts on Order"})
    send=office_chat(r)
    first=send("Morning handoff")["ticket_view"]["cards"]
    second=send("More tickets")["ticket_view"]["cards"]
    assert len(first)==6 and len(second)==2 and not {j["id"] for j in first}&{j["id"] for j in second}
    store.update_job(second[0]["id"],{"status":"Done"})
    assert "no longer" in send("Open the first ticket")["answer"]
    r.state.auth_role="tech"
    with pytest.raises(HTTPException) as e:
        send("Morning handoff")
    assert e.value.status_code==403


def test_saved_document_is_not_offered_twice_and_interruption_keeps_draft(ctx):
    from app.routers.doorks_assistant import _pds_work_queue
    r,j=ctx
    store=r.app.state.calendar_store
    store.update_job(j["id"],{"status":"Complete/Quote","completion_forms":[{"tech_notes":"Adjusted closer."}]})
    from test_pds_document_followup_721 import accept_handoff
    accept_handoff(store, j["id"], "estimate")
    send=office_chat(r)
    assert "customer" in send("Create an invoice")["answer"]
    handoff=send("Give me the shift handoff")
    assert len(handoff["ticket_view"]["cards"])==1
    assert "Invoices to prepare · 1" in handoff["answer"] and "Estimates to prepare · 0" in handoff["answer"]
    assert any(c["text"]=="resume invoice" for c in handoff["task_choices"])
    assert "Needs" not in send("Show me just invoices")["answer"]
    r.app.state.documents_store.create_pdf("invoice",dict(number="JS00710",customer=j["customer"],
        job_id=j["id"],job_number=j["job_number"],items=[dict(code="TEST",qty=1,rate=10,taxable=False)]))
    assert "Invoices to prepare · 0" in send("Show me just invoices")["answer"]
    queue=_pds_work_queue(r)["queues"]
    assert queue["needs_invoice"]["count"]==0 and queue["needs_quote"]["count"]==0
    assert "invoice" in send("resume invoice")["answer"].casefold()


def test_descriptive_answer_and_recap_after_detour(req,monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY",raising=False)
    send=studio_chat(req)
    assert "first user" in send("Help me design software for a repair company")["answer"]
    reply="The dispatcher takes a phone call and books the first available visit."
    assert reply in send(reply)["answer"]
    assert reply in send("Show the plan")["answer"]


def test_deployment_receipt_is_for_the_selected_repo_service_and_merge(req,monkeypatch):
    from app.services import jesus_delivery as delivery
    monkeypatch.setenv("JESUS_CLIENT_REPOSITORIES",'{"demo":"example/demo"}')
    monkeypatch.setenv("JESUS_CLIENT_RENDER_SERVICES",'{"demo":"srv-demo"}')
    monkeypatch.setenv("JESUS_RENDER_READ_TOKEN","fixture")
    monkeypatch.setenv("RENDER_SERVICE_ID","srv-main")
    sha="a"*40
    monkeypatch.setattr(delivery,"rows",lambda *_:[dict(kind="change",id="test",project="demo",repo="example/demo",status="submitted")])
    def github(repo,path):
        assert repo=="example/demo"
        if "workflow_dispatch" in path:
            return {"workflow_runs":[dict(display_title="Atlas review test",html_url="example",id=12,run_attempt=1)]}
        if "attempts" in path:return {"jobs":[]}
        return [dict(merged_at="today",html_url="example",merge_commit_sha=sha)]
    monkeypatch.setattr(delivery,"github",github)
    def receipt(url,**kw):
        assert url.endswith("/services/srv-demo/deploys")
        return SimpleNamespace(raise_for_status=lambda:None,json=lambda:[{"deploy":dict(status="live",commit={"id":"b"*40})}])
    monkeypatch.setattr(delivery.httpx,"get",receipt)
    assert "No matching deployment" in delivery.progress(req,"test")
    monkeypatch.setattr(delivery.httpx,"get",lambda *_a,**_k:SimpleNamespace(
        raise_for_status=lambda:None,json=lambda:[{"deploy":dict(status="live",commit={"id":sha})}]))
    assert "Render · live" in delivery.progress(req,"test")


@pytest.mark.parametrize("platform,question,expected",[
    ("pds","morning shift handoff office invoice obligation","Morning shift handoff"),
    ("pds","resume an interrupted invoice after a dispatch list","Resume an interrupted invoice"),
    ("pds","repair a misunderstood spoken detail caller corrected a street","Repair a misunderstood spoken detail"),
    ("sdc","stage commit and push project files from Atlas terminal","Stage commit and push from Atlas"),
    ("sdc","verify the deployed commit on Render from a SHA","Verify the deployed commit"),
    ("sdc","evaluate tool selection and arguments in business conversations","Evaluate tool selection and arguments"),
    ("sdc","build an operating assistant for a business workflow","Build an operating assistant"),
    ("sdc","campaign operations approval publication receipt","From approval to publication receipt"),
    ("pds","repeated question clarification recover","Recover from a repeated question"),
    ("pds","external portal delivery invoice acknowledgment","Track external portal delivery"),
    ("pds","separate a work order from a job number","Separate a work order from a job number"),
    ("sdc","test a clarification change comparing turns","Test a clarification change"),
    ("sdc","edit a large source file unique excerpt","Edit a large source file"),
    ("sdc","adopt an SDK update measured result","Decide whether to adopt an SDK update"),
])
def test_research_bins_are_retrievable_and_connected(req,platform,question,expected):
    from app.services import assistant_knowledge as knowledge, assistant_links as links
    result=knowledge.search(platform,"",question,[],limit=3)
    found=next((row for row in result if expected in row["bin"]),None)
    assert found and found["source"].startswith("https://"),[(r["bin"]) for r in result]
    assert links.network(platform,[])[found["bin"]]
    if platform=="pds":
        assert all(knowledge.permitted(r["bin"],"pds") for r in result)

def test_visit_clarification_recovers_and_accepts_a_real_answer(ctx):
    from app.services.assistant_efficiency import findings
    r,job = ctx
    send = office_chat(r)
    assert "Which visit" in send("I need to do my completion form.")["answer"]
    retry = send("no clue")
    assert retry["dialogue_recovery"] and retry.get("navigation")
    explicit = send("We're going in circles.")
    assert explicit["dialogue_recovery"] and explicit["answer"] != retry["answer"]
    accepted = send(job["job_number"])
    assert accepted["field_draft"]["kind"]=="form" and not accepted.get("dialogue_recovery")
    stored=next((r.app.state.data_dir/"moses_conversations").glob("*.json"))
    assert json.loads(stored.read_text())["task"]["job"]==job["id"]
    assert any(f["title"]=="Repeated clarification" and f["count"]==2 and "2 involved identifying the visit" in f["evidence"] for f in findings(r.app.state.data_dir,"pds"))


def test_studio_recovery_keeps_original_build_and_user_scope(req,monkeypatch):
    monkeypatch.setenv("JESUS_CLIENT_REPOSITORIES",'{"demo":"example/demo"}')
    send = studio_chat(req)
    original = "Build a dashboard for a new client project"
    assert send(original)["choose_project"]
    assert send("We're going in circles")["dialogue_recovery"]
    chosen = send("demo")
    assert original in chosen["answer"] and "example/demo" in chosen["answer"]
    assert not studio_chat(req)("We're going in circles").get("dialogue_recovery")

def test_concurrent_first_office_login_uses_one_guard_database(ctx):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from app.services import login_guard
    request,_ = ctx
    ready = Barrier(8)
    def check(i):
        ready.wait()
        login_guard.check(request,"office-account-"+str(i))
    with ThreadPoolExecutor(8) as workers:
        list(workers.map(check,range(8)))


@pytest.mark.parametrize("business,correction", [
    ("repair business", "No, I meant"), ("retail shop", "What I meant was"),
    ("cabinet shop", "Sorry, I meant"), ("salon", "I actually meant"),
])
def test_owner_can_correct_restore_and_back_out_of_handoff(req, monkeypatch, business, correction):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("JESUS_CLIENT_REPOSITORIES", '{"sample":"example/sample"}')
    never_dispatch = Mock(side_effect=AssertionError("Unexpected external handoff"))
    monkeypatch.setattr(assistant_teaching, "dispatch", never_dispatch)
    thread = uuid4().hex
    send = studio_chat(req, thread)
    start = "Plan software for a "+business
    send(start)
    initial = "Add a document register"
    send(initial)
    send(correction+" a payroll register with effective dates")
    brief = history(req, thread)["business_design"]
    assert brief["requirements"] == [start, "a payroll register with effective dates"]
    assert "closed period" in brief["design"]
    assert "Which connected project" in send("Hand this off")["answer"]
    send("Go back one step")
    assert not history(req, thread)["business_design"]["choosing"]
    readback = send("Can you remind me what we decided?")["answer"]
    assert "payroll register with effective dates" in readback
    restore = send("Actually, scratch that last change.")["answer"]
    assert initial in restore and "payroll register" not in restore
    assert history(req, thread)["business_design"]["requirements"] == [start, initial]
    send("Scratch that")
    assert history(req, thread)["business_design"]["requirements"] == [start]
    never_dispatch.assert_not_called()
