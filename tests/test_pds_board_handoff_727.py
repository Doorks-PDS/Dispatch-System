from copy import deepcopy

import pytest
from fastapi import HTTPException

from app.routers.documents import generate_description_from_data
from app.services import pds_moses_batch as board
from app.services.pds_proposal_review import field_tool
from test_pds_billing_board_725 import invoice
from test_pds_conversation_615 import ctx
from test_pds_desktop_matching_639 import BASE, catalog, client, link, prepare, ready


def test_legacy_invoice_uses_verified_job_payer_before_and_after_preparing(client, ready):
    auth, local = ready
    state = client.app.state
    catalog(client, auth)
    link(client, "customers", local["id"])
    job = state.calendar_store.list_jobs()[0]
    job["customer_id"] = local["id"]
    directory = state.crm_store
    directory.create_customer({"company_name": job["customer"], "address": "Different site"})
    info = state.documents_store._load()
    del info["items"][0]["customer_id"]
    state.documents_store._save(info)
    def row():
        return client.get("/pds-quickbooks/invoices").json()["invoices"][0]
    before = row()
    assert not before["ready"] and before["matched_list_id"]=="cu1"
    number = prepare(client, "invoice")
    assert row()["matched_list_id"]=="cu1"
    assert client.get("/pds-quickbooks/sync-preview/invoices/"+number).json()["party_ref"]["list_id"]=="cu1"
    assert client.post(BASE+"/numbers/invoice/"+number+"/check",json={}).is_success
    job.pop("customer_id")
    assert "matched_list_id" not in row()


def test_upload_receipt_is_versioned_reversible_and_idempotent(invoice):
    req, job = invoice
    docs = req.app.state.documents_store
    source = {"number":"JS00727","job_id":job["id"],"job_number":job["job_number"],"customer":job["customer"],
              "terms":"Net 30","items":[dict(description="Service",qty=1,rate=35)],"work":"Serviced door."}
    doc = docs.create_pdf("invoice",source)
    saved = deepcopy(docs.list_indexed_documents())
    def saved_row():
        return next(r for r in board.rows(req,True) if r["number"]==doc["number"])
    original = saved_row()
    version = original["upload_version"]
    for _ in range(2):
        board.record_upload(req,"invoice",doc["number"],version,True)
    assert req.app.state.calendar_store.get_job(job["id"])["invoice_number"]==doc["number"]
    assert board.historical_invoice_number(req,job)==doc["number"]
    assert docs.list_indexed_documents()==saved
    assert not any(r["job_id"]==job["id"] and r["kind"]=="invoice" for r in board.rows(req))
    assert len(board.read_packet(board.upload_log(req))["invoice/"+doc["number"]])==1
    assert saved_row()["bucket"]=="Marked uploaded" and saved_row()["upload_receipt"]["by"]
    board.record_upload(req,"invoice",doc["number"],version,False)
    assert saved_row()["bucket"]=="Saved document"
    board.record_upload(req,"invoice",doc["number"],version,True)
    docs.update_document(doc["filename"],{**source,"work":"Reviewed scope."})
    assert saved_row()["bucket"]=="Saved document"
    with pytest.raises(HTTPException) as stale:
        board.record_upload(req,"invoice",doc["number"],version,True)
    assert stale.value.status_code==409
    req.state.auth_role="tech"
    with pytest.raises(HTTPException) as forbidden:
        board.record_upload(req,"invoice",doc["number"],version,True)
    assert forbidden.value.status_code==403


def test_paired_field_reports_keep_scope_and_unresolved_specs_separate():
    forms=[dict(door_location="Front and rear pair", door_type="Glass Door",
                tech_notes="Rear door needs a new threshold. The front pair needs a special threshold.",
                parts_required='Aluminum threshold; Grinder with blades'),
           dict(door_location="Front pair and back pair parking is limited", door_type="Glass Door",
                tech_notes="Need a specific threshold for front door. Must remove the doors to replace thresholds. Work is required on the weekend.",
                parts_required="Special-order threshold; Screws; Diamond blade")]
    text=generate_description_from_data({"completion_forms":forms})
    assert text.startswith("Proposal Includes - Front and rear pairs Glass Door · Threshold Replacement")
    assert "front doors require a special-order threshold" in text and "availability" in text and "Weekend scheduling" in text
    assert all(word not in text.lower() for word in ("parking","grinder","diamond blade","materials requested"))
    assert text.count("We are proposing")==1 and "Please allow 1-3 weeks" in text
    assert field_tool("Grinder with blades") and not field_tool("Threshold screws")
    other=deepcopy(forms)
    other[1]["door_location"]="Suite 40"
    assert "Suite 40" in generate_description_from_data({"completion_forms":other})


def test_missing_ap_returns_saved_number_without_sending_or_creating_twice(invoice,monkeypatch):
    req,job=invoice
    ident=job["id"]
    first=next(r for r in board.rows(req) if r["job_id"]==ident)
    board.prepare(req,"invoice",ident,first["revision"])
    monkeypatch.setattr(board.mail,"preview",lambda *_:{"job_id":ident,"send_enabled":True,"to_recipients":[],"cc_recipients":[],"billing_review":{}})
    def run():
        r=next(r for r in board.rows(req) if r["job_id"]==ident)
        return board.email_review(req,"invoice",ident,r["number"],r["revision"])
    first,again=run(),run()
    assert again==first and first["needs_recipient"] and first["number"]
    assert len(req.app.state.documents_store.list_indexed_documents())==1 and not board.mail._load(board.mail._file(req))


def test_email_receipt_is_reversible_and_old_upload_receipts_keep_their_channel(invoice):
    import json
    req, job = invoice
    doc = req.app.state.documents_store.create_pdf("invoice",dict(job_id=job["id"],customer=job["customer"],work="Service"))
    args = (req,"invoice",doc["number"])
    version = board.upload_status(*args)["version"]
    board.record_upload(*args,version,True,"email")
    assert board.upload_status(*args)==dict(version=version,uploaded=False,method="email")
    with pytest.raises(HTTPException) as stale:
        board.record_upload(*args,version,False,"upload")
    assert stale.value.status_code==409
    board.record_upload(*args,version,False,"email")
    assert not board.upload_status(*args)["method"]
    path=board.upload_log(req)
    path.write_text(json.dumps({"invoice/"+doc["number"]:[dict(version=version,uploaded=True,by="Legacy operator")]}))
    assert board.upload_status(*args)==dict(version=version,uploaded=True,method="upload")
    board.record_upload(*args,version,False)
    assert not board.upload_status(*args)["uploaded"]
