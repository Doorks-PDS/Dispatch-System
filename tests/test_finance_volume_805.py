"""Isolated mail, field and card loads. Nothing leaves the per-test workspace."""
import asyncio
from datetime import date
from io import BytesIO
import json
from uuid import uuid4

from fastapi import HTTPException, UploadFile
import pytest
from reportlab.pdfgen.canvas import Canvas

from app.routers import accounting, accounting_ledger as ledger, pds_purchase_orders as po, receipts
from app.services import pds_period_activity as period, pds_receipt_lines as lines, pds_receipt_register as register
from app.services import sdc_spending, statement_review
from test_mail_finance_776 import BILL, RECEIPT, ctx, req, submit

N = 100


@pytest.mark.parametrize("platform", ["pds", "sdc"])
def test_forwarded_bills_and_replays(req, platform):
    req.session["active_platform"] = platform
    for i in range(N):
        body = (BILL.replace("PO # PO-201", "").replace("VL-402", f"VL-{5000 + i}")
                .replace("140.52", f"{140 + i}.52").replace("12/02/", f"12/{1+i%28:02}/"))
        for expected in (True, False):
            row = submit(req, platform, body, "Supplier bill")
            auto = row.get("fields", row)["auto_filing"]
            assert auto["collection"] == "bills" and auto["created"] is expected
    bills = ledger.load(ledger.path(req, platform, "bills"))
    assert len(bills) == len({b["bill_number"] for b in bills}) == N
    assert sum(lines.cents(b["amount"]) for b in bills) == sum(14052 + 100*i for i in range(N))


    for i in range(N):
        payment = (RECEIPT.replace("Media Supply", "Valley Lumber").replace("42.25", f"{140+i}.52")
                   .replace("R-502", f"P-{i+7000}").replace("12-03", "12-29") + f"\nInvoice # VL-{5000+i}")
        for expected in (True, False):
            row = submit(req, platform, payment, "Your receipt")
            if platform == "pds":
                # A receipt claiming payment of a bill must not create a new PDS payment.
                assert row["state"] == "Review" and row.get("auto_reason") and not row.get("auto_filing")
            else:
                auto = row["fields"]["auto_filing"]
                assert auto["collection"] == "payments" and auto["created"] is expected
    payments = ledger.load(ledger.path(req, platform, "payments"))
    if platform == "pds":
        assert not payments
        req.session["accounting_pin_user"] = req.state.auth_user["id"]
        report = period.report(req, "2026-12-01", "2026-12-31")
        assert {e["metric"] for e in report["entries"]} == {"purchases"}
        assert sum(e["amount"] for e in report["entries"]) == sum(14052+100*i for i in range(N))
    else:
        assert len(payments) == N
        assert all(r["payment_status"] == "Paid" for r in ledger.bill_balances(bills, payments))


def test_atlas_statement_and_spending(req):
    for i in range(N):
        body = (RECEIPT.replace("R-502", f"R-{i+5000}").replace("42.25", f"{21+i}.19")
                .replace("12-03", f"12-{1+i%27:02}"))
        for expected in (True, False):
            row = submit(req, "sdc", body, "Your receipt")
            assert row["fields"]["auto_filing"]["created"] is expected
    csv = "Date,Description,Debit,Last 4,Receipt Number\n" + "".join(
        f"12/{2+i%27:02}/2026,Media Supply,{21+i}.19,2345,R-{i+5000}\n" for i in range(N))
    row = submit(req, "sdc", "Your monthly card statement is attached.", "Monthly card statement",
                 [("statement.csv", csv.encode())])
    result = statement_review.sdc_report(req, row["fields"]["auto_filing"]["record"])
    assert result["counts"] == {"Receipt matched": N}
    totals = sdc_spending.overview(req, period="all")["summary"]
    assert totals["included_count"] == N and lines.cents(totals["net"]) == sum(2119+100*i for i in range(N))


def upload(req, i, slip, **changes):
    number = f"R-{i:04}"
    page = BytesIO()
    canvas = Canvas(page, invariant=True)
    canvas.drawString(50, 760, f"Fuel Shop   12/{1+i%27:02}/2026   {number}")
    canvas.drawString(50, 730, f"Packing Slip   Tracking 1ZTEST{i:012}" if slip else
                      f"Receipt   Card ending 1234   Amount paid ${(4012+i)/100:.2f}")
    canvas.save()
    page.seek(0)
    params = dict(date=f"2026-12-{1+i%27:02}", employee="Other Person", vendor="Fuel Shop",
                  amount=(4012 + i) / 100, card_last4="1234", receipt_number=number,
                  notes="", category="Fuel", document_type="Packing Slip" if slip else "Receipt",
                  job_number="", customer="", stock_reference="", po_number="",
                  tracking_number=f"1ZTEST{i:012}" if slip else "",
                  expense_lines=json.dumps([dict(description="Wash cloth", category="Supplies", amount=1.25)]),
                  file=UploadFile(filename=f"{number}.pdf", file=page))
    params.update(changes)
    return receipts.create_receipt(req, **params)


def test_technician_uploads_statement_and_period(req):
    req.session["active_platform"] = "pds"
    po._write(po._paths(req)[0], [dict(id=f"order-{i}", po_number=f"PO-{1000+i}", vendor="Fuel Shop",
                                     tracking_number=f"1ZTEST{i:012}", status="Ordered") for i in range(N)])
    office = req.state.auth_user
    req.state.auth_role, req.state.auth_user = "tech", {"id": "u-d", "name": "Drew Hill"}

    async def batch(start, stop):
        for i in range(start, stop):
            for slip in (True, False):
                req.headers = {"X-Receipt-Request": str(uuid4())}
                first = (await upload(req, i, slip))["item"]
                retry = (await upload(req, i, slip))["item"]
                assert first["id"] == retry["id"] and first["employee"] == "Drew Hill"

    # Test either order of arrival including posting delays.
    asyncio.run(batch(0, N // 2))
    csv = "Date,Description,Debit,Card Last4,Receipt Number\n" + "".join(
        f"12/{2+i%27:02}/2026,Fuel Shop,{(4012+i)/100:.2f},1234,R-{i:04}\n" for i in range(N))
    req.state.auth_role, req.state.auth_user = "office_admin", office
    for expected in (True, False):
        row = submit(req, "pds", "Your monthly card statement is attached.", "Monthly card statement",
                     [("statement.csv", csv.encode())])
        assert row["auto_filing"]["created"] is expected
    req.state.auth_role, req.state.auth_user = "tech", {"id": "u-d", "name": "Drew Hill"}
    asyncio.run(batch(N // 2, N))
    req.state.auth_role, req.state.auth_user = "office_admin", office
    req.session["accounting_pin_user"] = office["id"]
    docs = receipts._load(receipts._paths(req)[1])
    assert len(docs) == 2 * N
    slips = [x for x in docs if x["document_type"] == "Packing Slip"]
    assert {s["po_id"] for s in slips if s["amount"] == 0} == {f"order-{i}" for i in range(N)}
    statements = accounting.read(accounting.paths(req), "statements")
    assert len(statements) == 1 and len(statements[0]["transactions"]) == N
    paid = {x["id"] for x in docs if x["document_type"] == "Receipt"}
    assert {tx.get("matched_receipt_id") for tx in statements[0]["transactions"]} == paid
    assert lines.link_exact_receipts(statements, docs) == 0

    def report():
        return period.report(req, "2026-12-01", "2026-12-31")

    pending = report()
    assert len(pending["flags"]) == N and not pending["entries"]
    for ident in paid:
        receipts.authorize_receipt(req, ident)
    approved = report()
    assert not approved["flags"] and len(approved["entries"]) == 2*N
    assert sum(r["amount"] for r in approved["entries"] if r["category"] == "Supplies") == N * 125
    assert sum(r["amount"] for r in approved["entries"]) == sum(4012+i for i in range(N))


def test_overlapping_card_exports_and_distinct_same_cost(req):
    req.session["active_platform"] = "pds"
    header = "Date,Description,Debit,Card ending,Transaction ID\n"
    tx = "12/09/2026,Metro Supply,21.10,1234,TX-100\n"

    def send(data):
        return submit(req, "pds", "Your monthly card statement is attached.", "Monthly card statement",
                      [("statement.csv", (header + data).encode())])

    repeated = send(tx + tx)
    assert repeated["state"] == "Review" and not repeated.get("auto_filing")
    assert not accounting.read(accounting.paths(req), "statements")
    first = send(tx + tx.replace("100", "101"))
    assert first["auto_filing"]["created"]
    overlap = send(tx.replace("21.10", "21.1") + tx.replace("100", "102"))
    assert overlap["state"] == "Review" and not overlap.get("auto_filing")
    saved, = accounting.read(accounting.paths(req), "statements")
    assert [row["transaction_ref"] for row in saved["transactions"]] == ["TX-100", "TX-101"]


@pytest.mark.parametrize("raw", ["{}", "null", "[0]", "{"])
def test_malformed_register_never_replaced_by_upload(req, raw):
    req.session["active_platform"] = "pds"
    path = receipts._paths(req)[1]
    path.write_text(raw)
    with pytest.raises(HTTPException, match="register"):
        asyncio.run(upload(req, 1, False))
    assert path.read_text() == raw and not list(path.parent.glob("*.pdf"))
    statement_path = accounting.paths(req) / "statements.json"
    statement_path.write_text(raw)
    with pytest.raises(HTTPException, match="register"):
        accounting.read(statement_path.parent, "statements")
    assert statement_path.read_text() == raw


@pytest.mark.parametrize("order", [{"deleted_at": "2026-12-01"}, {"status": "Draft"}, {"status": "Voided"}])
def test_inactive_order_cannot_claim_receipt_or_tracking(req, order):
    req.session["active_platform"] = "pds"
    po._write(po._paths(req)[0], [dict(id="one", po_number="PO-12345", tracking_number="1ZTEST", **order)])
    for record in [dict(po_number="PO-12345"), dict(document_type="Packing Slip", tracking_number="1ZTEST")]:
        register.link_order(req, record)
        assert "po_id" not in record


def test_technician_dates_are_reportable(req):
    req.session["active_platform"] = "pds"
    with pytest.raises(HTTPException, match="valid purchase"):
        asyncio.run(upload(req, 0, False, date="02/30/2026"))
    asyncio.run(upload(req, 0, False, date="12/02/2026"))
    record, = receipts._load(receipts._paths(req)[1])
    assert record["date"] == "2026-12-02"


def test_statement_uncertainty_and_duplicate_photos_do_not_inflate_totals():
    record = dict(id="first", vendor="Fuel Shop", amount="39.91", receipt_number="FS-001",
                  date="2026-12-01", authorization_status="Authorized", card_last4="1234")
    duplicate = dict(record, id="second", receipt_number=" fs-001 ", date="2026-12-03")
    distinct = dict(record, id="third", receipt_number="FS-002")
    later = dict(record, id="fourth", date="2026-12-26")
    charges = [dict(record, currency="CAD", expense_scope="business"),
               dict(record, direction_unknown=True, expense_scope="business")]
    for charge in charges:
        with pytest.raises(HTTPException, match="currency"):
            accounting.sanitize("statements", {"transactions": [charge]})
        assert not lines.matchable(charge, record)
    data = period.period_activity(date(2026, 12, 1), date(2026, 12, 31), dict(items=[], review=[]),
                                  [record, duplicate, distinct, later], [dict(transactions=charges)], [], [])
    assert sum(e["amount"] for e in data["entries"]) == 3 * 3991
    assert len(data["flags"]) == 3
    assert any("duplicate" in f["reason"] for f in data["flags"])
