"""Writable email-to-accounting workflows with captured mail and a simulated Desktop."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
from types import SimpleNamespace
from xml.etree import ElementTree as ET

import pytest
from app.services import moses_pds_document_email as mail, moses_po_delivery as po_mail
from app.services import moses_email_transport as transport
from app.services import pds_desktop_directory as directory, pds_desktop_items as parts
from app.services import pds_desktop_posting as posting, pds_mail_workspace as workspace
from app.services import pds_quickbooks_bridge as qb, pds_quickbooks_purchase_orders as po
from app.services import pds_sent_handoffs as automation
from test_moses_document_email_format_608 import make_context
from test_pds_office_654 import purchase
from test_pds_desktop_matching_639 import BASE, accept, begin, client, close, element, link, prepare, ready, response, send
from test_pds_desktop_posting_640 import setup_post


def approve_invoice(ctx, recipients=None):
    ctx.doc.update(items=[dict(description="Closer", qty=1, rate=125, taxable=False)], tax_rate=0)
    proposal = mail.propose(ctx.request, ctx.kind, ctx.number, recipients)["proposal"]
    assert not qb._ledger_path(ctx.request).exists()
    return mail.decide(ctx.request, proposal["id"], True)


def test_customer_email_creates_one_review_and_email_hub_history(make_context):
    from datetime import date
    ctx = make_context("invoice", "office")
    assert approve_invoice(ctx)["accounting_review"] == "prepared"
    assert ctx.job["invoice_number"] == ctx.number and ctx.job["status"] == "Done"
    path = qb._ledger_path(ctx.request)
    initial = path.read_bytes()
    item = qb._load(path)["items"][ctx.number]
    assert item["fingerprint"] == qb._rows(ctx.request)[ctx.number]["fingerprint"]
    assert item["prepared_by"] == ctx.request.state.auth_user["id"]
    ctx.request.state.auth_role = "office_admin"
    with ThreadPoolExecutor(max_workers=3) as threads:
        assert all(r["prepared"] == 0 for r in threads.map(lambda _:automation.reconcile(ctx.request), range(6)))
    assert path.read_bytes() == initial and len(ctx.calls) == 1 and not posting.journal(ctx.request).exists()
    history = workspace.activity(ctx.request, date(2020,1,1), date(2030,1,1))
    assert any(r["accounting_review"] == "Entered QuickBooks review" for r in history)


def test_vendor_email_prepares_the_same_version_as_web_connector(tmp_path, monkeypatch):
    req,path,source,job = purchase(tmp_path, monkeypatch)
    monkeypatch.setattr(po_mail, "_transmit", lambda snap,pdf:"accepted-661")
    proposal = po_mail.propose(req,"pds","po1")["proposal"]
    assert not po._path(req).exists()
    result = po_mail.decide(req,"pds",proposal["id"],True)
    assert result["sent"] and result["accounting_review"] == "prepared"
    row = po._rows(req)[source["po_number"]]
    assert qb._load(po._path(req))["items"][source["po_number"]]["fingerprint"] == row["fingerprint"]
    assert not posting.journal(req).exists() and row["order_status"] == "Ordered"
    po._path(req).unlink()
    changed = json.loads(path.read_text())
    changed[0]["notes"] = "Revised after vendor email"
    path.write_text(json.dumps(changed))
    assert automation.reconcile(req) == {"prepared":0, "needs_review":1}
    assert not po._path(req).exists()


@pytest.mark.parametrize("case",["estimate","internal_copy","failed","uncertain"])
def test_unissued_documents_do_not_enter_review(make_context,monkeypatch,case):
    ctx=make_context("estimate" if case=="estimate" else "invoice")
    def reject(*args,**kwargs):
        if case=="failed":
            raise transport.EmailNotSentError(422, "Fixture validation")
        raise OSError("Simulated transport interruption")
    if case in ("failed","uncertain"):
        monkeypatch.setattr(transport,"send_resend_attachment",reject)
    result=approve_invoice(ctx, {"to":["office@prioritydoors.com"]} if case=="internal_copy" else None)
    assert result["state"] == {"failed":"not_sent","uncertain":"uncertain"}.get(case,"sent")
    assert not qb._ledger_path(ctx.request).exists()
    assert automation.reconcile(ctx.request)["prepared"]==0


@pytest.mark.parametrize("changed",["none","pdf","lines","duplicate","linked"])
def test_recovery_checks_exact_source_and_preserves_previous_link(make_context,monkeypatch,changed):
    from app.services import pds_quickbooks_numbering as numbers
    ctx=make_context("invoice")
    def unavailable(*args):
        raise OSError("handoff storage unavailable")
    with monkeypatch.context() as scoped:
        scoped.setattr(qb,"_save",unavailable)
        result=approve_invoice(ctx)
    assert result["sent"] and result["accounting_review"]=="needs_review" and len(ctx.calls)==1
    if changed=="pdf": ctx.pdf.write_bytes(b"%PDF-Updated invoice")
    if changed=="lines": ctx.doc["items"][0]["description"]="Different part at the same price"
    if changed=="duplicate": ctx.request.app.state.documents_store.list_documents=lambda:[ctx.doc,deepcopy(ctx.doc)]
    if changed=="linked":
        qb._save(numbers._links_path(ctx.request),{"version":1,"items":{"invoice:"+ctx.number:{"quickbooks_number":"123"}}})
    assert automation.reconcile(ctx.request)["prepared"] == int(changed=="none")
    assert qb._ledger_path(ctx.request).exists() == (changed=="none") and len(ctx.calls)==1


@pytest.mark.parametrize("case",["invoice","supplier_po"])
def test_confirmed_catalog_mapping_crosses_document_types_only_by_part_id(tmp_path,case):
    req=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(data_dir=tmp_path)))
    record=dict(username="office", file="C:/Test.QBW", company="First", verified_at="yes")
    rows=[ET.fromstring(f"<ItemNonInventoryRet><ListID>{key}</ListID><FullName>{name}</FullName></ItemNonInventoryRet>")
          for key,name in (("i","Hardware:Rail"),("j","Hardware:Pivot"))]
    parts.save_page(req,record,dict(run="current"),rows,0)
    history={"items":{"one":dict(scope=directory.company_scope(record),kind=case,state="created",
                 values={"lines":[dict(local_id="part-a",item="Original name",code="PDS-R44")]},ids={"item:Original name":"i"})}}
    other="supplier_po" if case=="invoice" else "invoice"
    def match(line,kind=other):
        parts.suggestions(db,record,history,kind,[line])
        return line
    with directory.connection(req) as db:
        assert match(dict(local_id="part-a"))["match"]==dict(id="i",name="Hardware:Rail",reason="Previously used")
        assert match(dict(code="PDS-R44"))["match"] is None
        cloned=deepcopy(history["items"]["one"]);cloned["ids"]["item:Original name"]="j"
        history["items"]["two"]=cloned
        assert match(dict(local_id="part-a"))["ambiguous"]
        cloned["scope"]="different-company"
        assert match(dict(local_id="part-a"))["match"]["id"]=="i"


def test_save_mapping_before_posting_and_reopen(tmp_path,client,ready):
    auth,_=ready
    path=tmp_path/"pds_purchase_orders/records.json"
    docs=json.loads(path.read_text()); lines=json.loads(docs[0]["line_items"])
    lines[0]["part_id"]="catalog-rail";docs[0]["line_items"]=json.dumps(lines);path.write_text(json.dumps(docs))
    (tmp_path/"parts_catalog.json").write_text(json.dumps({"items":[{"id":"catalog-rail","part_number":"Rail"}]}))
    _,_,url,payload=setup_post(client,ready,"supplier_po")
    assert client.post(BASE+"/items/read",json={"confirm":True}).is_success
    ticket,_=begin(client,auth)
    query=send(client,ticket);reply=response(query,statusSeverity="Info",iteratorRemainingCount="0")
    element(reply,"ItemNonInventoryRet",{"ListID":"q-rail","FullName":"Old platform:Rail"})
    element(reply,"ItemNonInventoryRet",{"ListID":"q-other","FullName":"Other rail"})
    assert accept(client,ticket,reply)=="100";close(client,ticket)
    info=client.get(url).json()
    params=dict(confirm=True,token=info["token"],item_run=info["item_catalog"]["run"],item_ids=["q-rail"])
    dest=url+"/part-matches"
    assert client.post(dest,json=params,headers={"office-role":"tech"}).status_code==403
    for updates,code in (({"confirm":False},409),({"item_run":"previous"},409),({"token":"a"*64},409),
                         ({"item_ids":["inactive"]},409),({"item_ids":[""]},422)):
        assert client.post(dest,json={**params,**updates}).status_code==code
    assert client.post(dest,json=params).json()=={"saved":1}
    assert client.post(dest,json=params).json()=={"saved":1}
    assert client.post(dest,json={**params,"item_ids":["q-other"]}).status_code==409
    again=client.get(url).json()["lines"][0]
    assert again["rate"] == "490" and again["match"]==dict(id="q-rail",name="Old platform:Rail",reason="Approved catalog link")
    # A newly created invoice uses the PO's item identity and its own selling price.
    docs_store=client.app.state.documents_store
    invoice=docs_store.list_documents()[0]
    invoice["items"]=[dict(catalog_part_id="catalog-rail", code="Rail", description="Replace rail",qty=2,rate=875,taxable=True)]
    docs_store.update_document(invoice["filename"],invoice)
    number=prepare(client,"invoice")
    link(client,"customers",ready[1]["id"])
    invoice_line=client.get(BASE+"/posting/invoice/"+number).json()["lines"][0]
    assert invoice_line["match"]==again["match"] and invoice_line["rate"]=="875"
    assert not client.get("/pds-quickbooks/status").json()["desktop"]["postings"]
