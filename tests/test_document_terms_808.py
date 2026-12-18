"""Exercise new-document defaults through the PDS editor, persisted PDF and mail preview."""
import json
from types import SimpleNamespace

from pypdf import PdfReader
import pytest

from app.routers import documents, pricing
from app.services import invoice_terms, pds_document_terms, pds_moses_batch
from app.services import moses_pds_document_sources_613 as sources, moses_pds_document_email as delivery
from app.services.pricing_store import PricingStore
from test_moses_document_email_format_608 import make_context
from test_moses_document_sources_613 import request as office, complete_details
from test_pds_billing_board_725 import invoice
from test_pds_conversation_615 import ctx


def test_old_factory_selection_changes_without_rewriting_any_file(ctx):
    req, _ = ctx
    store=PricingStore(req.app.state.project_root)
    original={"trip":175,"default_terms":"Due on Receipt","billing_terms":["Net 45","Due on Receipt"]}
    store.path.write_text(json.dumps(original))
    before=store.path.read_bytes()
    assert store.load()["default_terms"]=="Net 30"
    assert pds_document_terms.EXPLICIT not in store.load()
    assert store.load()["trip"]==175
    assert store.path.read_bytes()==before
    # A future admin can still deliberately choose immediate payment and restore a version.
    v1=store.save({"default_terms":"Due on Receipt"},expected=0,actor="Sample Admin")
    assert v1==1 and store.load()["default_terms"]=="Due on Receipt"
    v2=store.save({"default_terms":"Net 45"},expected=v1,actor="Sample Admin")
    assert store.load()["default_terms"]=="Net 45"
    v3=store.save({},expected=v2,restore=v1,actor="Sample Admin")
    assert v3>v2 and store.load()["default_terms"]=="Due on Receipt"
    assert store.load()["billing_terms"]==original["billing_terms"]
    assert pricing.PricingUpdate().default_terms=="Net 30"


@pytest.mark.parametrize("saved, expected", [
    ("","Net 30"), (None,"Net 30"), ("  ","Net 30"), ("Net 10","Net 10"),
    ("Due on Receipt","Due on Receipt"), ("Upon receipt","Upon receipt"),
    ("C.O.D.","C.O.D."), ("Net 45","Net 45"), ("Progress billing","Progress billing")
])
def test_identical_customer_terms_for_board_and_form(invoice, saved, expected):
    req, job=invoice
    state=req.app.state
    state.pricing_store.path.write_text(json.dumps(dict(default_terms="Due on Receipt",tax=7.75)))
    record={**state.crm_store.list_customers()[0],"payment_terms":saved}
    state.crm_store=SimpleNamespace(list_customers=lambda:[record])
    active=state.calendar_store.get_job(job["id"])
    for kind in ("invoice","estimate"):
        editor,_ = pds_moses_batch.build(req,active,kind)
        assert editor["terms"]==expected
        payload=documents.DocCreate(customer=active["customer"],customer_id=record["id"],terms=" ",
                                    work="Service door hardware.",date="2026-12-18")
        create=documents.create_invoice if kind=="invoice" else documents.create_estimate
        doc=create(req,payload,None)["doc"]
        assert doc["terms"]==expected
        if kind=="invoice":
            assert doc.get("due_date","")==invoice_terms.due_date(expected,"2026-12-18")
        pdf=PdfReader(state.documents_store.dir/doc["filename"]).pages[0].extract_text()
        assert expected in pdf
    assert record["payment_terms"]==saved


def test_default_dates_in_email_and_pdf(invoice,make_context):
    req,job=invoice
    mail=make_context("invoice")
    document=documents.create_invoice(req,documents.DocCreate(customer=job["customer"],date="2026-12-18"),None)["doc"]
    assert document["due_date"]=="2027-01-17"
    mail.doc.update(terms=document["terms"],due_date=document["due_date"])
    body=delivery.preview(mail.request,"invoice",mail.number)["text"]
    assert "Payment is due on January 17, 2027." in body
    assert "January 17, 2027" in PdfReader(req.app.state.documents_store.dir/document["filename"]).pages[0].extract_text()


def test_issued_customer_and_source_terms_win_over_fallback(invoice):
    req,job=invoice
    payload=dict(customer=job["customer"],job_id=job["id"],job_number=job["job_number"],
                 work="Service door hardware.",date="2026-12-18")
    est=documents.create_estimate(req,documents.DocCreate(**payload,terms="Net 60"),None)["doc"]
    copy=documents.create_invoice(req,documents.DocCreate(**payload,source_estimate_number=est["number"]),None)["doc"]
    assert copy["terms"]=="Net 60"
    original=documents.create_invoice(req,documents.DocCreate(**payload,terms="Due on Receipt"),None)["doc"]
    saved=documents.update_document(req,original["filename"],documents.DocCreate(**payload),None)["doc"]
    assert saved["terms"]=="Due on Receipt" and saved["due_date"]=="2026-12-18"


def test_chat_drafts_use_legacy_default_unless_customer_or_request_overrides(tmp_path):
    req,job=office(tmp_path)
    old=tmp_path/"pricing.json"
    old.write_text(json.dumps(dict(json.loads(old.read_text()),default_terms="Due on Receipt")))
    initial=old.read_bytes()
    def preview(**kw):
        return sources.build_document(req,job,"estimate",complete_details(**kw))["editor"]["terms"]
    assert preview()=="Net 30"
    company=dict(id="sample",company_name=job["customer"],payment_terms="Net 45")
    req.app.state.crm_store=SimpleNamespace(list_customers=lambda:[company])
    assert preview()=="Net 45"
    assert preview(terms="Due on Receipt")=="Due on Receipt"
    req.app.state.crm_store=SimpleNamespace(list_customers=lambda:[company,dict(company,id="another",payment_terms="Net 10")])
    assert preview()=="Net 30"
    assert pds_document_terms.for_customer(req,dict(job,customer_id="another"))=="Net 10"
    assert old.read_bytes()==initial
