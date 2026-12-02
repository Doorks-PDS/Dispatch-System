import io
import json

import pytest
from fastapi import HTTPException
from PIL import Image

from app.routers import doorks_assistant as chat, pds_purchase_orders as po
from app.services import moses_chat_files as files, pds_supplier_quote_needs as quotes, pds_trade_terms as terms
from app.services.crm_store import CRMStore
from app.services.moses_delivery_intake import inbox
from test_pds_conversation_615 import Conversation, ctx


def turn(c, words, attachment=""):
    payload=c.payload(words)
    payload.task_context.attachment_id=attachment
    result=chat.chat(payload,c.r)
    c.version=result.get("task_version",c.version)
    return result


def photo(c):
    raw=io.BytesIO()
    Image.new("RGB",(24,24)).save(raw,format="JPEG")
    return files.save(c.r,c.thread,"slip.jpg",raw.getvalue())["id"]


def setup_orders(r,j,count=1,lines=None):
    r.app.state.calendar_store.update_job(j["id"],{"status":"Parts on Order"})
    path,_=po._paths(r)
    orders=[dict(id=f"order{i}",po_number=f"PO-0000{i}",quantity=2,job_id=j["id"],
        customer=j["customer"],work_order_number=j["job_number"],vendor="Hardware Supply",status="Ordered",
        line_items=json.dumps(lines) if lines else "") for i in range(1,count+1)]
    po._write(path,orders)


@pytest.mark.parametrize("phrase",["replace RSD","replace the R S D","replace the R.S.D.","replace the rolling steel door","replace two RSDs"])
def test_rsd_whole_assembly(phrase):
    assert quotes.assemblies(phrase)==["Rolling steel door"]


@pytest.mark.parametrize("phrase",["adjust RSD limits","replace RSD limit switch","Do not replace RSD","replace RSD bottom bar","replace X-RSD-120","replace RSD-301","replace a closer on the RSD","replace R.S.D. spring"])
def test_rsd_components_and_ids(phrase):
    assert quotes.assemblies(phrase)==[]


def test_terminology_and_ratings(ctx):
    r,j=ctx
    employees=r.app.state.employees_store.list()
    employees[0]["scheduling_profile"]={"ratings":{"Roll Up":8}}
    employees[1]["scheduling_profile"]={"ratings":{"Roll Up":9}}
    r.app.state.timeoff_store.create_item({"employee_name":"Drew Jones","start_date":"2026-12-08","end_date":"2026-12-08","status":"Approved"})
    c=Conversation(r)
    assert "rolling steel door" in turn(c,"What does RSD stand for?")["answer"]
    result=turn(c,"Who can handle the RSD on 2026-12-08?")["answer"]
    assert "Drew Hill" in result and "Drew Jones" not in result
    assert terms.families("rolling grille")==["Roll Up"]
    assert terms.families("sectional door")==[]


def test_directory_and_cancel(ctx):
    r,j=ctx;r.app.state.crm_store=CRMStore(r.app.state.data_dir)
    c=Conversation(r)
    preview=turn(c,"Add a customer named Red Door Co, email orders@example.net, terms Net 30")
    assert preview["task_decision"] and "orders@example.net" in preview["answer"]
    assert "Saved" in turn(c,"yes")["answer"]
    row=next(x for x in r.app.state.crm_store.list_customers() if x["company_name"]=="Red Door Co")
    assert row["payment_terms"]=="Net 30" and row["email"]=="orders@example.net" and row["address"]==""
    turn(c,"Add a contact Sam Blue at Red Door Co, phone 760-555-0101")
    turn(c,"yes")
    assert r.app.state.crm_store.list_contacts(customer_id=row["id"])[0]["name"]=="Sam Blue"
    assert turn(c,"Add a supplier")["active_task"]
    assert "Canceled" in turn(c,"cancel this task")["answer"]
    assert "waiting" in turn(c,"yes")["answer"]
    for kind in ["supplier","vendor"]:
        turn(c,f"Add a {kind} named West Shop")
        assert "Saved West Shop" in turn(c,"yes")["answer"]
    assert po.list_suppliers(r)["items"][0]["name"]=="West Shop"
    assert po.service_vendors(r)["items"][0]["name"]=="West Shop"


def test_attach_file_scope_and_once(ctx):
    r,j=ctx
    c=Conversation(r,j["id"]);key=photo(c)
    other=Conversation(r,j["id"])
    with pytest.raises(HTTPException):
        turn(other,"Attach this document",key)
    ans=turn(c,"Attach this document",key)
    assert j["job_number"] in ans["answer"]
    yes=c.payload("yes")
    for _ in range(2):
        chat.chat(yes,r)
    assert len(r.app.state.calendar_store.get_job(j["id"])["attachments"])==1
    with pytest.raises(HTTPException):
        files.save(r,c.thread,"fake.pdf",b"unreadable")


def test_partial_complete_other_po_and_schedule(ctx,monkeypatch):
    r,j=ctx;monkeypatch.setenv("MOSES_RECEIVING_ACTIONS_ENABLED","true")
    setup_orders(r,j,2)
    c=Conversation(r)
    for number,slip,count,ready in [(1,"S100",1,False),(1,"S101",1,False),(2,"S102",2,True)]:
        preview=turn(c,f"I received a package PO-0000{number}, slip {slip}, received {count}.")
        assert preview.get("task_decision"),preview
        assert ("release job" in preview["answer"])==ready
        done=turn(c,"yes")
        assert "Recorded" in done["answer"],done
        assert r.app.state.calendar_store.get_job(j["id"])["status"]==("Dispatch" if ready else "Parts on Order")
    response=turn(c,done["task_choices"][0]["text"])
    assert "What day" in response["answer"],response
    response=turn(c,"2026-12-08 with Drew Hill second job")
    assert "Drew Hill" in response["answer"] and response.get("task_decision"),response
    done=turn(c,"yes")
    assert "Scheduled" in done["answer"],done
    assert r.app.state.calendar_store.get_job(j["id"])["schedule_visits"][0]["order"]=="2"


def test_staff_slip_to_inbox_then_office(ctx,monkeypatch):
    r,j=ctx
    monkeypatch.setenv("MOSES_RECEIVING_ACTIONS_ENABLED","true")
    setup_orders(r,j)
    r.state.auth_role="tech";r.state.auth_user={"id":"u-d","name":"Drew Hill"}
    c=Conversation(r)
    assert "Attach" in turn(c,"A package just arrived")["answer"]
    key=photo(c)
    monkeypatch.setattr(files,"slip_fields",lambda *args:dict(po="PO-00001",reference="S984",lines=[{"part":"A","shipped":2}]))
    result=turn(c,"Attach this document",key)
    assert "office receiving inbox" in result["answer"]
    turn(c,"yes")
    assert not po._receive_events(r,"pds")
    r.state.auth_user={"id":"u-j","name":"Office"};r.state.auth_role="office_admin"
    admin=Conversation(r)
    queue=turn(admin,"Review deliveries")
    preview=turn(admin,queue["task_choices"][0]["text"])
    assert preview.get("chat_evidence")==key and "release job" in preview["answer"],preview
    assert "ready to dispatch" in turn(admin,"yes")["answer"]
    assert len(po._receive_events(r,"pds"))==1
    assert len(r.app.state.calendar_store.get_job(j["id"])["attachments"])==1
    assert "empty" in turn(admin,"Review deliveries")["answer"]


def test_changed_order_and_multiline_slip(ctx,monkeypatch):
    r,j=ctx;monkeypatch.setenv("MOSES_RECEIVING_ACTIONS_ENABLED","true")
    setup_orders(r,j,lines=[{"item":"A1","quantity":1},{"item":"B2","quantity":2}])
    c=Conversation(r)
    res=turn(c,"Received a package PO-00001, slip S32, received 3")
    assert "line-by-line" in res["answer"] and "inbox" in res["answer"]
    key=photo(c)
    monkeypatch.setattr(files,"slip_fields",lambda *x:dict(po="PO-00001",reference="S32",lines=[{"part":"A1","shipped":1},{"part":"B2","shipped":2}]))
    assert turn(c,"Attach this document",key).get("task_decision")
    po.receive_po("pds","order1",po.ReceiveInput(quantity=1,reference="Other",request_id="previous"),r)
    turn(c,"yes")
    assert len(po._receive_events(r,"pds"))==1
    assert r.app.state.calendar_store.get_job(j["id"])["status"]=="Parts on Order"


def test_pdf_printed_labels_without_model(ctx):
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject,DictionaryObject,NameObject
    r,j=ctx;c=Conversation(r)
    writer=PdfWriter()
    page=writer.add_blank_page(width=600,height=600)
    font=DictionaryObject({NameObject("/Type"):NameObject("/Font"),NameObject("/Subtype"):NameObject("/Type1"),NameObject("/BaseFont"):NameObject("/Helvetica")})
    page[NameObject("/Resources")]=DictionaryObject({NameObject("/Font"):DictionaryObject({NameObject("/F1"):writer._add_object(font)})})
    stream=DecodedStreamObject()
    stream.set_data(b"BT /F1 12 Tf 20 550 Td 20 TL (PO: 0042) Tj T* (Packing slip: S512) Tj T* (SKU: DS-22 | shipped: 2) Tj T* (Ordered: 40) Tj ET")
    page[NameObject("/Contents")]=writer._add_object(stream)
    binary=io.BytesIO();writer.write(binary)
    meta=files.save(r,c.thread,"original.pdf",binary.getvalue())
    _,dest=files.read(r,meta["id"],c.thread)
    fields=files.slip_fields(meta,dest)
    assert fields=={"po":"PO-0042","reference":"S512","lines":[{"part":"DS-22","shipped":2}]}


def test_partial_multiline_receipts_check_each_sku(ctx,monkeypatch):
    r,j=ctx;monkeypatch.setenv("MOSES_RECEIVING_ACTIONS_ENABLED","true")
    setup_orders(r,j,lines=[{"item":"A1","quantity":1},{"item":"B2","quantity":2}])
    c=Conversation(r)
    for part,count,slip,expected in [("A1",1,"D10",False),("B2",2,"D11",True)]:
        key=photo(c)
        monkeypatch.setattr(files,"slip_fields",lambda *args:dict(po="PO-00001",reference=slip,lines=[{"part":part,"shipped":count}]))
        preview=turn(c,"I received a package",key)
        assert ("release job" in preview["answer"])==expected,preview
        result=turn(c,"yes")
        assert "Recorded" in result["answer"]
        assert r.app.state.calendar_store.get_job(j["id"])["status"]==("Dispatch" if expected else "Parts on Order")


def test_side_question_cannot_approve_paused_customer(ctx,monkeypatch):
    r,j=ctx;r.app.state.crm_store=CRMStore(r.app.state.data_dir)
    c=Conversation(r)
    turn(c,"Add a customer named Bluebird")
    monkeypatch.setattr(chat,"_chat_answer",lambda *args:{"answer":"One item."})
    side=turn(c,"How many van stock items?")
    assert side["task_choices"] and not side.get("task_decision")
    assert "no chat task" in turn(c,"yes")["answer"].lower()
    assert turn(c,side["task_choices"][0]["text"])["task_decision"]
    turn(c,"cancel this task")
    assert not any(v.get("company_name")=="Bluebird" for v in r.app.state.crm_store.list_customers())


@pytest.mark.parametrize("term",["KD frame","SVR","CVR","inactive leaf","OHC","IGU","RHR"])
def test_hardware_question_is_independent_of_scheduling(term):
    assert terms.glossary_question("What does "+term+" mean?")
    if term!="IGU":
        assert not terms.families(term)


def test_discard_side_task_and_stale_yes(ctx,monkeypatch):
    r,j=ctx;r.app.state.crm_store=CRMStore(r.app.state.data_dir)
    c=Conversation(r)
    turn(c,"Add a customer named Bluebird")
    old=c.payload("yes")
    calls=[]
    def answer(query,*args):
        calls.append(query.message)
        return {"answer":"One."}
    monkeypatch.setattr(chat,"_chat_answer",answer)
    result=turn(c,"How many parts are in inventory?")
    chat.chat(old,r)
    assert calls==["How many parts are in inventory?"]
    assert "Canceled" in turn(c,result["task_choices"][1]["text"])["answer"]
    assert "waiting" in turn(c,"yes")["answer"]
