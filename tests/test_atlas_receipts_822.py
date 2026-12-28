"""Atlas intake through local Resend-shaped fixtures. No mail or remote files."""

from concurrent.futures import ThreadPoolExecutor
from html import escape
from io import BytesIO
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from reportlab.pdfgen.canvas import Canvas
from test_meta_ad_receipts_813 import (
    ADMIN,
    FORWARD,
    SENDER,
    SUBJECT,
    BODY,
    records,
    store,
    atlas,
    center,
    ads,
    routes,
)
from test_pds_conversation_615 import ctx as ctx
from test_sdc_atlas_inbox_772 import req as req

SUMMARY = """This is not an invoice.
Transaction for
Example Company
Transaction ID
887733332211-443322109000
Payment summary
Amount billed
$25.00 USD
Date range
Dec 1, 2026, 4:00 AM - Dec 15, 2026 6:00 AM
Billing reason
Remaining ad costs at the end of the month.
Product type
Meta ads
Payment method
MasterCard · 1234
Reference number
AB12345D
Manage ads
Need help?"""
RECEIPT = """Merchant: Alpha Example
Receipt ID: R4999
Date paid: December 18, 2026
Amount paid: USD 49.95
Visa 3284"""
BILL = """Vendor: Foo Example
Invoice no: T4401
Invoice date: December 24, 2026
Due date: Jan 3, 2027
Amount due: USD 32.15"""


def pdf(text):
    raw = BytesIO()
    canvas = Canvas(raw)
    for i, line in enumerate(text.splitlines()):
        canvas.drawString(36, 790 - 18 * i, line)
    canvas.save()
    return raw.getvalue()


def incoming(
    req,
    monkeypatch,
    body,
    *,
    subject=SUBJECT,
    sender=SENDER,
    auth="pass",
    plain="",
    date="Thu, 24 Dec 2026 22:00:00 -0800",
):
    req.app.state.users_store = SimpleNamespace(
        list_users=lambda: [dict(role="office_admin", email="owner@example.test", active=True)]
    )
    html = (
        "<table>" + "".join("<tr><td>" + escape(line) + "</td></tr>" for line in body.splitlines()) + "</table>"
    )
    message = {
        "from": sender,
        "authentication": {"dmarc": auth},
        "text": plain,
        "html": html,
        "subject": subject,
        "headers": {"from": SENDER, "authentication-results": "dmarc=pass", "date": date},
    }
    event = dict(
        type="email.received",
        data=dict(email_id=str(uuid4()), received_for=["atlas@team.resend.app"], to=["forwarded@example.test"]),
    )
    monkeypatch.setattr(center, "provider", lambda _: message)
    return routes.mail_ticket(req, center.receive(req, event)["id"])


@pytest.mark.parametrize(
    "sender,day",
    [
        ("ads-noreply@support.facebookmail.com", "2026-12-24"),
        (ADMIN, "2026-12-25"),
        ("atlas@example.test", "2026-12-25"),
    ],
)
def test_issued_date_from_original_only(req, monkeypatch, sender, day):
    prefix = "" if sender.startswith("ads-") else "Fwd: "
    row = incoming(
        req,
        monkeypatch,
        (FORWARD if prefix else "") + SUMMARY,
        sender=sender,
        subject=prefix + SUBJECT,
        plain="Open this message in a browser.",
    )
    assert row["state"] == "Filed", row["fields"]
    [item] = records(req)
    assert item["date"] == day and item["amount"] == "25.00"
    assert item["reference"] == "887733332211-443322109000"
    assert row["fields"]["meta_date_source"] == "Original Meta receipt date"


@pytest.mark.parametrize(
    "replace,word",
    [
        ("Payment summary", "Payment requested"),
        ("Amount billed", "Campaign budget"),
        ("MasterCard · 1234", "Visa"),
        ("USD", "CAD"),
        ("Meta ads", "Meta ads\nBill to: Priority Door Systems"),
        ("Manage ads", "Payment pending"),
        ("Manage ads", "Amount due: USD 25.00"),
        ("Manage ads", "Amount paid $45.00"),
        ("Manage ads", "Payment date: unreadable"),
        ("Manage ads", "Transaction ID: XY2299"),
        ("Manage ads", "Payment failed"),
        ("Manage ads", "Refunded"),
    ],
)
def test_incomplete_or_conflicting_meta(req, monkeypatch, replace, word):
    row = incoming(req, monkeypatch, SUMMARY.replace(replace, word))
    assert row["state"] == "Review" and not records(req)


@pytest.mark.parametrize(
    "sender,auth,header",
    [
        (ADMIN, "pass", FORWARD.replace("Date:", "X-Header:")),
        (ADMIN, "pass", "Hold this please.\n" + FORWARD),
        (ADMIN, "pass", FORWARD.replace("facebookmail.com", "facebookmail.com.example.test")),
        ("unknown@example.test", "pass", FORWARD),
        ("atlas@example.test", "fail", FORWARD),
        (ADMIN, None, FORWARD),
        (ADMIN, "fail", FORWARD),
    ],
)
def test_forward_provenance(req, monkeypatch, sender, auth, header):
    row = incoming(req, monkeypatch, header + SUMMARY, sender=sender, auth=auth, subject="FW: " + SUBJECT)
    assert row["state"] == "Review" and not records(req)


def test_plain_html_disagree(req, monkeypatch):
    row = incoming(req, monkeypatch, BODY, plain=BODY.replace("25.00", "34.00"))
    assert row["state"] == "Review" and not records(req)


@pytest.mark.parametrize(
    "doc,collection,total,day",
    [(RECEIPT, "expenses", "49.95", "2026-12-18"), (BILL, "bills", "32.15", "2026-12-24")],
)
@pytest.mark.parametrize("attachment", [False, True])
def test_forwarded_documents(req, doc, collection, total, day, attachment):
    row = store(
        req,
        "" if attachment else doc,
        subject="FW: Document",
        sender=ADMIN,
        automatic=True,
        files=[("document.pdf", pdf(doc))] if attachment else (),
    )
    assert row["state"] == "Filed", row
    assert row["fields"]["auto_filing"]["collection"] == collection
    assert row["fields"]["amount"] == total and row["fields"]["date"] == day
    assert bool(records(req)) == (collection == "expenses")
    if collection == "bills":
        assert row["fields"]["due_date"] == "2027-01-03"


@pytest.mark.parametrize(
    "extra",
    [
        "Amount paid: $2.00",
        "Payment pending",
        "Do not file",
        "Not ours",
        "Customer: PDS",
        "Transaction date: 2026-05-02",
        "Receipt ID: R4411",
        "Refunded",
    ],
)
def test_other_conflicting_mail(req, extra):
    row = store(req, RECEIPT + "\n" + extra, subject="FW: Receipt", sender=ADMIN, automatic=True)
    assert row["state"] == "Review" and not records(req)


def old(req, *, sender="atlas@example.test", body=FORWARD + SUMMARY, version=2, warnings=(), **other):
    ident = uuid4().hex
    fields = dict(auto_intake="checked", direct_delivery=True, vendor="Meta for Business")
    fields.update(other)
    with atlas.database(req) as db:
        db.execute(
            """INSERT INTO tickets (id,source,received,subject,sender,original_sender,body,
                   kind,fields,warnings,version) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (
                ident,
                str(uuid4()),
                "2026-12-26",
                "FW: " + SUBJECT,
                sender,
                SENDER,
                body,
                "Inquiry",
                json.dumps(fields),
                json.dumps(warnings),
                version,
            ),
        )
    return ident


def test_recovery_and_repeat(req, monkeypatch):
    first = old(req)
    second = old(req, body=FORWARD + SUMMARY.replace("88773333", "99773333"))
    copy = old(req)
    before = ads.diagnostics(req.app.state.data_dir, app=req.app)
    assert before["sender_is_configured"] == before["recognized_summary"] == 3
    assert not records(req) and all(type(v) is int for v in before.values())
    monkeypatch.setenv("RENDER", "true")
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda _: atlas.recover_meta_forwards(req.app), range(4)))
    assert len(records(req)) == 2
    items = {r["id"]: r for r in atlas.listing(req)["items"]}
    assert sorted(items[i]["state"] for i in [first, second, copy]) == ["Filed", "Filed", "Linked expense"]
    assert len(records(req)) == 2
    totals = ads.diagnostics(req.app.state.data_dir, app=req.app)
    assert totals["expenses"] == 3 and totals["review"] == 0


@pytest.mark.parametrize(
    "change",
    [
        dict(version=3),
        dict(notes="Edited"),
        dict(sender="unknown@example.test"),
        dict(direct_delivery=False),
        dict(related_ticket="x"),
        dict(auto_reason="Check supplier"),
        dict(warnings=["Check file"]),
        dict(vendor="Different business"),
        dict(body=FORWARD + SUMMARY + "\nPayment failed"),
        dict(body=FORWARD + SUMMARY + "\nBill to: PDS"),
        dict(body="Do not file\n" + FORWARD + SUMMARY),
    ],
)
def test_respects_historical_holds(req, change):
    ident = old(req, **change)
    atlas.listing(req)
    assert not records(req)
    with atlas.database(req) as db:
        row = atlas.ticket(db, ident)
        assert row["kind"] == "Inquiry" and not row["fields"].get("meta_retry")


def test_multiple_meta_pdfs(req):
    files = [("ad-1.pdf", pdf(BODY)), ("ad-2.pdf", pdf(BODY.replace("54321-12345", "54321-99999")))]
    store(req, FORWARD, subject="FW: " + SUBJECT, sender=ADMIN, automatic=True, files=files)
    rows = atlas.listing(req)["items"]
    assert len(rows) == 2 and {r["state"] for r in rows} == {"Filed"}, rows
    assert len(records(req)) == 2


def test_companion_receipt(req):
    body = "From: Alpha Shop <sales@example.test>\nSubject: Receipt from Alpha Shop\n\nReceipt from Alpha Shop\nReceipt # XY-455\nPaid on December 21, 2026\nAmount paid: $14.00\nCloud hosting\nVisa 4242"
    files = [
        (
            "Invoice-A123.pdf",
            pdf("Vendor: Alpha Shop\nInvoice number A123\nInvoice total $14.00\nPaid in full"),
        ),
        (
            "Receipt-XY-455.pdf",
            pdf("Vendor: Alpha Shop\nInvoice number A123\nReceipt # XY-455\nAmount paid $14.00"),
        ),
    ]
    store(req, body, subject="FW: Receipt from Alpha Shop", sender=ADMIN, automatic=True, files=files)
    rows = atlas.listing(req)["items"]
    assert sorted(r["state"] for r in rows) == ["Filed", "Supporting copy"], [
        (r["state"], r["auto_reason"]) for r in rows
    ]
    assert len(records(req)) == 1


@pytest.mark.parametrize(
    "subject",
    [
        "Your receipt for Meta ads",
        "Receipt for your Meta ads",
        "Your receipt for Facebook ads",
        "Receipt for your ads",
    ],
)
def test_meta_brand_after_receipt(req, subject):
    row = store(
        req,
        FORWARD.replace(SUBJECT, subject) + SUMMARY,
        subject="Fwd: " + subject,
        sender=ADMIN,
        automatic=True,
    )
    assert row["state"] == "Filed" and len(records(req)) == 1


@pytest.mark.parametrize(
    "change", ["Amount paid $15.00", "Vendor: Other Shop", "Invoice number A124", "Amount due $14.00"]
)
def test_disagreeing_companion_receipts_held(req, change):
    body = "From: Alpha Shop <sales@example.test>\nSubject: Receipt from Alpha Shop\n\nReceipt from Alpha Shop\nReceipt # XY-455\nPaid on December 21, 2026\nAmount paid: $14.00\nCloud hosting\nVisa 4242"
    files = [
        (
            "Invoice-A123.pdf",
            pdf("Vendor: Alpha Shop\nInvoice number A123\nInvoice total $14.00\nPaid in full\n" + change),
        ),
        (
            "Receipt-XY-455.pdf",
            pdf("Vendor: Alpha Shop\nInvoice number A123\nReceipt # XY-455\nAmount paid $14.00"),
        ),
    ]
    store(req, body, subject="FW: Receipt from Alpha Shop", sender=ADMIN, automatic=True, files=files)
    assert not records(req)
    assert all(r["state"] not in ("Filed", "Linked expense") for r in atlas.listing(req)["items"])
