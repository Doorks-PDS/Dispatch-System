import json
from datetime import date
from types import SimpleNamespace
import pytest
from fastapi import HTTPException
from app.routers import pds_personal_paperwork as paperwork
from app.services import (moses_po_delivery as mail, pds_sent_orders, pds_employee_work,
                          pds_job_pages, pds_quickbooks_purchase_orders as queue)
from test_moses_po_delivery import setup
from test_moses_dispatch_time_632 import office
from test_moses_schedule_lookup_620 import dispatch
from test_pds_conversation_615 import ctx
from test_pds_document_activity_609 import ctx as november


def purchase(tmp_path, monkeypatch):
    from app.services.calendar_store import CalendarStore
    monkeypatch.setenv("DOORKS_DATA_DIR",str(tmp_path))
    req, path, po = setup(tmp_path, monkeypatch, "pds")
    cal = req.app.state.calendar_store = CalendarStore(tmp_path)
    job = cal.create_job(dict(kind="dispatch", customer="Office trial", date="2026-12-03", job_number="1226-01", status="Dispatch"))
    po.update(job_id=job["id"], work_order=job["job_number"],customer=job["customer"],date="2026-12-03",
              line_items=[dict(item="Closer",quantity=2,rate=125)])
    path.write_text(json.dumps([po]))
    req.state.auth_user.update(name="Sender",role="office_admin")
    suppliers=tmp_path/"pds_suppliers/records.json"
    rows=json.loads(suppliers.read_text())
    rows[0]["contact_emails"]="sales@vendor.example; shipping@vendor.example"
    rows.append(dict(id="other", email="other@elsewhere.example"))
    suppliers.write_text(json.dumps(rows))
    req.app.state.users_store=SimpleNamespace(list_users=lambda:[dict(id="me",email="sender@example.com",name="Sender",role="office_admin"),
        dict(id="e2", email="office@example.test",name="Second Employee",role="office")])
    return req, path, po, job


def test_send_to_queue_and_linked_dispatch(tmp_path, monkeypatch):
    req,path,po,job=purchase(tmp_path,monkeypatch)
    contacts=mail.recipients(req,"pds","po1")
    assert contacts["sender"] in contacts["required_cc"]
    emails={r["email"] for r in contacts["choices"]}
    assert {"shipping@vendor.example","office@example.test"} <= emails
    assert "other@elsewhere.example" not in emails
    with pytest.raises(HTTPException):
        mail.propose(req,"pds","po1",["other@elsewhere.example"])
    submitted=[]
    monkeypatch.setattr(mail,"_transmit",lambda snap,pdf:submitted.append((snap,pdf)) or "test-receipt")
    selected=["office@example.test","shipping@vendor.example"]
    pending=mail.propose(req,"pds","po1",selected)["proposal"]
    assert not submitted and set(pending["cc"].split(", ")) >= set(selected+["sender@example.com"])
    result=mail.decide(req,"pds",pending["id"],True)
    assert result["sent"] and not result["followup"] and len(submitted)==1 and submitted[0][1].startswith(b"%PDF")
    assert json.loads(path.read_text())[0]["status"]=="Ordered"
    assert req.app.state.calendar_store.get_job(job["id"])["status"]=="Parts on Order"
    assert queue._rows(req)[po["po_number"]]["ready"]
    with pytest.raises(HTTPException):
        mail.propose(req,"pds","po1",[])
    assert len(submitted)==1


def test_historical_receipt_requires_unchanged_order(tmp_path,monkeypatch):
    req,path,po,job=purchase(tmp_path,monkeypatch)
    receipt=mail.propose(req,"pds","po1")["proposal"]
    ledger=mail._path(req,"pds")
    rows=json.loads(ledger.read_text());rows[0]["state"]="sent";rows[0]["snapshot"].pop("source_hash")
    ledger.write_text(json.dumps(rows))
    assert queue._rows(req)[po["po_number"]]["ready"]
    assert json.loads(path.read_text())[0]["status"]=="Draft"
    po["ship_to"]="Changed after sending";path.write_text(json.dumps([po]))
    assert not queue._rows(req)[po["po_number"]]["ready"]
    po.update(status="Cancelled",ship_to="");path.write_text(json.dumps([po]))
    assert not queue._rows(req)[po["po_number"]]["ready"]


def test_stale_recipients_and_unsigned_sender(tmp_path,monkeypatch):
    req,path,po,_=purchase(tmp_path,monkeypatch)
    pending=mail.propose(req,"pds","po1",["shipping@vendor.example"])["proposal"]
    req.state.auth_user["id"]="other"
    with pytest.raises(HTTPException) as denied:mail.decide(req,"pds",pending["id"],True)
    assert denied.value.status_code==403
    req.state.auth_user["id"]="admin"
    vendors=tmp_path/"pds_suppliers/records.json"
    vendors.write_text(json.dumps([dict(id="vendor1",email="ap@vendor.example")]))
    with pytest.raises(HTTPException) as stale:mail.decide(req,"pds",pending["id"],True)
    assert stale.value.status_code==409
    req.state.auth_user.pop("email")
    with pytest.raises(HTTPException) as missing:mail.propose(req,"pds","po1")
    assert "email to your signed-in" in missing.value.detail


@pytest.mark.parametrize("role", ["office", "office_admin"])
def test_resolve_other_employee(office,monkeypatch,role):
    req,job,_=office;req.state.auth_role=role
    monkeypatch.setattr(paperwork,"office_today",lambda:date(2026,12,3))
    req.app.state.calendar_store.update_job(job["id"],dict(assigned_employee_ids=["d","steven"],date="2026-12-02"))
    def items(who):
        return next((g["tasks"] for g in paperwork.team(req)["groups"] if g["employee_id"]==who),[])
    visit=next(t for t in items("d") if t["kind"]=="form" and t["job_id"]==job["id"])
    body=paperwork.Resolution(employee_id="d",date=visit["date"],visit_id=visit["visit_id"],job_id=visit["job_id"])
    paperwork.did_not_visit(body,req);paperwork.did_not_visit(body,req)
    assert any(t["job_id"]==job["id"] for t in items("steven") if t["kind"]=="form")
    paperwork.out_sick(body,req);paperwork.out_sick(body,req)
    assert not [t for t in items("d") if t["date"]==visit["date"] and t["kind"] in ("form","timecard")]
    record,=paperwork.state(paperwork.initialize(req.app.state.data_dir))["skipped"]
    assert (record["employee_id"],record["recorded_by"])==("d","u-j")
    leave,=json.loads(req.app.state.timeoff_store.path.read_text())["items"]
    assert leave["employee_id"]=="d" and leave["status"]=="pending"
    for restricted in ("lead","tech","hybrid"):
        req.state.auth_role=restricted
        for action in (paperwork.did_not_visit,paperwork.out_sick):
            with pytest.raises(HTTPException) as denied:action(body,req)
            assert denied.value.status_code==403


def test_historical_signoff_and_sent_estimate(office,tmp_path):
    req,job,other=office
    roster=["Erick Garcia Trejo","Stephen Carpenter"]
    for value in ("Erick Garcia Trejo + Additional Techs Onsite","Erick Garcia Trejo + Stephen Carpenter","Erick Garcia Trejo, Stephen Carpenter"):
        assert pds_employee_work.signoff_employee({"completed_by":value},roster)==roster[0]
    req.app.state.legacy_store=SimpleNamespace(records=[dict(id="archive",sent_quote_number="RE8104",customer="Archived")],generation=1)
    req.app.state.calendar_store.update_job(job["id"],{"sent_quote_number":"RE8101"})
    events=tmp_path/"moses_pds_document_delivery_actions.json"
    def receipt(num, state="sent"):
        return dict(state=state,snapshot=dict(workspace="pds",kind="estimate",number=num,job_id=other["id"]))
    events.write_text(json.dumps([receipt("RE8102"),receipt("RE8103","pending")]))
    for query,expected in [("re8101",job["id"]),("RE8102",other["id"]),("re8104","archive")]:
        assert [j["id"] for j in pds_job_pages.history_page(req,query,1)["jobs"]]==[expected]
    assert not pds_job_pages.history_page(req,"RE8103",1)["total"]
    events.write_text(json.dumps([receipt("RE8105")]))
    assert pds_job_pages.history_page(req,"RE8105",1)["total"]==1


def test_original_invoice_retirement_preserves_other_records(tmp_path):
    from app.services.pds_original_invoice import retire, IDENTITY, NUMBER, FILENAME
    docs=SimpleNamespace(index_path=tmp_path/"index.json",dir=tmp_path/"pdfs")
    cal=SimpleNamespace(path=tmp_path/"calendar.json")
    docs.dir.mkdir();(docs.dir/FILENAME).write_bytes(b"old original")
    original={**IDENTITY,"items":[{"qty":1,"rate":175}]}
    other={"number":"JS00002","filename":"JS00002.pdf"}
    kept={"id":"other","job_number":"other","invoice_number":NUMBER}
    job={"id":IDENTITY["job_id"],"job_number":"0326-5","invoice_number":NUMBER}
    def setup(row):
        docs.index_path.write_text(json.dumps({"items":[row,other],"invoice_next":110}))
        cal.path.write_text(json.dumps({"jobs":[job,kept]}))
    setup({**original,"customer":"Other Customer"})
    retire(docs,cal)
    assert len(json.loads(docs.index_path.read_text())["items"])==2
    setup(original)
    retire(docs,cal);retire(docs,cal)
    assert json.loads(docs.index_path.read_text())=={"items":[other],"invoice_next":110}
    assert json.loads(cal.path.read_text())["jobs"]==[{**job,"invoice_number":""},kept]
    backup=tmp_path/"pds_retired_documents"/NUMBER
    assert json.loads((backup/"document.json").read_text())==original
    assert (backup/FILENAME).read_bytes()==b"old original" and not (docs.dir/FILENAME).exists()


@pytest.mark.parametrize("status",["Complete","Done","Cancelled","To Be Invoiced","Invoiced"])
def test_accepted_email_preserves_later_or_cancelled_dispatch(tmp_path,monkeypatch,status):
    req, path, po, job=purchase(tmp_path,monkeypatch)
    calendar=req.app.state.calendar_store
    if status in {"To Be Invoiced","Invoiced"}:
        # Direct import from an older register with a status outside the current editor.
        saved=json.loads(calendar.path.read_text())
        next(r for r in saved["jobs"] if r["id"]==job["id"])["status"]=status
        calendar.path.write_text(json.dumps(saved))
    else:
        calendar.update_job(job["id"],{"status":status})
    monkeypatch.setattr(mail,"_transmit",lambda snap,pdf:"accepted")
    msg=mail.propose(req,"pds","po1")["proposal"]
    assert mail.decide(req,"pds",msg["id"],True)["sent"]
    assert next(r for r in json.loads(calendar.path.read_text())["jobs"] if r["id"]==job["id"])["status"]==status


def test_unconfirmed_po_changes_no_order_or_job(tmp_path,monkeypatch):
    req,path,po,job=purchase(tmp_path,monkeypatch)
    def unconfirmed(*args):raise TimeoutError()
    monkeypatch.setattr(mail,"_transmit",unconfirmed)
    msg=mail.propose(req,"pds","po1")["proposal"]
    assert mail.decide(req,"pds",msg["id"],True)["state"]=="uncertain"
    assert not queue._rows(req)[po["po_number"]]["ready"]
    assert json.loads(path.read_text())[0]["status"]=="Draft"
    assert req.app.state.calendar_store.get_job(job["id"])["status"]=="Dispatch"

def test_november_report_groups_signoffs_and_counts_purchase_orders_once(november):
    data=november
    data.docs.append(dict(type="signoff",filename="sample-signoff.pdf",number="SO-21",
                          completed_by="Jason Brewster + Additional Techs Onsite",created_at="2026-11-14"))
    data.save()
    ledger=data.directory/"moses_pds/moses_po_delivery_actions.json"
    ledger.parent.mkdir(exist_ok=True)
    row=dict(id="po-mail",platform="pds",state="sent",record_id="local-po",completed_at="2026-11-12",
             decided_by="user-jason",snapshot=dict(number="PO-00101",vendor="Sample supply"))
    ledger.write_text(json.dumps([row,{**row,"id":"pending","state":"pending"}]))
    orders=data.directory/"pds_purchase_orders/records.json"
    orders.parent.mkdir(exist_ok=True)
    orders.write_text(json.dumps([dict(id="local-po",po_number="PO-00101",created_at="2026-11-10",
                                      created_by_id="user-jason",vendor="Sample supply")]))
    result=pds_employee_work.report(data.request,"2026-11")
    entries=[(r["kind"],r["employee"]) for r in result["supporting"]]
    assert entries.count(("Sign-off","Jason Brewster"))==1
    assert not any(kind.startswith("Purchase order") for kind,_ in entries)
    assert result["totals"]["purchase_orders"] == 1
    assert [(r["number"],r["employee"]) for r in result["purchase_orders"]] == [("PO-00101","Jason Brewster")]
    assert not any("additional tech" in name.lower() for _,name in entries)


def test_quick_read_lists_all_photos_and_separates_documents():
    from app.services.pds_quick_read import field_details
    job=dict(id="j",attachments=[f"file {i}.jpg" for i in range(15)]+["plan.pdf"],completion_forms=[
        dict(id="f",attachments=["file 0.jpg","form.pdf"])])
    groups={r["label"]:r for r in field_details(job,photo_links=True)}
    photos=groups["Photos on file"]["images"]
    assert len(photos)==16 and len({p["url"] for p in photos})==16
    assert photos[-1]["url"].endswith("/completion/f/attachments/file%200.jpg?inline=true")
    assert {d["name"] for d in groups["Documents on file"]["documents"]}=={"plan.pdf","form.pdf"}
    old={r["label"]:r for r in field_details(job,photo_links=False)}
    assert all("url" not in p for p in old["Photos on file"]["images"])
