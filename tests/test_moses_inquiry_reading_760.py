import json
from types import SimpleNamespace
from io import BytesIO
from reportlab.pdfgen.canvas import Canvas
from uuid import uuid4

import pytest

from app.routers import pds_moses_center as center
from app.services import pds_center_chat, pds_inquiry_reading as reading
from test_customer_po_756 import req

FORWARDER = "Jason <jason@prioritydoors.com>"
BUYER = "Facilities <buyer@example.test>"
BODY = "Please add this PO to existing job 1226-42.\n-----Forwarded message-----\nFrom: "+BUYER+"\nSubject: Door approval\n\nAttached is our PO # 9012."


@pytest.mark.parametrize(("subject","body","attachment","files","kind"), [
    ("Fwd: Door approval", BODY, "Purchase Order # 9012\nShip to site\nPlease provide tracking", ["PO-9012.pdf"], "Customer purchase order"),
    ("FW: Approved work", "See attached", "Purchase Order # 9012\nShipping instructions: include tracking with delivery", ["Order.pdf"], "Customer purchase order"),
    ("Fwd: Updated document","Please review the attachment.", "Shipping instructions: send tracking with invoice.", ["PO_9012.pdf"], "Customer purchase order"),
    ("Tracking for PO #9012","Please add tracking to existing job 1226-42. Our order has shipped.", "", ["PO_9012.pdf"], "Shipment"),
    ("Your order","Items have shipped. Tracking number: 1Z6789123456.", "Purchase Order # 9012", ["PO.pdf"], "Shipment"),
    ("Invoice #239 for PO 9012", "Please see attached invoice.", "Invoice #239", ["PO_9012.pdf"], "Supplier bill"),
    ("Order confirmation for PO-9012", "Expected Friday.", "", ["PO_9012.pdf"], "Order confirmation"),
    ("RE: Purchase order PO-9012", "Can you confirm the finish?", "", ["PO_9012.pdf"], "Purchase order correspondence"),
])
def test_read_purpose(subject, body, attachment, files, kind):
    assert center.classify(center.Input(sender=FORWARDER,subject=subject,body=body),attachment,files)["kind"]==kind


def test_pending_suggestion_read_only_and_confirmed_route(req):
    ident=center.store(req,center.Input(subject="FW: Door approval",sender=FORWARDER,body=BODY),"source",auto_route=True)
    with center.database(req) as db:
        row=json.loads(db.execute("SELECT data FROM cases WHERE id=?",(ident,)).fetchone()[0])
        row.update(kind="Shipment",lane="Parts & shipping")
        db.execute("UPDATE cases SET data=? WHERE id=?",(json.dumps(row),ident))
    req.app.state.users_store=SimpleNamespace(list_users=lambda:[dict(role="office_admin",email="jason@prioritydoors.com",active=True)])
    view,=center.index(req)["items"]
    assert view["office_forward"]
    assert view["kind"]=="Shipment" and view["suggested_kind"]=="Customer purchase order"
    assert view["job_reference"]=="1226-42" and view["original_sender"]==BUYER and view["forwarded_by"]==FORWARDER and view["pds_forward"]
    assert BUYER in pds_center_chat.detail(view)["answer"]
    with center.database(req) as db:
        assert json.loads(db.execute("SELECT data FROM cases WHERE id=?",(ident,)).fetchone()[0])==row
    assert "suggested_kind" not in reading.case_view({**row,"history":[{"action":"Save review"}]})
    routed=center.review(req,ident,center.Decision(**{**row,"kind":view["suggested_kind"],"action":"Approve routing"}))
    assert routed["lane"]=="Purchase orders" and not routed["job_id"]


def test_forward_as_attachment_and_missing_header(req):
    message=b"From: Buyer <buyer@example.test>\nSubject: Our purchase order\n\nOur purchase order # 9012 for job 1226-42."
    center.store(req,center.Input(subject="FW: Approval",sender=FORWARDER,body="For the office."),"attached",[("Approval.eml",message)])
    row,=center.index(req)["items"]
    assert row["original_sender"]=="Buyer <buyer@example.test>" and row["contact"]=="buyer@example.test"
    missing=center.classify(center.Input(subject="Fwd: Door approval",sender=FORWARDER,body="Please look into it."),"")
    assert missing["forwarded_by"]==FORWARDER and not missing["original_sender"] and not missing["contact"]
    assert not reading.forward("Re: Updates","Almost done.\n-----Original Message-----\nFrom: Someone <old@example.test>",FORWARDER)[0]


def test_receiving_a_cc_without_job_or_reply(req,monkeypatch):
    to=["office@example.test"]
    cc=["Moses <moses@example.test>"]
    monkeypatch.setenv("PDS_INBOUND_MOSES","moses@example.test")
    monkeypatch.setattr(center,"provider",lambda _: {"from":BUYER,"subject":"Job 1226-42 progress","text":"Afternoon update.","to":to,"cc":cc})
    event={"type":"email.received","data":{"email_id":str(uuid4()),"to":to,"cc":cc}}
    assert center.receive(req,event)["tracked"]
    assert center.receive(req,event)=={"tracked":True}
    row,=center.index(req)["items"]
    assert row["moses_cc"] and row["routing_pending"] and row["job_reference"]=="1226-42"
    assert not row["reply_id"] and not row["job_id"] and not req.app.state.calendar_store.list_jobs()
    assert center.conversation(req,row["id"])["messages"][0]["moses_cc"]
    assert center.receive(req,{"type":"email.received","data":{**event["data"],"email_id":str(uuid4()),"received_for":["elsewhere@example.test"]}})=={"tracked":False}

def test_legacy_shipment_reads_generic_pdf_before_office_approval(req):
    pdf=BytesIO()
    page=Canvas(pdf)
    page.drawString(72,720,"Purchase Order # 9988")
    page.drawString(72,700,"Job 1226-42")
    page.drawString(72,680,"Shipping instructions: provide tracking.")
    page.save()
    msg=center.Input(sender=BUYER,subject="Authorization",body="Please see attached.")
    ident=center.store(req,msg,"legacy-pdf",[("authorization.pdf",pdf.getvalue())],auto_route=True)
    with center.database(req) as db:
        row=json.loads(db.execute("SELECT data FROM cases WHERE id=?",(ident,)).fetchone()[0])
        row.update(kind="Shipment",lane="Parts & shipping",po_number="",job_reference="")
        row.pop("intake_read_version")
        db.execute("UPDATE cases SET data=? WHERE id=?",(json.dumps(row),ident))
    view,=center.index(req)["items"]
    assert (view["kind"],view["suggested_kind"],view["job_reference"],view["po_number"])==("Shipment","Customer purchase order","1226-42","9988")
    assert "Customer purchase order" in pds_center_chat.detail(view)["answer"]
    assert not view["job_id"] and view["version"]==row["version"]


def test_nested_forward_keeps_external_sender_and_ignores_older_quote():
    body=("From: Office <office@prioritydoors.com>\nSubject: FW: Site request\nPlease review.\n"
          "From: Facilities <buyer@example.test>\nSubject: Re: Site request\nPlease repair the closer.\n"
          "-----Original Message-----\nFrom: Someone <older@example.test>\nPrevious update.")
    row=center.classify(center.Input(sender=FORWARDER,subject="FW: Site request",body=body),"")
    assert row["original_sender"]==BUYER and row["contact"]=="buyer@example.test" and row["forwarded_by"]==FORWARDER
    assert row["scope"]=="Please repair the closer."


def test_portal_po_with_attached_estimate_points_to_existing_job(req):
    number="TEST-4502"
    subject="Fw: A Purchase Order: TEST-4502 from Example Property has been submitted to you. Please process this order."
    body="From: purchasing@example.test <purchasing@example.test>\nProperty: Example Property\nBuyer PO number: TEST-4502\nVendor address: 123 Vendor Street\nSent By: Example Buyer\nbuyer@example.test\nClick the Reply button.\nShipping and tracking instructions."
    html=b"<html><body><p>Purchase Order TEST-4502</p><p>Include tracking when shipping.</p></body></html>"
    msg=center.Input(sender=FORWARDER,subject=subject,body=body)
    estimate=BytesIO()
    pdf=Canvas(estimate)
    pdf.drawString(72,700,"Estimate for door repair")
    pdf.save()
    center.store(req,msg,"portal-order",[("PO_portal.html",html),("Company RE00999.pdf",estimate.getvalue())],auto_route=True)
    row,=center.index(req)["items"]
    assert row["original_sender"]=="purchasing@example.test" and row["contact"]=="buyer@example.test"
    assert row["kind"]=="Customer purchase order" and row["customer"]=="Example Property" and not row["address"]
    assert row["job_reference"]=="RE00999" and row["po_number"]==number and not center.missing_details(row)
    legacy=reading.case_view({**row,"kind":"Shipment","address":"123 Vendor Street","customer":"Order desk"})
    assert legacy["suggested_kind"]=="Customer purchase order" and legacy["customer"]=="Example Property" and not legacy["address"]
    store=req.app.state.calendar_store
    job=store.create_job(dict(date="2026-12-11",customer="Example Property",address="58 Real Job Street",job_number="1226-42",po_number=number))
    req.app.state.documents_store=SimpleNamespace(list_documents=lambda:[dict(type="estimate",number="RE00999",job_id=job["id"],platform="pds")])
    found,=center.search_po_jobs(req,"RE00999")["items"]
    assert found["matched_estimate_number"]=="RE00999" and found["id"]==job["id"]
    routed=center.review(req,row["id"],center.Decision(**{**row,"action":"Approve routing"}))
    center.approve_customer_po(req,row["id"],center.CustomerPO(version=routed["version"],job_id=found["id"],po_number=number))
    saved,=store.list_jobs()
    assert saved["address"]=="58 Real Job Street" and saved["po_number"]==number
    text,=[a for a in saved["attachments"] if a["filename"].endswith(".txt")]
    from pathlib import Path
    assert "Purchase Order TEST-4502" in Path(text["path"]).read_text()
    assert "<html>" not in Path(text["path"]).read_text()

def test_outlook_last_first_name_and_unreviewed_reply_address():
    msg=dict(subject="FW: Latch request",sender=FORWARDER,body="From: Example, Buyer <buyer@example.test>\nPlease repair the latch.",
             state="Review",history=[],contact="",kind="Service request",routing_pending=True)
    read=reading.case_view(msg)
    assert read["original_sender"]=="Example, Buyer <buyer@example.test>" and read["contact"]=="buyer@example.test"
    assert reading.case_view({**msg,"contact":"assigned@example.test"})["contact"]=="assigned@example.test"
    assert not reading.purchasing_contact("Sent By: A <a@example.test> and B <b@example.test>\nClick Reply")
