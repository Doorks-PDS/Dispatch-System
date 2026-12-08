import secrets
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import HTTPException
from app.routers import pds_scheduling
from app.services import pds_quick_read, pds_qbwc, pds_quickbooks_bridge as qb, pds_quickbooks_purchase_orders as orders
from test_crew_mail_646 import office
from test_pds_office_workflows_617 import setup


@pytest.mark.parametrize("role", ["tech","technician","lead","hybrid","office","office_admin"])
@pytest.mark.parametrize("login_on_visit", [False, True])
def test_assigned_employee_gets_personal_schedule(office, role, login_on_visit):
    employee = dict(id="staff-eric", name="Eric QA", role=role, email="eric@example.test", login_user_id="login-eric")
    office.employees.append(employee)
    office.req.app.state.users_store.list_users().append(dict(employee, id="login-eric", role="tech" if role=="technician" else role))
    ident = "login-eric" if login_on_visit else "staff-eric"
    a,b = office.jobs
    a.update(assigned_employee_ids=[ident],assigned_technician_ids=["staff-eric"],technician_notes={ident:"Bring hinges."})
    b.update(assigned_employee_ids=[],assigned_lead_id="")
    rows = office.send()
    assert len(rows)==1 and rows[0]["status"]=="Submitted"
    message, = office.envelopes
    assert message["to"]==["eric@example.test"] and "Bring hinges." in message["text"]
    assert message["text"].count("Bring hinges.")==1
    assert office.send()[0]["status"]!="Submitted" and len(office.envelopes)==1


def test_unlinked_employee_unavailable_for_new_assignment(tmp_path):
    req, jobs, employees = setup(tmp_path)
    employees.append(dict(id="helper",name="New Hire",role="technician",email="new@example.test"))
    jobs[0].update(assigned_employee_ids=[], assigned_technician_ids=["helper"],address="135 Pine St")
    row = next(j for j in pds_scheduling.office_week(req,"2026-11-30")["jobs"] if j["id"]==jobs[0]["id"])
    assert row["address"]=="135 Pine St" and "New Hire" not in row["assigned_names"]
    with pytest.raises(HTTPException) as exc:
        pds_scheduling._person(req,"helper")
    assert exc.value.status_code==404


@pytest.mark.parametrize("choice, expected", [(1,"Replaced the closer."),(30,"Arrived on site."),("invented","Arrived on site.")])
def test_quick_read_selects_only_saved_words(monkeypatch,choice,expected):
    monkeypatch.setenv("OPENAI_API_KEY",secrets.token_hex(20))
    response=Mock()
    import json
    response.json.return_value={"output":[{"content":[{"type":"output_text","text":json.dumps({"Field notes":choice})}]}]}
    monkeypatch.setattr(pds_quick_read.httpx,"post",lambda *a,**kw: response)
    result=pds_quick_read.quick_read({"description":"Closer leaks.","completion_forms":[{"tech_notes":"Arrived on site. Replaced the closer.","recommendations":"Reinspect the frame."}]})
    assert {r["label"]:r["text"] for r in result}=={"Requested work":"Closer leaks.","Field notes":expected,"Recommendation":"Reinspect the frame."}


@pytest.mark.parametrize("kind,prefix", [("invoice","invoice"),("po","supplier_po")])
@pytest.mark.parametrize("phase,updates,receipt", [
    ("Ready for handoff",{},{}), ("Needs document review",{"ready":False},{}),
    ("Review items and queue",{"handoff_status":"prepared_for_review"},{}),
    ("With Web Connector",{},{"state":"queued"}), ("Check posting activity",{},{"state":"uncertain"}),
    (None,{},{"state":"created"}),(None,{"quickbooks_number":"123"},{}),
    ("match",{"matched_account":""},{}),
])
def test_moses_quickbooks_bin(monkeypatch,kind,prefix,phase,updates,receipt):
    row={"number":"A1","ready":True,"matched_account":"Example","handoff_status":"not_prepared",**updates}
    monkeypatch.setattr(qb,"preview",lambda req:{"edition":"desktop","invoices":[row] if kind=="invoice" else []})
    monkeypatch.setattr(orders,"preview",lambda req:{"purchase_orders":[row] if kind=="po" else []})
    monkeypatch.setattr(pds_qbwc,"status",lambda req:{"postings":{prefix+":A1":receipt}})
    result=qb.job_flow_queue(None)
    if phase is None:
        assert result=={"items":[],"count":0}
    else:
        if phase=="match":phase="Needs customer match" if kind=="invoice" else "Needs vendor match"
        assert result["count"]==1 and result["items"][0]["phase"]==phase


def test_quickbooks_queue_respects_admin_access():
    req=SimpleNamespace(state=SimpleNamespace(auth_user={"id":"staff"},auth_role="office"),session={"active_platform":"pds"})
    with pytest.raises(HTTPException) as error:
        qb.job_flow_queue(req)
    assert error.value.status_code==403


@pytest.mark.parametrize("variant,expected", [
    ("exact",1),("receipt first",1),("wrong card",0),("wrong amount",0),("different vendor",0),
    ("same card without number",1),("no identifying number",0),("ambiguous receipts",0),
    ("ambiguous charges",0),("manually unlinked",0),("deleted receipt",0),("refund",0),
])
def test_exact_statement_links(variant,expected):
    from app.services.pds_receipt_lines import link_exact_receipts
    receipt=dict(id="r",date="2026-12-01",amount=43.25,vendor="Parts Store",card_last4="1234",receipt_number="x900")
    charge={**receipt,"vendor":"PARTS STORE"}
    receipts=[receipt];statements=[{"transactions":[charge]}]
    if variant=="wrong card":charge["card_last4"]="0000"
    if variant=="wrong amount":charge["amount"]=43
    if variant=="different vendor":charge["vendor"]="Other store"
    if variant=="same card without number":charge["receipt_number"]=""
    if variant=="no identifying number":charge.update(receipt_number="",card_last4="")
    if variant=="ambiguous receipts":receipts.append({**receipt,"id":"r2"})
    if variant=="ambiguous charges":statements.append({"transactions":[dict(charge)]})
    if variant=="manually unlinked":charge["receipt_link_suppressed"]=True
    if variant=="deleted receipt":receipt["deleted_at"]="2026-12-02"
    if variant=="refund":charge["category"]="Refund / Credit"
    if variant=="receipt first":assert link_exact_receipts([],receipts)==0
    assert link_exact_receipts(statements,receipts)==expected
    assert bool(charge.get("matched_receipt_id"))==bool(expected)
    assert link_exact_receipts(statements,receipts)==0


@pytest.mark.parametrize("kind",["glass","hollow-metal","storefront"])
def test_dimensioned_pdf_fields(kind):
    from app.routers.pds_takeoffs import _template
    from pypdf import PdfReader
    from io import BytesIO
    pdf=PdfReader(BytesIO(_template(kind)))
    assert len(pdf.pages)==2
    fields=pdf.get_fields()
    if kind=="glass":assert {"diagram_glass_width","diagram_glass_height"} <= fields.keys()
    else:assert {"diagram_width","diagram_height","diagram_hinge_top","diagram_hinge_middle","diagram_hinge_bottom","diagram_lock_center"} <= fields.keys()
    assert "OPENING MEASUREMENTS" in pdf.pages[1].extract_text()


@pytest.mark.parametrize("receipt_first", [False, True])
def test_automatic_receipt_links_persist_across_arrival_order(tmp_path, receipt_first):
    import asyncio
    import json
    from app.routers import accounting, receipts
    req = SimpleNamespace(session={"active_platform": "pds", "accounting_pin_user": "a"},
        state=SimpleNamespace(auth_user={"id": "a"}, auth_role="office_admin"),
        app=SimpleNamespace(state=SimpleNamespace(data_dir=tmp_path)))
    charge = {"vendor":"Fastener Shop", "receipt_number":"Q225", "date":"2026-12-01", "amount":28.75}
    from fastapi import UploadFile
    from io import BytesIO
    async def upload():
        return (await receipts.create_receipt(req,date=charge["date"],employee="Fixture",vendor=charge["vendor"],
            amount=charge["amount"],receipt_number=charge["receipt_number"],card_last4="",notes="",
            category="Other",document_type="Receipt",job_number="",customer="",stock_reference="",po_number="",
            file=UploadFile(BytesIO(b"%PDF-1.4 fixture"),filename="receipt.pdf"),expense_lines="[]"))["item"]["id"]
    if receipt_first:
        rid=asyncio.run(upload())
    async def save_statement():
        return {"transactions":[charge]}
    req.json = save_statement
    stored = asyncio.run(accounting.create("statements", req))["item"]
    if not receipt_first:
        assert not stored["transactions"][0]["matched_receipt_id"]
        rid=asyncio.run(upload())
    rows = accounting.read(accounting.paths(req), "statements")
    match = rows[0]["transactions"][0]
    assert match["matched_receipt_id"] == rid
    async def remove_match():
        return {"expected":match, "changes":{"matched_receipt_id":""}}
    req.json = remove_match
    asyncio.run(accounting.change_charge(stored["id"], 0, req))
    accounting.reconcile_receipts(req)
    assert not list(accounting.expenses.links(accounting.read(accounting.paths(req), "statements")))


def test_spoken_takeoff_preserves_fractions_from_fenced_model_response(monkeypatch):
    import asyncio
    import httpx
    from app.routers import pds_takeoffs
    req = SimpleNamespace(state=SimpleNamespace(auth_user={"id":"field"}),session={"active_platform":"pds"})
    client = httpx.AsyncClient
    def response(request):
        assert "7 1/8" in request.content.decode()
        return httpx.Response(200,json={"output":[{"content":[{"type":"output_text","text":
            '```json\n{"hinge_top":"7 1/8 in","lock_center":"39 in"}\n```'}]}]})
    monkeypatch.setenv("OPENAI_API_KEY", secrets.token_hex(20))
    monkeypatch.setattr(pds_takeoffs.httpx,"AsyncClient",
        lambda **kw:client(transport=httpx.MockTransport(response),**kw))
    fields=asyncio.run(pds_takeoffs.extract_takeoff(req, None, "Top hinge 7 1/8 in, lock center 39 in."))["fields"]
    assert fields["hinge_top"]=="7 1/8 in" and fields["lock_center"]=="39 in"
    assert fields["hinge_middle"]==""



@pytest.mark.parametrize("path,renew", [("/reports",False),("/ui",True)])
def test_background_records_keep_the_selected_workspace(path, renew):
    from fastapi import FastAPI, Request, Response
    from fastapi.testclient import TestClient
    from app.services.workspace_session import WorkspaceSessionMiddleware

    service=FastAPI()
    service.add_middleware(WorkspaceSessionMiddleware, secret_key=secrets.token_bytes(32))
    @service.post("/switch/{workspace}")
    def select(workspace:str,request:Request):
        request.session["active_platform"]=workspace
        return workspace
    @service.get("/reports")
    @service.get("/ui")
    def read(request:Request,response:Response):
        response.set_cookie("layout", "compact")
        return request.session["active_platform"]
    @service.post("/logout")
    def signout(request:Request):
        request.session.clear()
    with TestClient(service) as client:
        assert client.post("/switch/pds").headers.get("set-cookie")
        report=client.get(path)
        assert report.json()=="pds"
        cookies=report.headers.get_list("set-cookie")
        assert any(c.startswith("layout=") for c in cookies)
        assert any(c.startswith("session=") for c in cookies)==renew
        assert client.post("/switch/sdc").headers.get("set-cookie")
        assert client.get("/reports").json()=="sdc"
        assert "expires=" in client.post("/logout").headers["set-cookie"]
