"""Saved conversations against synthetic inbox, order, and billing stores. No live callbacks."""
from uuid import uuid4

import pytest

from app.routers import doorks_assistant as chat, pds_purchase_orders as orders, workspaces
from app.services import office_purchase_chat as purchasing, pds_moses_batch as board, sdc_mail_intake as atlas
from test_atlas_inbox_routing_796 import ingest
from test_inbound_actions_798 import deliver
from test_mail_finance_776 import submit
from test_office_review_773 import orders as studio_orders
from test_pds_billing_board_725 import invoice
from test_pds_conversation_615 import ctx
from test_sdc_atlas_inbox_772 import make, req


def ask(request, text, thread=None):
    thread = thread or uuid4().hex
    if request.session["active_platform"] == "pds":
        msg = chat.Message(message=text,task_context=dict(thread=thread,turn=uuid4().hex,version=0))
    else:
        msg = chat.Message(message=text,saved_thread=thread,saved_turn=uuid4().hex)
    return chat.saved_chat(msg,request)


@pytest.fixture(params=["pds","sdc"])
def inbox(req,request,monkeypatch):
    platform = request.param
    req.session["active_platform"] = platform
    po = dict(id='one',po_number='PO-00900',status='Ordered',vendor='Valley Lumber',arrival_date='2026-12-17')
    notice = 'Shipment update PO-00900'
    body = 'Supplier: Valley Lumber\nPO # PO-00900\nFedEx tracking #999999991234. Expected delivery December 18, 2026'
    unrelated = 'Shipment update PO-55900'
    if platform == "pds":
        path = orders._paths(req)[0]
        orders._write(path,[po])
        deliver(req,monkeypatch,notice,body)
        deliver(req,monkeypatch,unrelated,'FedEx tracking #129999991234. Delivery delayed.')
    else:
        path = workspaces.location(req,'sdc','purchase_orders')
        workspaces.save(path,[po])
        submit(req,platform,body,notice)
        make(req,'FedEx tracking #129999991234. Delivery delayed.',unrelated)
    return req,path


def test_whole_order_numbers_including_filed_messages(inbox):
    request,path = inbox
    original = path.read_bytes()
    thread = uuid4().hex
    for prompt in ["PO 900 status","Where is PO 00900?", "What about purchase order #900?",
                   "Find PO 900 in my inbox", "When will PO-00900 arrive?"]:
        result = ask(request,prompt,thread)
        answer = result["answer"]
        assert "PO-00900" in answer and "Linked" in answer and "Valley Lumber" in answer,answer
        assert "55900" not in answer and "12999999" not in answer
        assert result["navigation"][0]["target"] in {"moses_case","atlas_ticket"}
    answer = ask(request,"What did that one link to?",thread)["answer"]
    assert "Linked" in answer and "00900" in answer and "55900" not in answer
    assert "No matching order" in ask(request,"Where is PO 90?",thread)["answer"]
    assert "00900" not in ask(request,"What did it link to?",thread)["answer"]
    assert "Which single PO" in ask(request,"PO 900 or PO 55900 status",thread)["answer"]
    assert path.read_bytes()==original


def test_queues_distinguish_historical_mail_from_exceptions(inbox):
    request,_ = inbox
    thread = uuid4().hex
    shipping = ask(request,"Show shipping updates",thread)["answer"]
    assert "55900" in shipping and "00900" in shipping and "2 messages" in shipping
    for prompt in ["Which shipments need my help?","Show orders that are missing a PO","Which POs are delayed?"]:
        review = ask(request,prompt,thread)["answer"]
        assert "55900" in review and "00900" not in review,review
    assert "No verified PO" in ask(request,"Was it linked?",thread)["answer"]


def test_unavailable_other_and_cancel_are_not_permission_to_reply(inbox):
    request,_ = inbox
    thread = uuid4().hex
    ask(request,"Show shipment updates for PO 900",thread)
    assert "Choose" in ask(request,"Open the other one and draft a reply",thread)["answer"]
    assert "Cleared" in ask(request,"never mind",thread)["answer"]
    for prompt in ("open the first one","draft a reply","what did it link to?"):
        response = ask(request,prompt,thread)
        assert "Choose" in response["answer"] and "00900" not in response["answer"],response
        assert not any(item.get("case_id") for item in response.get("navigation",[]))


def test_stale_atlas_ticket_and_different_customer(studio_orders):
    request = studio_orders
    wrong = ingest(request,"Delivery question","What is the status of order SD-177?")
    own = ingest(request,"Order timing","What is the status of order SD-77?")
    thread = uuid4().hex
    result = ask(request,"Show me my inbox",thread)
    numbers = {link.get("case_id"):i for i,link in enumerate(result["navigation"],1)}
    mine = ask(request,f"open {numbers[own]} and draft a reply",thread)
    assert "OWN-12345" in mine["answer"] and "OTHER-9988" not in mine["answer"]
    theirs = ask(request,"open the other one and draft a reply",thread)
    assert "OWN-12345" not in theirs["answer"] and "OTHER-9988" not in theirs["answer"]
    with atlas.database(request) as db:
        row = atlas.ticket(db,wrong)
        assert not row["reply"] and not atlas.ticket(db,own)["reply"]
    atlas.file_ticket(request,wrong,"Trash",row["version"])
    stale = ask(request,"draft a reply",thread)
    assert "Trash" in stale["answer"] and not stale.get("navigation")


def test_invoice_readiness_matches_actual_board_and_never_sends(invoice):
    request,job = invoice
    request.session["active_platform"] = "pds"
    def row():
        return next(r for r in board.rows(request) if r["job_id"]==job["id"])
    assert "1 to prepare" in ask(request,"Show draft invoices")["answer"]
    board.prepare(request,"invoice",job["id"],row()["revision"])
    for prompt in ("What is ready to email?","Send all ready invoices and estimates", "Which invoices are ready to send?"):
        result = ask(request,prompt)
        assert "1 ready for email review" in result["answer"] and "Nothing sent" in result["answer"]
        assert result["navigation"][0]["target"]=="billing_board"
    assert not request.app.state.documents_store.list_indexed_documents() and row()["email_ready"]


@pytest.mark.parametrize("message",[
    "Do not send an update on PO 900","Where is the Atlas shipment?",
    "How do I create a purchase order?", "What are the shipping rates?",
    "What is the shipping address?", "Show the shipping emails from Valley",
    "Find an installation manual for PO-900", "Where is tracking number 5553889?",
    "What is the schedule for this shipment?", "Update the status of PO 900",
])
def test_no_hijacking_manuals_other_platform_writes_and_unrelated_lookups(message):
    assert purchasing.query(message,'pds') is None


def test_cross_topic_settings_turn_cannot_reuse_recipient(inbox):
    request,_ = inbox
    thread = uuid4().hex
    ask(request,"PO 900 status",thread)
    ask(request,"Open my accounting settings",thread)
    response = ask(request,"draft a reply",thread)
    assert "Choose" in response["answer"] and "00900" not in response["answer"]
    assert not any(n.get("case_id") for n in response.get("navigation",[]))


def test_real_bill_link_requires_verified_record_not_just_a_printed_reference(inbox):
    from test_sdc_atlas_inbox_772 import BILL

    request,_ = inbox
    platform = request.session["active_platform"]
    submit(request,platform,BILL.replace("201","00900"),"Your vendor invoice")
    submit(request,platform,"Invoice # P-994\nPO # PO-55900\nAmount due $30.00","Supplier bill missing dates")
    for prompt in ["Show filed supplier bills","What bills got filed?", "Was the bill linked to PO 900?"]:
        result = ask(request,prompt)["answer"]
        assert "Your vendor invoice" in result and "Supplier bill missing dates" not in result,result
        assert "Shipment update" not in result
    for prompt in ["Show the supplier bills in my inbox","Which bills need my attention?"]:
        result = ask(request,prompt)["answer"]
        assert "Your vendor invoice" not in result and "Shipment update" not in result,result
        assert "Supplier bill missing dates" in result,result
    prompt = "Which supplier bills are linked to purchase orders?"
    if platform=="pds":
        request.session.pop("accounting_pin_user",None)
        assert "Unlock" in ask(request,prompt)["answer"]
        request.session["accounting_pin_user"]=str(request.state.auth_user["id"])
    response = ask(request,prompt)["answer"]
    assert "Your vendor invoice" in response and "Supplier bill missing dates" not in response,response
    assert "PO-00900" in response and "55900" not in response


def test_ambiguous_order_set_and_mixed_document_types(inbox):
    request,_ = inbox
    for prompt in ("PO 900, PO 55900","What about PO 900 vs PO-00901?", "Where is PO 900 or 55900?"):
        assert "Which single" in ask(request,prompt)["answer"]
    response = ask(request,"Where is the packing slip for PO 900?")["answer"]
    assert "Packing slips" in response and "0 messages" in response and "Shipment update" not in response
    response = ask(request,"What did we receive on PO 900?")["answer"]
    assert "PO-00900" in response and "Technical Library" not in response


def test_old_atlas_link_cannot_transfer_to_a_replacement_number(req):
    path = workspaces.location(req,"sdc","purchase_orders")
    po = dict(id="old",vendor="Valley Lumber",po_number="PO-201")
    workspaces.save(path,[po])
    submit(req,"sdc","Supplier: Valley Lumber\nPO # PO-201\nTracking number: Z4125","Your order shipped")
    thread = uuid4().hex
    assert "Linked" in ask(req,"PO 201 status",thread)["answer"]
    workspaces.save(path,[dict(po,id="replacement")])
    assert "No verified PO" in ask(req,"What did it link to?",thread)["answer"]
    assert "Linked" not in ask(req,"PO 201 status",thread)["answer"]


def test_no_result_does_not_reuse_old_recipient(inbox):
    request,_ = inbox
    thread = uuid4().hex
    ask(request,"PO 900 status",thread)
    ask(request,"PO 3001 status",thread)
    result=ask(request,"draft a reply",thread)
    assert "Which inquiry" in result["answer"] or "Choose" in result["answer"],result
    assert not any(r.get("case_id") for r in result.get("navigation",[]))
