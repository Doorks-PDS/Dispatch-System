"""Isolation of PDS financial data on chat, document review and delivery paths."""
import json

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.routers import doorks_assistant as chat, moses_action_center as center
from app.routers import moses_pds_document_email as delivery, pds_personal_paperwork as paperwork
from app.services import moses_data_center, moses_document_preview, pds_conversation_tasks as tasks
from app.services import moses_workspaces, moses_office_documents
from test_pds_conversation_615 import Conversation, ctx
from test_pds_service_history_635 import records


@pytest.mark.parametrize("role,account", [
    ("tech","tech"), ("lead","lead"), ("lead","hybrid"), ("hybrid","hybrid"),
    ("office","hybrid"), ("office_admin","lead"), ("viewer","viewer"),
])
def test_office_only_documents_do_not_open_records_or_create_files(tmp_path,role,account):
    app = FastAPI()
    app.state.data_dir = tmp_path

    @app.middleware("http")
    async def signed_in(request, call_next):
        request.scope["session"] = {"active_platform":"pds"}
        request.state.auth_role = role
        request.state.auth_user = {"id":"test", "role":account}
        return await call_next(request)

    for router in (chat.router, center.router, delivery.router, paperwork.router):
        app.include_router(router)

    assistant = "/doorks-assistant/pds"
    actions = "/moses-action-center"
    desk = "/pds-scheduling/paperwork"
    revision = "0" * 64
    with TestClient(app) as api:
        for url in (
            actions+"/overview", actions+"/pds/drafts/d1", actions+"/pds/jobs/j1/context",
            actions+"/pds/document-work", actions+"/pds/operations/invoice-handoff/j1",
            actions+"/pds/operations/board", actions+"/pds/document-emails/pending",
            actions+"/pds/billing-board?saved=true&personal=true",
            desk+"/document-review?personal=true", desk+"/team", desk+"/document-routing",
            assistant+"/quote-triage", assistant+"/document-drafts",
            assistant+"/purchase-orders/po1/email-history", assistant+"/purchase-orders/po1/email-recipients",
            assistant+"/delivery/purchase_order/po1/preview", assistant+"/delivery-status/purchase_order/po1",
            assistant+"/chat-workspaces/orders", assistant+"/chat-workspaces/invoices", assistant+"/chat-workspaces/estimates",
            "/moses-pds-email/estimate/RE12345/preview", "/moses-pds-email/invoice/JS12345/history",
        ):
            assert api.get(url).status_code == 403, url
        for kind in ("invoice","estimate"):
            ticket = actions+"/pds/billing-board/"+kind+"/j1"
            assert api.post(ticket+"/prepare?personal=true",json={"revision":revision}).status_code==403
            assert api.put(ticket+"?personal=true",json={"revision":revision,"editor":{"items":[]}}).status_code==403
        for kind in ("estimate","invoice","purchase_order"):
            assert api.post(assistant+"/document-drafts",json={"document_type":kind,"job_id":"j1"}).status_code == 403
        for url in (assistant+"/purchase-orders/po1/email-proposal", "/moses-pds-email/estimate/RE12345/proposal",
                    desk+"/document-routing/apply", actions+"/pds/document-work/invoice/prepare"):
            assert api.post(url).status_code == 403, url
        assert api.post(desk+"/jobs/j1/quote",json={"previous_status":"Quote","previous_owner":"",
                                                   "previous_number":"","employee_id":"test"}).status_code == 403
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("role",["office_admin","office"])
def test_office_can_open_financial_workspaces(ctx,role):
    request,_ = ctx
    request.state.auth_role = request.state.auth_user["role"] = role
    for key in ("estimates","invoices","orders"):
        assert chat.chat_workspace(key,request)["key"] == key


@pytest.mark.parametrize("role", ["lead","hybrid","tech"])
def test_document_questions_and_drafts_preserve_field_work(ctx,role):
    request,job = ctx
    request.state.auth_role = role
    request.state.auth_user = {"id":"u-d","name":"Drew Hill","role":role}
    for message in ("Build this estimate","Draft an invoice for this job","Create a purchase order for shop stock",
                    "Send this estimate"):
        result = chat.chat(Conversation(request,job["id"]).payload(message),request)
        assert "office" in result["answer"].lower(), result
        assert not result.get("navigation") and not result.get("document_drafts") and not result.get("standalone_estimate")
    for message in ("show me invoice JS12345","open PO 12345","open estimate RE12345","open receipt 1"):
        assert not moses_document_preview.lookup(request,message,job["id"])
    with pytest.raises(HTTPException) as error:
        moses_office_documents.advance(request,{"kind":"invoice"},"draft an invoice",job,False)
    assert error.value.status_code==403
    with pytest.raises(HTTPException) as error:
        moses_data_center.calculate(request,"tax on $500 at 10%")
    assert error.value.status_code==403
    assert not request.app.state.documents_store.list_documents()
    examples = moses_workspaces.requested("What can you do?",role)["answer"]
    assert "time card" in examples and "invoices" not in examples and "purchase orders" not in examples
    assert chat.chat_workspace("technical",request)["key"] == "technical"


@pytest.mark.parametrize("role", ["lead","hybrid","tech"])
def test_job_history_preserves_notes_without_loading_estimate(records,role):
    req,job,_=records
    req.state.auth_role=role
    req.state.auth_user={"id":"u-d","name":"Drew Hill","role":role}
    req.app.state.documents_store.list_documents=lambda:pytest.fail("Field history must not read priced documents")
    req.app.state.calendar_store.update_job(job["id"],{"description":"Perform annual drop testing. Price $600.00"})
    result=chat.chat(Conversation(req).payload("What was the estimate for the last time we did drop testing at the Alexandria property?"),req)
    assert "six fire doors" in result["answer"]
    assert "office" in result["answer"].lower() and "600" not in result["answer"]
    assert all(item["target"]!="history_estimate" and "filename" not in item for item in result["navigation"])


def test_role_change_rechecks_task_replay_resume_and_submission(ctx):
    request,job = ctx
    convo = Conversation(request, job["id"])
    msg = convo.payload("Build this estimate")
    reply = tasks.handle(request,msg)
    assert reply["active_task"]
    path = tasks.conversation_file(request,convo.thread)
    state=json.loads(path.read_text())
    assert state["task"]["kind"] == "estimate"
    request.state.auth_role = request.state.auth_user["role"] = "lead"
    convo.version = reply["task_version"]
    before = path.read_bytes()
    for attempt in (msg,convo.payload("yes"),convo.payload("repeat the last question")):
        with pytest.raises(HTTPException) as denial:
            tasks.handle(request,attempt)
        assert denial.value.status_code==403
    assert path.read_bytes()==before
    assert not request.app.state.documents_store.list_documents()


def test_field_chat_links_and_schedule_keep_the_work_without_pricing(ctx):
    from app.services import assistant_dialogue, moses_schedule_lookup, moses_ticket_links, pds_moses_batch
    request,job = ctx
    request.state.auth_role = "lead"
    request.state.auth_user = {"id":"u-d","name":"Drew Hill","role":"hybrid"}
    changed = request.app.state.calendar_store.update_job(job["id"],{"description":"Replace two closers. Total $791.23"})
    text = "What about " + changed["job_number"] + "?"
    history = [{"role":"assistant","content":"Open job #"+changed["job_number"]}]
    followup = assistant_dialogue.from_recent_tickets(request,text,history)
    request.state.moses_ticket_candidates={}
    linked = moses_ticket_links.linked_tickets(request,history[0]["content"])
    visits = moses_schedule_lookup.visits(request,changed["date"],{"person":"d"})
    for result in (followup, linked, visits):
        assert "Replace two closers" in str(result) and "791.23" not in str(result)
    assert "791.23" in request.app.state.calendar_store.get_job(job["id"])["description"]
    for operation in (lambda: pds_moses_batch.snapshot(request),
                      lambda: pds_moses_batch.build(request,changed,"estimate")):
        with pytest.raises(HTTPException) as denial:
            operation()
        assert denial.value.status_code == 403


def test_technical_catalog_cache_cannot_replay_office_pricing_to_field(tmp_path):
    from app.services import technical_bins
    from test_live_library_706 import req, catalog
    catalog(tmp_path,[dict(id="sample",part_number="Z796-M",manufacturer="Example",category="Hardware",
                           description="Sliding guide. Price $860.12",price=860.12)])
    office = req(tmp_path,role="office")
    def item(request):
        return technical_bins.browse(request,q="Z796-M",kind="Catalog item")["items"][0]
    original=item(office)
    assert "860.12" in original["detail"]
    for role in ("tech","hybrid","lead"):
        staff = req(tmp_path,role=role)
        view = item(staff)
        assert view["id"]==original["id"] and view["detail"]=="Sliding guide."
        assert "860.12" not in str(technical_bins.references(staff,"Z796-M"))
    assert item(office)==original
