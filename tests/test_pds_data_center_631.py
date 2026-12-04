import csv
from decimal import Decimal
from hashlib import sha256
import io
import json

from fastapi import HTTPException
import pytest

from app.services import moses_data_center as moses, pds_employee_work, pds_tax_report as tax
from test_pds_document_activity_609 import ctx

SITE = "100 Sample Rd, Palm Springs, CA 92262"
BILL = "12 Sample Ave, San Diego, CA 92101"


def source(c, kind, number, issued=False):
    doc, job = c.add(kind=kind, number=number)
    doc.update(items=[dict(qty=2, rate=50, taxable=True),dict(qty=1, rate=100, taxable=False)],
               tax_rate=8, address=SITE, ship_to=BILL, date="2026-11-30")
    job["address"] = SITE
    if issued:
        snap = c.sent(doc)["snapshot"]
        snap["pdf_sha256"] = sha256((c.folder/doc["filename"]).read_bytes()).hexdigest()
    c.save()
    c.request.session["pds_office_report_user"]="user-jason"
    c.request.session["accounting_pin_user"]="user-jason"
    return doc,job


def write(c, file, items):
    path=c.directory/file
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(items))


def test_issued_forecast_saved_receipts_and_customer_scope(ctx):
    inv,_ = source(ctx,"invoice","JS00101",True)
    source(ctx,"estimate","RE00101")
    source(ctx,"invoice","JS00102")
    cash = dict(direction="received", reference_id=inv["number"], party=inv["customer"], amount=104)
    write(ctx,"accounting_ledger/pds/payments.json",[
        dict(cash,id="1", date="2026-11-30"),dict(cash,id="2",date="2026-12-01"),
        dict(cash,id="3",date="2026-12-10", party="Someone else"),dict(cash,id="4",date="2026-12-11")])
    nov=tax.report(ctx.request,month="2026-11")
    assert nov["totals"]==dict(taxable="100.00",exempt_sales="0.00",invoice_tax="8.00",estimate_tax="8.00",saved_invoice_tax="8.00",payments="104.00",payment_tax_share="4.00")
    assert len(nov["cities"])==1 and nov["cities"][0]["city"]=="Palm Springs"
    dec=tax.report(ctx.request,period="range",start="2026-12-01",end="2026-12-31")
    assert dec["totals"]["invoice_tax"]=="0.00" and dec["totals"]["payment_tax_share"]=="4.00"
    assert dec["totals"]["payments"]=="312.00"
    assert len([r for r in dec["rows"] if r["status"]])==2
    assert len(list(csv.DictReader(io.StringIO(tax.export(dec)))))==len(dec["rows"])
    assert tax.report(ctx.request,period="year",year="2026")["totals"]==tax.report(ctx.request,period="all")["totals"]
    ctx.request.state.auth_role="office"
    assert not tax.report(ctx.request,period="all")["payments_visible"]
    ctx.request.session.clear()
    with pytest.raises(HTTPException):tax.report(ctx.request)


def test_historical_changed_pdf_missing_site_and_duplicate(ctx):
    inv,job=source(ctx,"invoice","JS00101",True)
    inv["address"]=BILL
    ctx.save()
    data=tax.report(ctx.request,period="all")
    assert data["rows"][0]["city"]=="Jobsite needs review" and data["totals"]["invoice_tax"]=="8.00"
    (ctx.folder/inv["filename"]).write_bytes(b"%PDF-newer")
    assert tax.report(ctx.request,period="all")["rows"][0]["kind"]=="Review"
    saved = tax.tax_details(dict(inv, service_address=SITE),job)
    ctx.sends[0]["snapshot"]["tax_record"]=saved
    ctx.save()
    row=tax.report(ctx.request,period="all")["rows"][0]
    assert row["invoice_tax"]=="8.00" and row["city"]=="Palm Springs" and not row["filename"]
    ctx.docs.append(dict(inv));ctx.save()
    assert tax.report(ctx.request,period="all")["rows"][0]["kind"]=="Review"


def test_standalone_city_old_billing_unknown_and_partial_payment_rounding(ctx):
    inv,_=source(ctx,"invoice","JS00101")
    inv.update(job_id="",job_number="",service_address=SITE)
    source(ctx,"estimate","RE00101")
    snap=ctx.sent(inv)["snapshot"]
    snap["pdf_sha256"]=sha256((ctx.folder/inv["filename"]).read_bytes()).hexdigest()
    ctx.save()
    assert tax.report(ctx.request,period="all")["totals"]["invoice_tax"]=="8.00"
    write(ctx,"accounting_ledger/pds/payments.json",[
        dict(id=str(i),reference_id=inv["number"],party=inv["customer"],direction="received",amount="69.34",date="2026-12-02") for i in range(3)])
    rows=tax.report(ctx.request,month="2026-12")["rows"]
    assert sum(Decimal(r["payment_tax_share"]) for r in rows)==8
    inv.pop("service_address");ctx.save()
    assert next(r for r in tax.report(ctx.request,period="all")["rows"] if r["kind"]=="Issued invoice")["city"]=="Jobsite needs review"


def test_secondary_records_never_change_bonus_and_protect_uploads(ctx):
    doc,job=source(ctx,"invoice","JS00101",True)
    job["completion_forms"]=[dict(id="a",form_kind="completion",technician_name="Rich",created_at="2026-12-01T03:00:00Z"),
                             dict(id="b",form_kind="recommendation",technician_name="Rich",created_at="2026-11-30")]
    write(ctx,"receipts/receipts.json",[dict(id="s",uploaded_by_id="user-jason",employee="Purchaser",document_type="Packing Slip",created_at="2026-11-03"),dict(id="r",document_type="Receipt",employee="Purchaser",created_at="2026-11-03")])
    write(ctx,"pds_purchase_orders/records.json",[dict(id="po1",po_number="PO-01234",created_by="Erick",created_at="2026-11-30",vendor="Parts")])
    ctx.save()
    rep=pds_employee_work.report(ctx.request,"2026-11")
    assert rep["totals"]["invoices_sent"]==1 and len(rep["supporting"])==4
    assert rep["totals"]["purchase_orders"]==1 and rep["purchase_orders"][0]["number"]=="PO-01234"
    assert {r["employee"] for r in rep["supporting"] if r["kind"] in ("Receipt upload","Packing slip")}=={"Jason Brewster","Unassigned"}
    ctx.request.session.pop("accounting_pin_user")
    assert len(pds_employee_work.report(ctx.request,"2026-11")["supporting"])==2
    ctx.request.state.auth_role="lead";ctx.request.state.auth_user["name"]="Rich"
    assert {r["kind"] for r in pds_employee_work.report(ctx.request,"2026-11")["supporting"]}=={"Packing slip","Completion form","Recommendation form"}


def test_moses_uses_report_and_taxable_amount(ctx,monkeypatch):
    source(ctx,"invoice","JS00101",True)
    text,nav=moses.answer(ctx.request,"sales_tax","Show me sales tax by city in November 2026")
    assert "$8.00" in text and "Palm Springs" in text and nav[0]["period"]["month"]=="2026-11"
    assert "No matching" in moses.answer(ctx.request,"sales_tax","Sales tax in San Diego last month")[0]
    assert "$38.75" in moses.calculate(ctx.request,"Sales tax on $500 at 7.75%")
    monkeypatch.setattr(moses.pds_address_tax,"lookup",lambda addr:dict(percent=8,address=addr))
    assert "$40.00" in moses.calculate(ctx.request,"Sales tax on $500 at "+SITE)
    text,nav=moses.answer(ctx.request,"employee_activity","Show employee activity for November 2026")
    assert "1 invoices sent" in text and nav[0]["target"]=="employee_activity"
    for period,args in [("month",dict(month="2026-13")),("range",dict(start="2026-12-02",end="2026-12-01"))]:
        with pytest.raises(HTTPException):tax.bounds(period,**args)
    assert "'=DANGER" in tax.export(dict(rows=[dict(customer="=DANGER")]))


def test_moses_document_audit_and_legacy_site_evidence(ctx):
    doc,job=source(ctx,"invoice","JS00101",True)
    ctx.sends[0]["snapshot"]["site_address"]=SITE
    doc["address"]=BILL
    job["address"]="99 Replacement Road, San Diego, CA 92101"
    ctx.save()
    text,_=moses.answer(ctx.request,"sales_tax","What was the sales tax on JS00101?")
    assert "$8.00" in text and "Palm Springs" in text
    ctx.sends[0]["snapshot"].pop("site_address");ctx.save()
    text,_=moses.answer(ctx.request,"sales_tax","Show sales tax records missing a jobsite for all time")
    assert "1 tax report records" in text and "JS00101" in text
    assert moses.intent("How many estimates did Jason send last month?")=="employee_activity"


def test_named_employee_with_no_activity_and_chat_privacy(ctx):
    source(ctx,"invoice","JS00101",True)
    ctx.users.append({"id":"a","name":"Alfredo Lemus"});ctx.save()
    text,_=moses.answer(ctx.request,"employee_activity","How many invoices did Alfredo send in November 2026?")
    assert "Alfredo Lemus" in text and "0 invoices" in text and "Jason" not in text
    ctx.request.session.pop("pds_office_report_user")
    text,_=moses.answer(ctx.request,"sales_tax","Show sales tax by city for November 2026")
    assert "unlock" in text and "$" not in text
