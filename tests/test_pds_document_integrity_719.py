"""Use disposable stores and an offline mail transport for document workflows."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi import HTTPException

from app.services import moses_email_transport as transport, moses_pds_document_email as delivery
from app.services import moses_po_delivery as po, pds_invoice_description as wording
from test_moses_569_technician_review import context, mail_identity
from test_moses_po_delivery import setup as po_fixture
from test_pds_estimate_reference_611 import document_api, draft
from test_pds_conversation_615 import Conversation, ctx


@pytest.mark.parametrize("kind,prefix", [("estimate", "RE"), ("invoice", "JS")])
def test_open_cancel_save_and_collision(document_api, kind, prefix):
    client, store, _ = document_api
    initial = store.index_path.read_bytes()
    path = "/documents/next-number/" + kind
    assert client.get(path).json() == client.get(path).json()
    assert store.index_path.read_bytes() == initial
    corrected = prefix + ("00049" if kind == "invoice" else "00149")
    first = client.post("/documents/"+kind, json=draft(number=corrected)).json()["doc"]
    old_pdf = Path(first["path"]).read_bytes()
    assert first["number"] == corrected
    expected = prefix + ("00050" if kind == "invoice" else "00150")
    assert client.get(path).json()["number"] == expected
    second = client.post("/documents/"+kind, json=draft(number=corrected)).json()["doc"]
    assert second["number"] == expected
    res = client.put("/documents/"+second["filename"], json=draft(number=corrected))
    assert res.status_code == 400
    assert Path(first["path"]).read_bytes() == old_pdf and store.get_document(first["filename"])["number"] == corrected
    original = client.put("/documents/"+first["filename"],json=draft(work="Edited source for the same document"))
    assert original.is_success
    revisions = "/documents/revisions/"+first["filename"]
    version, = client.get(revisions).json()["items"]
    assert client.get(revisions+"/"+version["id"]).content == old_pdf
    stale = client.put("/documents/"+first["filename"],json=draft(expected_updated_at=first["updated_at"]))
    assert stale.status_code == 400
    orphan = store.dir / (prefix+"00300.pdf")
    orphan.write_bytes(b"archived fixture")
    with ThreadPoolExecutor(max_workers=4) as pool:
        issued = list(pool.map(lambda _:store.create_pdf(kind, draft()), range(4)))
    assert {r["number"] for r in issued} == {prefix+f"{i:05d}" for i in range(301,305)}
    assert orphan.read_bytes() == b"archived fixture"
    retry = draft(save_key="same-editor-session-719")
    assert store.create_pdf(kind,retry)["number"] == store.create_pdf(kind,retry)["number"]
    before = client.get(path).json()
    def fail(*args): raise OSError("simulated PDF write failure")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(store, "_write_pdf", fail)
        with pytest.raises(OSError): store.create_pdf(kind,draft())
    assert client.get(path).json() == before


@pytest.mark.parametrize("first,intermediate", [("estimate","Complete"),("invoice","Quote")])
def test_both_deliveries_and_resend_to_ap(tmp_path, monkeypatch, first, intermediate):
    req, job, base = context(tmp_path, role="office_admin",kind=first)
    job.update(status="Complete/Quote",invoice_email="old-ap@example.test")
    second="invoice" if first=="estimate" else "estimate"
    docs={first:base,second:{**base,"type":second,"number":"JS00150" if second=="invoice" else "RE00150"}}
    for doc in docs.values():
        doc["filename"]=doc["number"]+".pdf"
        (tmp_path/"documents"/doc["filename"]).write_bytes(b"%PDF-1.4 mock")
    req.app.state.documents_store.list_documents=lambda:list(docs.values())
    monkeypatch.setattr(delivery,"identity",mail_identity)
    monkeypatch.setenv("MOSES_PDS_DOCUMENT_SEND_ENABLED","true")
    recipients=[]
    monkeypatch.setattr(transport,"ready",lambda sender:None)
    def accept(message,*args,**kwargs):
        recipients.append(message["to"])
        return "fixture-"+str(len(recipients))
    monkeypatch.setattr(transport,"send_resend_attachment",accept)
    for kind, expected in [(first,intermediate),(second,"Done")]:
        before=job["status"]
        proposal=delivery.propose(req,kind,docs[kind]["number"])["proposal"]
        assert job["status"] == before
        assert delivery.decide(req,proposal["id"],True)["job_status"] == expected
        if kind=="invoice": invoice_id=proposal["id"]
    job["status"]="Dispatch"
    number=docs["invoice"]["number"]
    payload={"resend_of":invoice_id,"to":"new-ap@example.test","cc":""}
    resend=delivery.propose(req,"invoice",number,payload)["proposal"]
    assert delivery.propose(req,"invoice",number,payload)["proposal"]["id"]==resend["id"]
    assert delivery.decide(req,resend["id"],True)["sent"]
    assert job["status"]=="Dispatch" and recipients[-1]=="new-ap@example.test" and len(recipients)==3
    with pytest.raises(HTTPException): delivery.propose(req,"invoice",number,payload)


def test_po_resend_has_own_receipt(tmp_path,monkeypatch):
    req,_,_=po_fixture(tmp_path,monkeypatch,"pds")
    sends=[]
    monkeypatch.setattr(po,"_transmit",lambda snap,pdf:sends.append(snap["to"]) or "mock-po-"+str(len(sends)))
    first=po.propose(req,"pds","po1")["proposal"]["id"]
    assert po.decide(req,"pds",first,True)["sent"]
    again=po.propose(req,"pds","po1",resend_of=first)["proposal"]["id"]
    assert po.decide(req,"pds",again,True)["sent"] and len(sends)==2
    with pytest.raises(HTTPException): po.propose(req,"pds","po1",resend_of=first)


def test_completed_visit_and_append(ctx):
    text=wording.invoice_description({"status":"Complete/Quote","completion_forms":[
        {"workPerformed":"Rewired the operator."}]})[0]
    assert "Rewired the operator." in text and text.endswith("***** JOB COMPLETE *****")
    req,job=ctx
    store=req.app.state.calendar_store
    store.update_job(job["id"],{"description":"Repair the entry closer."})
    c=Conversation(req,job["id"])
    preview=c.send(f"For job #{job['job_number']}, add into the job notes, check in at reception.")
    assert "Repair the entry closer." in preview and "check in at reception" in preview.lower(),preview
    c.send("yes")
    assert store.get_job(job["id"])["description"].lower().startswith("repair the entry closer.\ncheck in at reception")
