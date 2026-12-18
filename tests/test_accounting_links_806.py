"""Exercise the local registers only, including stale links and duplicate evidence."""
import asyncio
from datetime import date

import pytest
from fastapi import HTTPException

from app.routers import accounting_ledger as ledger, pds_purchase_orders as orders, receipts, workspaces
from app.services import mail_finance, pds_payment_evidence, pds_period_activity, pds_receipt_register
from app.services import sdc_spending, statement_review
from test_finance_volume_805 import ctx, req, upload
from test_statement_review_774 import upload as atlas_upload


def local_orders(req, platform, rows):
    req.session.update(active_platform=platform, accounting_pin_user=req.state.auth_user["id"])
    if platform == "pds":
        orders._write(orders._paths(req)[0], rows)
    else:
        workspaces.save(workspaces.location(req, platform, "purchase_orders"), rows)


def create(req, kind, **fields):
    return ledger.create(req.session["active_platform"], kind, req, ledger.Payload(data=fields))["item"]


@pytest.mark.parametrize("platform", ["pds", "sdc"])
def test_month_of_supplier_paperwork(req, platform):
    # Pairs share the same invoice number but have different suppliers.
    pieces = [dict(id=f"order-{i}", po_number=f"PO-{i+10000}", vendor=f"Shop {i%11}",
                   status=("Ordered", "Received", "Shipped", "Partially received")[i%4])
              for i in range(120)]
    local_orders(req, platform, pieces)
    expected = 0
    for i, order in enumerate(pieces):
        total = 1200 + i * 37
        expected += total
        when = f"2026-12-{1+i%26:02}"
        number = f"VS-{100+i//2}"
        fields = dict(vendor=order["vendor"], date=when, reference=number,
                      amount=f"{total/100:.2f}", po_number=order["po_number"])
        rid, created = mail_finance.auto_bill(req, platform, f"mail-{i}", fields)
        assert created
        assert mail_finance.auto_bill(req, platform, f"repeat-{i}", fields) == (rid, False)
        with pytest.raises(HTTPException, match="PO"):
            mail_finance.auto_bill(req, platform, f"wrong-{i}", dict(fields, po_number=f"PO-{90000+i}"))
        with pytest.raises(HTTPException, match="Duplicate"):
            create(req, "bills", supplier=" "+order["vendor"].upper(), bill_number=number.lower()+" ",
                   amount=fields["amount"], bill_date=when)
        amount = total // 2
        payment = dict(direction="sent", date=when, method=("Check","ACH","Card","Wire")[i%4],
                       party=fields["vendor"], reference_id=number, amount=f"{amount/100:.2f}")
        create(req, "payments", **payment, confirmation=f"TX-{i}-A")
        with pytest.raises(HTTPException, match="already recorded"):
            create(req, "payments", **payment, payment_reference=f" tx-{i}-a ")
        create(req, "payments", **dict(payment, amount=f"{(total-amount)/100:.2f}"), confirmation=f"TX-{i}-B")
        with pytest.raises(HTTPException, match="exceeds"):
            create(req, "payments", **payment, confirmation=f"TX-{i}-C")
    items = ledger.listing(platform, "bills", req)["items"]
    assert len(items) == len(pieces)
    assert all(row["payment_status"] == "Paid" and row["po_id"] == po["id"] for row,po in zip(items,pieces))
    totals = ledger.summary(platform, req)
    assert totals["payments"] == 240 and totals["manual_supplier_balance"] == 0
    assert statement_review.cents(totals["paid_to_suppliers"]) == statement_review.cents(totals["billed"]) == expected
    if platform == "pds":
        report = pds_period_activity.report(req, "2026-12-01", "2026-12-31")
        assert not report["flags"]
        for metric in ("purchases", "sent"):
            assert sum(r["amount"] for r in report["entries"] if r["metric"] == metric) == expected


@pytest.mark.parametrize("platform", ["pds", "sdc"])
def test_bill_correction_never_retains_a_stale_order(req, platform):
    rows = [dict(id=str(i), po_number=f"PO-10{i}", vendor="Shop", status="Ordered") for i in range(4)]
    rows[2]["status"]="Cancelled"
    rows[3]["vendor"]="Wrong Supplier"
    local_orders(req,platform,rows)
    bill = create(req,"bills",supplier="Shop",bill_number="B-10",po_number="po-100",amount="99.55")
    def change(**data):
        return ledger.update_bill(platform,bill["id"],req,ledger.Payload(data=data))["item"]
    assert bill["po_id"] == "0"
    assert change(po_number="PO-101")["po_id"] == "1"
    for changes in [dict(po_number="PO-102"), dict(po_number="PO-103"), dict(po_id="0"), dict(supplier="Other")]:
        with pytest.raises(HTTPException) as err:
            change(**changes)
        assert err.value.status_code == 409
        assert ledger.listing(platform,"bills",req)["items"][0]["po_id"] == "1"
    assert not change(po_number="").get("po_id")
    for po in rows[2:]:
        with pytest.raises(HTTPException):
            mail_finance.auto_bill(req,platform,"mail",dict(vendor="Shop",reference="B-20",
                                   po_number=po["po_number"],date="2026-12-01",amount="20.00"))


def test_manual_payment_confirmation_matches_the_office_form(req):
    local_orders(req,"pds",[])
    payment = create(req,"payments",party="Test Shop",reference_id="INV-123",direction="sent",
                     amount="42.89",date="2026-12-15",method="Check",confirmation="CHECK-500")
    facts = dict(kind="Supplier payment", party="Test Shop", date="2026-12-15",
                 invoice_number="INV-123", amount="42.89", reference="check-500")
    row = dict(mail_trust="office",payment_confirmation=facts)
    assert pds_payment_evidence.link(req,row)["record"] == payment["id"]
    facts["reference"]="check-501"
    with pytest.raises(HTTPException):
        pds_payment_evidence.link(req,row)
    with pytest.raises(HTTPException,match="conflicting"):
        create(req,"payments",**dict(payment,payment_reference="CHECK-502"))


def test_approved_receipts_for_distinct_orders_are_not_lost():
    bill=dict(supplier="Metro",bill_number="M-15",bill_date="2026-12-01",po_number="PO-100",po_id="a",amount="24.99")
    receipt=dict(vendor="Metro",authorization_status="Authorized",amount="24.99",date="2026-12-02")
    rows=[dict(receipt,id="one",receipt_number="First",po_id="b",po_number="PO-101"),
          dict(receipt,id="two",receipt_number="Repeat",po_id="a",po_number="PO-100"),
          dict(receipt,id="three",receipt_number="Alias",po_number="22234")]
    report=pds_period_activity.period_activity(date(2026,12,1),date(2026,12,31),dict(items=[bill],review=[]),rows,[],[],[])
    assert {e["reference"] for e in report["entries"]} == {"M-15","First"}
    assert {f["reference"] for f in report["flags"]} == {"Repeat","Alias"}


def test_tracking_and_vendor_conflicts_and_later_corrections(req):
    orders = [dict(id=f"po-{i}",po_number=f"PO-{i+1000}",vendor=f"Shop {i%9}",status="Received",
                   shipment_notices={f"1ZTEST{i:012}":{}}) for i in range(100)]
    local_orders(req, "pds", orders)
    for i, order in enumerate(orders):
        for vendor, permitted in [(order["vendor"],True),("Unrelated Store",False)]:
            slip=dict(document_type="Packing Slip",vendor=vendor,tracking_number=f"1ZTEST{i:012}")
            pds_receipt_register.link_order(req,slip)
            assert slip.get("po_id") == (order["id"] if permitted else None)
    saved=asyncio.run(upload(req,0,True,vendor="Shop 0"))["item"]
    assert saved["po_id"] == "po-0"
    async def change():
        return {"vendor":"Wrong Shop"}
    req.json=change
    updated=asyncio.run(receipts.edit_receipt(req,saved["id"]))["item"]
    assert not updated.get("po_id") and not updated.get("order_match")
    assert not pds_period_activity.report(req,"2026-12-01","2026-12-31")["entries"]


HEADER=b"Date,Description,Card Member,Account #,Amount,Category,Reference,Receipt Number\n"


def test_atlas_statement_repeated_ids_and_mixed_cards(req):
    rows=[f"12/{1+i%28:02}/2026,Testing Store {i%9},Office Example,-{10001+i%4},{10+i}.03,Supplies,TX-{i},R-{i}\n".encode() for i in range(120)]
    with pytest.raises(HTTPException, match="appears twice"):
        atlas_upload(req,"statement","repeat.csv",HEADER+b"".join(rows)+rows[0])
    totals=lambda:sdc_spending.overview(req,period="all")["summary"]
    assert not totals()["included_count"]
    atlas_upload(req,"statement","first.csv",HEADER+b"".join(rows[:90]))
    atlas_upload(req,"statement","next.csv",HEADER+b"".join(rows[60:]))
    assert totals()["included_count"] == len(rows)
    assert statement_review.cents(totals()["net"]) == sum(1003+100*i for i in range(120))


@pytest.mark.parametrize("method,ref,same",[
    ("Amex ending 2345","R-12",True), ("Visa ending 2345","R-12",False), ("Master Card ending 2345","R-12",False),
    ("Amex ending 1234","R-12",False), ("Cash","R-12",False), ("Amex ending 2345","R-22",False)])
def test_atlas_expense_checks_brand_and_reference(req,method,ref,same):
    sdc_spending.save_expense(req,dict(amount="40.13",date="2026-12-02",vendor="Shop",category="Materials",
                                       payment_method=method,reference=ref,expense_scope="business"))
    atlas_upload(req,"statement","card.csv",HEADER+b"12/02/2026,Shop,Office Example,-12345,40.13,Materials,REF100,R-12\n")
    result=sdc_spending.overview(req,period="all")
    assert result["summary"]["included_count"] == (1 if same else 2)


def test_atlas_held_supplier_bill_cannot_be_settled_by_mail(req):
    create(req,"bills",supplier="Example",bill_number="X1",amount="90",status="On Hold")
    facts = dict(vendor="Example",bill_reference="X1",reference="PAY-5",paid=True,date="2026-12-02",
                 amount="90",card_ending="1234",payment_method="Amex ending 1234")
    with pytest.raises(HTTPException, match="Review"):
        mail_finance.supplier_payment(req,"sdc","mail",facts)
    assert not ledger.listing("sdc","payments",req)["items"]


def test_linked_receipt_correction_requires_consistent_evidence(req):
    from app.routers import accounting
    local_orders(req,"pds",[])
    saved=asyncio.run(upload(req,0,False))["item"]
    charge={key:saved[key] for key in ("date","amount","card_last4","receipt_number","vendor")}
    async def statement():
        return {"transactions":[charge]}
    req.json=statement
    created=asyncio.run(accounting.create("statements",req))["item"]
    assert created["transactions"][0]["matched_receipt_id"] == saved["id"]
    for updates in [dict(vendor="Wrong Shop"),dict(receipt_number="Wrong receipt")]:
        async def change():
            return updates.copy()
        req.json=change
        with pytest.raises(HTTPException, match="Unlink"):
            asyncio.run(receipts.edit_receipt(req,saved["id"]))
    original, = receipts._load(receipts._paths(req)[1])
    assert original == saved


def test_atlas_multiple_possible_charges_are_visible(req):
    sdc_spending.save_expense(req,dict(amount="40.13",date="2026-12-02",vendor="Shop",category="Materials",
                                       payment_method="Amex ending 2345",expense_scope="business"))
    rows=b"12/02/2026,Shop,Office Example,-12345,40.13,Materials,REF100,\n"
    atlas_upload(req,"statement","card.csv",HEADER+rows+rows.replace(b"REF100",b"REF101"))
    saved, = sdc_spending.overview(req,period="all")["items"]
    assert "ambiguous_statement" in saved["issue_codes"] and not saved["document_links"]
