import json
from types import SimpleNamespace
import pytest
from fastapi import HTTPException
from app.services import pds_moses_batch as board, pds_supplier_quote_needs as flags
from app.services import pds_po_estimate_parts as orders
from app.services.pricing_store import PricingStore
from test_pds_conversation_615 import ctx
from test_pds_po_estimate_parts_718 import DOC, JOB, LINE, PART


@pytest.fixture
def invoice(ctx,monkeypatch):
    req,job=ctx
    s=req.app.state
    s.crm_store=SimpleNamespace(list_customers=lambda:[{"id":"customer1","company_name":job["customer"],"invoice_email":"ap@example.test"}])
    s.pricing_store=PricingStore(s.project_root)
    s.calendar_store.update_job(job["id"],dict(status="Complete",customer_id="customer1"))
    s.calendar_store.add_completion_form(job["id"],dict(form_kind="completion",date="2026-12-07",door_type="Storefront",
        technician_name="Field A",time_in="08:00",time_out="10:00",tech_notes="Adjusted the closer and verified the door closed.",parts_used="None"))
    monkeypatch.setattr(board,"qb_link",lambda *_:{"list_id":"sample"})
    return req,job


def test_prepare_no_number_then_selective_delivery(invoice,monkeypatch):
    req,job=invoice
    def row():return next(r for r in board.rows(req) if r["job_id"]==job["id"])
    first=row();assert first["bucket"]=="To prepare"
    packet=board.prepare(req,"invoice",job["id"],first["revision"])
    assert packet["editor"]["work"].startswith("Invoice Includes -")
    assert {i["code"] for i in packet["editor"]["items"]}=={"LABOR","TRIP","FUEL"}
    assert req.app.state.documents_store.list_indexed_documents()==[]
    draft=row()
    assert draft["draft"] and draft["email_ready"],draft
    assert board.prepare(req,"invoice",job["id"],draft["revision"])["save_key"]==packet["save_key"]
    board.save(req,"invoice",job["id"],draft["revision"],{"work":"Invoice Includes - Adjusted entrance door"},True)
    with pytest.raises(HTTPException):board.save(req,"invoice",job["id"],draft["revision"],{"work":"stale"},False)
    draft=row()
    rec={"to_recipients":["ap@example.test"],"cc_recipients":[],"job_id":job["id"],"subject":"Invoice","send_enabled":True,"billing_review":{"current":"ap@example.test"}}
    snap={"job_id":job["id"],"kind":"invoice","number":"JS00000","to":"ap@example.test","subject":"Invoice","to_recipients":["ap@example.test"],"cc_recipients":[]}
    monkeypatch.setattr(board.mail,"preview",lambda *a:rec)
    monkeypatch.setattr(board.mail,"_snapshot",lambda req,kind,n,recipients:{**snap,"number":n})
    def propose(req,kind,n,audience):
        current={**snap,"number":n}
        board.mail._file(req).write_text(json.dumps([{"id":"review","state":"pending","snapshot":current,"fingerprint":board.mail._fingerprint(current)}]))
        return {"proposal":{"id":"review"}}
    monkeypatch.setattr(board.mail,"propose",propose)
    sends=[]
    monkeypatch.setattr(board.mail,"decide",lambda *args:sends.append(args) or {"sent":True})
    result=board.email_review(req,"invoice",job["id"],"",draft["revision"])
    assert len(req.app.state.documents_store.list_indexed_documents())==1 and not sends
    with pytest.raises(HTTPException):board.send(req,"invoice",job["id"],result["number"],result["id"],"0"*64)
    assert board.send(req,"invoice",job["id"],result["number"],result["id"],result["fingerprint"])["sent"]
    monkeypatch.setattr(board,"qb_link",lambda *_:None)
    with pytest.raises(HTTPException):board.send(req,"invoice",job["id"],result["number"],result["id"],result["fingerprint"])
    assert len(sends)==1


def test_no_input_and_supplier_holds(invoice,monkeypatch):
    req,job=invoice;s=req.app.state.calendar_store
    j=s.create_job({"customer":"Subcontract","kind":"dispatch","date":"2026-12-07"});s.update_job(j["id"],{"status":"Complete"})
    sub=next(r for r in board.rows(req) if r["job_id"]==j["id"]);assert sub["bucket"]=="Needs field notes" and not sub["email_ready"]
    s.update_job(job["id"],{"status":"Quote"})
    s.add_completion_form(job["id"],{"form_kind":"completion","date":"2026-12-07","technician_name":"Field A","time_in":"08:00","time_out":"10:00","door_type":"Other","recommendations":"Replace the hollow metal door and frame.","parts_required":"two special hinges"})
    row=next(r for r in board.rows(req) if r["job_id"]==job["id"])
    board.prepare(req,"estimate",job["id"],row["revision"])
    row=next(r for r in board.rows(req) if r["job_id"]==job["id"])
    assert not row["email_ready"] and any("Hollow metal door" in v for v in row["issues"])
    with pytest.raises(HTTPException):board.email_review(req,"estimate",job["id"],"",row["revision"])
    req.state.auth_role="tech"
    with pytest.raises(HTTPException):board.rows(req)


@pytest.mark.parametrize("scope,flag",[("Replace hollow metal door exit device",False),
    ("Replace the exit device on a hollow metal door",False),("Replace the hollow metal door frame",True),
    ("Adjust the rolling security grille",False),("Replace the security grille",True),
    ("Replace gate hinges",False),("Replace the storefront door closer",False),("Replace cracked glass",True)])
def test_specific_supplier_scope(scope,flag):
    assert bool(flags.assemblies(scope))==flag


def test_job_and_sales_estimate_scope():
    sales={**DOC,"job_id":"","job_number":"","number":"RE002"}
    foreign={**sales,"number":"RE003","customer":"Someone else"}
    wrong_job={**DOC,"number":"RE004","job_id":"other"}
    docs=[DOC,sales,foreign,wrong_job]
    use=lambda target:orders.approved_parts(target,[JOB],docs,{},[PART],include_sales=True)
    assert [(r["number"],r["source"]) for r in use(JOB)]==[("RE001","job"),("RE002","sales")]
    assert {r["number"] for r in use(None)}=={"RE002","RE003"}
    assert all(l["supplier_rate"]=="24.50" for r in use(JOB) for l in r["lines"])


def test_chat_routes_multistep_requests_without_sending():
    result=board.chat_intent("When I come in, pull up those six invoices, leave the one with no notes in draft, and check the estimates waiting on supplier pricing.","office")
    assert result["read_only"] and {n["kind"] for n in result["navigation"]}=={"estimate","invoice"}
    assert board.chat_intent("Prepare invoice for job 1226-24","office") is None
    assert board.chat_intent("Send all the invoices","tech") is None


def test_source_changes_and_missing_qb_hold_drafts(invoice,monkeypatch):
    req,job=invoice
    def current():return next(r for r in board.rows(req) if r["job_id"]==job["id"])
    draft=board.prepare(req,"invoice",job["id"],current()["revision"])
    before=current()
    req.app.state.calendar_store.update_job(job["id"],{"description":"Updated repair scope"})
    assert not current()["email_ready"]
    with pytest.raises(HTTPException):board.save(req,"invoice",job["id"],before["revision"],draft["editor"],True)
    board.save(req,"invoice",job["id"],current()["revision"],draft["editor"],True)
    assert current()["email_ready"]
    monkeypatch.setattr(board,"qb_link",lambda *_:None)
    assert not current()["email_ready"] and not current()["qb"]


def test_known_estimated_labor_and_ambiguous_time(invoice):
    req,job=invoice
    def estimate(hours):
        form={"form_kind":"recommendation","recommendations":"Adjust entry door closer and test closing speed.",
              "time_required":hours,"date":"2026-12-07"}
        return board.build(req,{**job,"recommendation_forms":[form]},"estimate")
    editor,issues=estimate("2 hours single tech")
    assert {l["code"]:l["qty"] for l in editor["items"]}=={"TRIP":1,"FUEL":1,"LABOR":2}
    assert not any("proposed labor" in issue for issue in issues)
    editor,issues=estimate("Maybe a day for two guys")
    assert not editor["items"] and any("proposed labor" in issue for issue in issues)


@pytest.mark.parametrize("text,kinds",[
    ("I have a minute before lunch. Can we go through all the invoices, and leave the one from the subcontractor for later?",{"invoice"}),
    ("Show all of the ready estimates. Don't send anything yet.",{"estimate"}),
    ("Can you pull up the draft board for invoices and estimates? I need to review the supplier pricing.",{"estimate","invoice"}),
    ("Check the six invoices before we send anything.",{"invoice"}),
])
def test_conversational_board_requests(text,kinds):
    result=board.chat_intent(text,"office")
    assert result["read_only"] and {v["kind"] for v in result["navigation"]}==kinds

def test_proposed_hardware_without_parts_and_customer_terms(invoice):
    req,job=invoice
    account=req.app.state.crm_store.list_customers()[0]
    req.app.state.crm_store=SimpleNamespace(list_customers=lambda:[{**account,"payment_terms":"Net 45"}])
    data={**job,"customer_id":account["id"],"recommendation_forms":[{"form_kind":"recommendation",
          "recommendations":"Replace the entry door closer.","time_required":"2 hours single tech","date":"2026-12-07"}]}
    editor,issues=board.build(req,data,"estimate")
    assert editor["terms"]=="Net 45"
    assert any("Confirm proposed material" in issue for issue in issues)
    assert all(line["kind"]!="part" for line in editor["items"])
