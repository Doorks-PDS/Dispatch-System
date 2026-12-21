"""Saved SDC chat requests using the web client's actual empty job selection."""
from uuid import uuid4

import pytest
from fastapi import HTTPException
from app.routers import doorks_assistant as chat
from app.services import jesus_threads, sdc_workspace_navigation as navigation
from test_pds_conversation_615 import ctx
from test_sdc_atlas_inbox_772 import req,make


@pytest.fixture
def studio(req,monkeypatch):
    monkeypatch.setenv("DOORKS_ASSISTANT_OWNER_ID",req.state.auth_user["id"])
    return req


def ask(request,text,thread=None,turn=None):
    msg=chat.Message(message=text,saved_thread=thread or uuid4().hex,saved_turn=turn or uuid4().hex,
                     action_context={},job_context={})
    return chat.saved_chat(msg,request)


def targets(result):
    return [n["target"] for n in result.get("navigation",[])]


@pytest.mark.parametrize("prompt,target",[
    ("Open the Atlas storefront","sdc_atlas_storefront"),("Atlas storefront","sdc_atlas_storefront"),
    ("Open the door storefront","sdc_storefront"),("Take me to Atlas Learning","sdc_learning"),
    ("Can you open my learning?","sdc_my_learning"),("Open learning settings","sdc_learning_settings"),
    ("Open software leads","sdc_software_inquiries"),("Open products","sdc_products"),
    ("Open the Business Hub","sdc_business_hub"),("Open project files","sdc_project_files"),
    ("Open the terminal","sdc_terminal"),("Open AI coding","sdc_ai_coding"),
    ("Open the platform editor","platform_editor"),("Where are my courses?","sdc_my_learning"),
    ("Show me SDC business settings","settings_home"),("Where can I find the learning modules?","sdc_learning"),
])
def test_native_destinations(studio,prompt,target):
    # Every destination is a review/navigation request, never a project handoff or form submission.
    response=ask(studio,prompt)
    assert response["workspace"]=="sdc" and response["read_only"] and targets(response)==[target],response
    assert not response.get("assistant_review") and not response.get("document_proposals")


def test_ambiguous_choice_followups_and_replay(studio):
    thread,turn=uuid4().hex,uuid4().hex
    choices=ask(studio,"Show modules",thread,turn)
    assert targets(choices)==["sdc_learning","platform_editor","sdc_learning_settings"]
    assert targets(ask(studio,"The second one",thread))==["platform_editor"]
    assert targets(ask(studio,"Show modules",thread,turn))==targets(choices)
    assert targets(ask(studio,"Which storefront?",thread))==["sdc_atlas_storefront","sdc_storefront","sdc_learning"]
    options=ask(studio,"Open the storefront",thread)
    assert targets(options)==["sdc_atlas_storefront","sdc_storefront","sdc_learning"]
    assert targets(ask(studio,"Actually the doors",thread))==["sdc_storefront"]
    assert targets(ask(studio,"How do I edit that?",thread))==["sdc_project_files","sdc_ai_coding","sdc_atlas_storefront"]
    assert targets(ask(studio,"open the fourth one",thread))==targets(ask(studio,"Show web design tools"))
    assert targets(ask(studio,"open the second one",thread))==["sdc_ai_coding"]
    assert not targets(ask(studio,"never mind",thread))
    assert "sdc_navigation" not in jesus_threads.history(studio,thread)["turns"][-1]


def test_no_stale_page_ordinal_after_inbox_change(studio):
    thread=uuid4().hex
    make(studio,"Can you quote two panels?","Estimate request")
    assert targets(ask(studio,"Show software tools",thread))==["sdc_ai_coding","sdc_project_files","sdc_terminal"]
    assert "atlas_ticket" in targets(ask(studio,"Open my inbox",thread))
    assert targets(ask(studio,"Open the first one",thread))==["atlas_ticket"]


def test_workspace_and_owner_guards(req,monkeypatch):
    monkeypatch.delenv("DOORKS_ASSISTANT_OWNER_ID",raising=False)
    for prompt in ("Open project files","Open terminal","Open AI coding"):
        denied=ask(req,prompt)
        assert not targets(denied) and "owner" in denied["answer"]
    req.state.auth_role="tech"
    with pytest.raises(HTTPException) as error:
        ask(req,"Open the Business Hub")
    assert error.value.status_code==403
    req.session["active_platform"]="pds"
    with pytest.raises(HTTPException) as error:
        ask(req,"Open learning settings")
    assert error.value.status_code==403


@pytest.mark.parametrize("prompt",[
    "Help me design a website for a bakery", "Draft a learning module for sales calls",
    "Plan software for a local vendor", "Open PDS settings","Open Moses modules","Delete a project",
    "Open the terminal and run my build", "Open my project files and send a release", "Open https://example.test",
])
def test_navigation_never_swallows_real_actions_or_other_workspaces(studio,prompt):
    assert navigation.handle(studio,chat.Message(message=prompt)) is None


def test_design_questions_and_user_corrections_open_review_only(studio):
    thread=uuid4().hex
    assert targets(ask(studio,"How do I edit my website?",thread))[:2]==["sdc_project_files","sdc_ai_coding"]
    assert targets(ask(studio,"second",thread))==["sdc_ai_coding"]
    assert targets(ask(studio,"Where can I build software?",thread))==["sdc_ai_coding","sdc_project_files","sdc_terminal"]
    assert targets(ask(studio,"What about the learning modules?",thread))==["sdc_learning"]
    assert targets(ask(studio,"Where can I manage that?",thread))==["sdc_learning_settings"]
    assert targets(ask(studio,"Where do I add a workspace module?",thread))==["platform_editor"]
    assert targets(ask(studio,"Where do I add a course?",thread))==["sdc_learning_settings"]
    assert not jesus_threads.history(studio,thread).get('business_design')
