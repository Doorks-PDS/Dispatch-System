import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi import HTTPException
import pytest

from app.routers.doorks_assistant import Message
from app.services import assistant_fallback as fallback, assistant_tool_loop
from test_jesus_studio_697 import req
from test_pds_conversation_615 import ctx


@pytest.mark.parametrize("platform",["sdc","pds"])
def test_public_fallback_deduplicates_paraphrases_and_discards_history(req,monkeypatch,platform):
    req.session["active_platform"]=platform
    monkeypatch.setenv("DOORKS_MOSES_WEB_SEARCH_ENABLED","true")
    monkeypatch.setenv("OPENAI_API_KEY","fixture")
    hits=Mock(return_value={"answer":"I checked the current Render disk reference.",
                            "research_sources":[{"title":"Disks","url":"https://render.com/docs/disks"}]})
    monkeypatch.setattr(fallback.dialogue,"public_search",hits)
    for question in ("How do Render persistent disks work?","What does Render durable storage mean?"):
        payload=Message(message=question,history=[{"role":"user","content":"private customer note"}])
        reply=fallback.recover(req,payload,{"answer":"I don’t know."})
        assert reply["lookup_status"]=="cited" and reply["research_sources"]
    hits.assert_called_once_with(req,"Search the web for Render persistent disks",platform)


@pytest.mark.parametrize("question",["What about our customer’s Render disk?", "Can you send an invoice from Render?",
                                     "What is my access token for GitHub Actions?", "What about ticket 1126-32 on Render?"])
def test_private_work_cannot_become_a_public_search(req,monkeypatch,question):
    monkeypatch.setattr(fallback,"lookup",Mock(side_effect=AssertionError))
    original={"answer":"I couldn’t verify the request."}
    assert fallback.recover(req,Message(message=question),original) is original


def test_blank_gateway_failure_auth_and_saved_draft(req,monkeypatch):
    req.session["active_platform"]="pds"
    msg=Message(message="How do Render health checks work?")
    monkeypatch.setenv("DOORKS_MOSES_WEB_SEARCH_ENABLED","false")
    for detail in ("",None):
        assert fallback.recover(req,msg,{"answer":detail})["research_sources"][0]["url"].endswith("/health-checks")
    assert fallback.answer_turn(req,msg,Mock(side_effect=HTTPException(503)))["read_only"]
    with pytest.raises(HTTPException) as exc:
        fallback.answer_turn(req,msg,Mock(side_effect=HTTPException(403)))
    assert exc.value.status_code==403
    old={"answer":"I couldn’t verify this.","document_drafts":[{"id":"saved"}]}
    assert fallback.recover(req,msg,old) is old


def test_independent_release_receipt_and_source_failure(req,monkeypatch):
    monkeypatch.setenv("SDC_JESUS_WEB_SEARCH_ENABLED","true")
    monkeypatch.delenv("OPENAI_API_KEY",raising=False)
    get=Mock(return_value=SimpleNamespace(raise_for_status=lambda:None,json=lambda:{
        "tag_name":"v1.2.3","html_url":"https://github.com/openai/codex/releases/tag/v1.2.3"}))
    monkeypatch.setattr(fallback.httpx,"get",get)
    message=Message(message="What is the latest OpenAI Codex release?")
    reply=fallback.answer_turn(req,message,lambda:{"answer":"I could not complete the live request."})
    assert "v1.2.3" in reply["answer"] and reply["lookup_status"]=="cited"
    assert get.call_args.args[0]=="https://api.github.com/repos/openai/codex/releases/latest"
    get.side_effect=fallback.httpx.ConnectError("test outage")
    offered=fallback.answer_turn(req,Message(message="What is birefringence?"),lambda:{"answer":"I don’t know."})
    assert offered["public_topic"]=="birefringence" and get.call_count==1
    for _ in range(2):
        result=fallback.explicit(req,"Look up this public topic: birefringence","sdc")
        assert result["lookup_status"]=="unverified" and "document" in result["answer"]
    assert get.call_count==2


def test_tool_guard_uses_actual_sdk_and_preserves_writes():
    from agents import function_tool
    from agents.run_context import RunContextWrapper
    from agents.tool_context import ToolContext
    @function_tool
    def search_records(site:str)->str:
        """Look up the specified synthetic site."""
        return site
    @function_tool
    def save_draft(site:str)->str:
        """Save the synthetic draft."""
        return site
    read,write=assistant_tool_loop.guard([search_records,save_draft])
    async def run():
        ctx=ToolContext.from_agent_context(RunContextWrapper(context=None),tool_call_id="case",tool_name="search_records",tool_arguments='{"site":"a"}')
        assert await read.on_invoke_tool(ctx,'{"site":"a"}')=="a"
        assert await read.on_invoke_tool(ctx,'{ "site": "a" }')=="a"
        assert "different source" in await read.on_invoke_tool(ctx,'{"site":"a"}')
        assert await read.on_invoke_tool(ctx,'{"site":"b"}')=="b"
        with pytest.raises(assistant_tool_loop.RepeatedLookup):
            await read.on_invoke_tool(ctx,'{"site":"a"}')
        assert await write.on_invoke_tool(ctx,'{"site":"a"}')=="a"
        assert await read.on_invoke_tool(ctx,'{"site":"a"}')=="a"
    asyncio.run(run())

def test_public_domain_uses_index_without_sending_complete_conversation(req,monkeypatch):
    monkeypatch.setenv("SDC_JESUS_WEB_SEARCH_ENABLED","true")
    monkeypatch.delenv("OPENAI_API_KEY",raising=False)
    get=Mock(return_value=SimpleNamespace(raise_for_status=lambda:None,json=lambda:{"query":{"search":[
        {"title":"Birefringence","pageid":11}]}}))
    monkeypatch.setattr(fallback.httpx,"get",get)
    msg=Message(message="In physics, what is birefringence?",history=[{"role":"user","content":"Acme account 123"}])
    result=fallback.recover(req,msg,{"answer":"I could not verify that."})
    assert result["lookup_status"]=="index_matches" and get.call_args.kwargs["params"]["srsearch"]=="birefringence"
    assert "Acme" not in str(get.call_args)


@pytest.mark.parametrize("platform", ["pds", "sdc"])
def test_gateway_and_public_source_both_offline(req, monkeypatch, platform):
    req.session["active_platform"] = platform
    monkeypatch.setenv("SDC_JESUS_WEB_SEARCH_ENABLED", "true")
    monkeypatch.setenv("DOORKS_MOSES_WEB_SEARCH_ENABLED", "true")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    fetch = Mock(side_effect=fallback.httpx.ConnectError("public index offline"))
    monkeypatch.setattr(fallback.httpx, "get", fetch)
    unavailable = Mock(side_effect=HTTPException(503))
    public = Message(message="In physics, what is birefringence?")
    result = fallback.answer_turn(req, public, unavailable)
    assert result["lookup_status"] == "unverified" and "document" in result["answer"]
    with pytest.raises(HTTPException) as failure:
        fallback.answer_turn(req, Message(message="What is our ticket status?"), unavailable)
    assert failure.value.status_code == 503 and fetch.call_count == 1


def test_competing_visit_choices_stay_linked_to_the_right_ticket(ctx):
    from test_business_assistants_710 import office_chat
    request,first=ctx
    store=request.app.state.calendar_store
    second=store.create_job(dict(kind="dispatch",customer=first["customer"],date=first["date"],
                                 job_number="1126-88",address="245 Other Way"))
    send=office_chat(request)
    send("I need to do my completion form.")
    send(first["customer"])
    offered=send("We're going in circles")
    assert {r["text"] for r in offered["task_choices"]}=={first["job_number"],second["job_number"]}
    result=send(second["job_number"])
    assert result["field_draft"]["kind"]=="form"

def test_acknowledgment_preserves_draft_and_correction_takes_priority(ctx):
    from test_business_assistants_710 import office_chat
    request,job=ctx
    send=office_chat(request)
    send("I need to do my completion form.")
    result=send("Thanks for your help, Moses.")
    assert result["answer"]=="You’re welcome."
    assert send("We’re going in circles")["dialogue_recovery"]
    result=send("Job "+job["job_number"]+", like I already told you.")
    assert result["field_draft"]["kind"]=="form" and not result.get("dialogue_recovery")


def test_personal_recap_reads_only_the_last_user_turn(req):
    from app.services.assistant_dialogue import social_reply
    result=social_reply(req,"What did I just ask?","sdc",[{"role":"user","content":"How does the office handle returns?"},
                                                          {"role":"assistant","content":"Different earlier answer"}])
    assert "handle returns" in result and "earlier answer" not in result
