"""Authenticated vendor mail through the local receive handler, without posting receipts."""
import json
from io import BytesIO
from uuid import uuid4

import pytest
from reportlab.pdfgen.canvas import Canvas

from app.routers import pds_moses_center as center, pds_purchase_orders as orders
from app.services import mail_finance, moses_mail_actions as actions, pds_desktop_stock
from app.services import moses_pds_po_sources_613 as vendors, pds_shipment_inbox, pds_shipment_tracking
from app.services.pds_ticket_mail import Sources
from test_po_evidence_809 import CODE, ORDER, PARCEL, ctx, req, seed, stored


def pdf(*extra):
    buf = BytesIO()
    page = Canvas(buf, invariant=True)
    for i, line in enumerate(("Packing slip #4627", "Purchase Order No.: 127", "Quantity shipped: 2", *extra)):
        if i and i % 30 == 0:
            page.showPage()
        page.drawString(40, 730-18*(i % 30), line)
    page.save()
    return buf.getvalue()


@pytest.fixture
def order(req, monkeypatch):
    req.session["active_platform"] = "pds"
    req.state.original_parts = (req.app.state.data_dir / "parts_catalog.json").read_bytes()
    job = req.app.state.calendar_store.create_job(dict(
        customer="Test Site", address="12 Test Street", status="Parts on Order", date="2026-12-20"))
    monkeypatch.setattr(vendors, "_suppliers", lambda _: [
        dict(id="sample", name="Sample Hardware", email="parts@supply.test", contact_emails="ship@supply.test"),
        dict(id="other", name="Other Hardware", email="shipping@other.test"),
    ])
    return dict(ORDER, job_id=job["id"], quantity=2)


@pytest.fixture
def incoming(req, monkeypatch, order):
    """Stub the provider response and streaming CDN. Authentication and classification are real."""
    def send(subject, body, *, files=(), sender="ship@supply.test", dmarc="pass", source=None):
        source = source or str(uuid4())
        event = dict(type="email.received", data=dict(email_id=source, to=["moses@team.resend.app"]))

        def provider(path):
            if path == source:
                return {"from": sender, "subject": subject, "text": body,
                        "authentication": {"dmarc": dmarc}, "attachments": [{} for _ in files]}
            assert path == source+"/attachments"
            return dict(data=[dict(filename=f"slip-{i}.pdf", size=len(content),
                                   download_url=f"https://cdn.resend.app/{i}")
                              for i, content in enumerate(files)])

        class Download:
            status_code = 200

            def __init__(self, url, **kwargs):
                assert url.startswith("https://cdn.resend.app/")
                self.content = files[int(url.rsplit("/", 1)[1])]

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def iter_content(self, size):
                yield self.content

        monkeypatch.setattr(center, "provider", provider)
        monkeypatch.setattr(center.requests, "get", Download)
        center.receive(req, event)
        center.receive(req, event)
        with center.database(req) as db:
            docs = db.execute("SELECT data FROM cases WHERE source=?", (source,)).fetchall()
        assert len(docs) == 1
        return json.loads(docs[0][0])
    return send


def no_receipt(req):
    assert not orders._receive_events(req, "pds")
    assert not pds_desktop_stock.path(req).exists()
    assert (req.app.state.data_dir / "parts_catalog.json").read_bytes() == req.state.original_parts
    for name in ("expenses", "bills", "payments"):
        path = mail_finance.record_store(req, "pds", name)[1]
        assert not path.exists() or not json.loads(path.read_text())


@pytest.mark.parametrize("subject,body,original", [
    pytest.param("Packing slip", "Please see attached.", pdf(), id="pdf"),
    pytest.param("Your order documents", "The paperwork is attached.", pdf(), id="pdf-only"),
    ("Packing list", "P.O. #127\nQuantity shipped: 2", None),
    ("Shipped", "Packing slip #562\nYour PO #: PO-00127\n2 units", None),
    ("Packing-slip", "PO #00127", None),
])
def test_supplier_slip_is_job_evidence_only_and_an_undo_survives_replay(req, incoming, order, subject, body, original):
    path = seed(req, order)
    before = path.read_bytes()
    source = str(uuid4())
    row = incoming(subject, body, files=(original,) if original else (), source=source)
    assert row["mail_trust"] == "vendor:sample"
    assert (row["kind"], row["state"]) == ("Shipment", "Approved"), row.get("auto_reason")
    assert row["packing_source"] == row["order_id"] == order["id"]
    assert row["packing_job"] == order["job_id"] and row["lane"] == "Parts & shipping"
    assert row["auto_notice"] and not row.get("auto_filing") and not row.get("routing_pending")
    assert len([entry for entry in row["history"] if entry.get("actor") == "Moses"]) == 1
    assert Sources(req).links(row) == {order["job_id"]: "Packing slip"}
    job = {"id": order["job_id"]}
    pds_shipment_tracking.attach_to_jobs(req, [job])
    assert job["shipments"] == [dict(po=order["po_number"], status="Packing slip linked")]
    if original:
        assert row["packing_file"] == row["files"][0]["id"]
        assert center.attachment(req, row["packing_file"]).body == original
    else:
        assert not row["packing_file"]
    actions.undo(req, row["id"], row["version"], "reviewer")
    pds_shipment_inbox.recheck(req, after_sync=True)
    after = incoming(subject, body, source=source)
    assert after["state"] == "Review" and not Sources(req).links(after)
    assert not any(after.get(key) for key in ("order_id", "packing_source", "packing_job", "packing_file"))
    if original:
        assert center.attachment(req, row["packing_file"]).body == original
    assert path.read_bytes() == before
    no_receipt(req)


@pytest.mark.parametrize("subject,reference,kind", [
    ("Order received", "Your PO Reference: 127", "Order confirmation"),
    ("Purchase order acknowledged", "P.O. #127", "Order confirmation"),
    ("Confirmation of your purchase order", "PO number 00127", "Order confirmation"),
    ("Purchase order accepted", "Purchase Order #PO-00127", "Order confirmation"),
    ("Shipping notice", "Customer PO No. 00127", "Shipment"),
    ("Dispatch confirmation", "Purchase order number is 127", "Shipment"),
    ("Advance shipment notice", "P. O. #00127", "Shipment"),
    ("Shipping advice", "PO-00127", "Shipment"),
])
def test_supplier_notices_link_without_inventing_a_parcel(req, incoming, order, subject, reference, kind):
    path = seed(req, order)
    row = incoming(subject, reference)
    assert (row["kind"], row["state"]) == (kind, "Approved"), row.get("auto_reason")
    assert row["auto_notice"] and row["order_id"] == order["id"]
    assert not (row.get("tracking") or row.get("packing_source") or row.get("auto_filing"))
    assert orders._read(path, []) == [order]
    no_receipt(req)


@pytest.mark.parametrize("body,files,kwargs", [
    ("PO #127", (), {"sender": "shipping@other.test"}),
    ("PO #127", (), {"sender": "unknown@unknown.test"}),
    ("PO #127", (), {"dmarc": "fail"}),
    ("PO #127\nMerchant: Unrelated Vendor", (), {}),
    ("PO #127 and PO #229", (), {}),
    ("PO #127\nOnly partial shipment", (), {}),
    ("PO #127\nPlease review discrepancy", (), {}),
    ("PO #127\nHold", (), {}),
    ("PO #127\nDamaged items", (), {}),
    ("PO #127\nPO #228", (pdf(),), {}),
    ("Attached.", (pdf(), pdf()), {}),
    ("Attached.", (pdf("Supplier: Different Vendor"),), {}),
    ("Attached.", (pdf("Discrepancy"),), {}),
    ("Attached.", (pdf("Partial shipment", PARCEL),), {}),
])
def test_supplier_slip_exceptions_do_not_apply_even_after_recheck(req, incoming, order, body, files, kwargs):
    path = seed(req, order)
    row = incoming("Packing slip", body, files=files, **kwargs)
    pds_shipment_inbox.recheck(req, after_sync=True)
    saved = stored(req, row["id"])
    assert saved["state"] == "Review" and not saved.get("order_id")
    assert not any(saved.get(key) for key in ("auto_notice", "packing_source", "auto_filing", "auto_shipment"))
    assert orders._read(path, []) == [order]
    no_receipt(req)


def test_missing_supplier_po_links_after_creation_only_when_unique(req, order, incoming):
    row = incoming("Packing slip", "PO #127\nQuantity shipped: 2")
    assert row["state"] == "Review" and not row.get("order_id")
    seed(req, order, dict(order, id="second", po_number="PO-127"))
    pds_shipment_inbox.recheck(req)
    assert not stored(req, row["id"]).get("order_id")
    path = seed(req, order)
    pds_shipment_inbox.recheck(req, after_sync=True)
    saved = stored(req, row["id"])
    assert saved["state"] == "Approved" and saved["packing_source"] == order["id"]
    pds_shipment_inbox.recheck(req, after_sync=True)
    assert stored(req, row["id"]) == saved and orders._read(path, []) == [order]
    no_receipt(req)


def test_parcel_on_vendor_slip_adds_tracking_only_and_is_reversible(req, incoming, order):
    path = seed(req, order)
    row = incoming("Packing slip", "PO #127\n"+PARCEL)
    assert row["auto_shipment"] and row["packing_source"] == order["id"]
    updated, = orders._read(path, [])
    assert updated["received_status"] == "Not received" and updated["tracking_number"] == CODE
    assert list(updated["shipment_notices"]) == [CODE]
    no_receipt(req)
    actions.undo(req, row["id"], row["version"], "reviewer")
    assert orders._read(path, []) == [order] and not stored(req, row["id"]).get("packing_source")


@pytest.mark.parametrize("changed", [
    {"status": "Cancelled"}, {"status": "Draft"}, {"received_status": "Received"},
    {"platform": "sdc"}, {"supplier_id": "other"}, {"deleted_at": "2026-12-15"},
])
def test_ineligible_orders_are_never_selected(req, incoming, order, changed):
    candidate = dict(order, **changed)
    path = seed(req, candidate)
    row = incoming("Packing slip", "PO #127")
    assert not row.get("order_id") and not row.get("packing_source")
    assert orders._read(path, []) == [candidate]
    no_receipt(req)


@pytest.mark.parametrize("body", [
    "Please dispatch a technician to repair our door. PO #127",
    "Can you confirm dispatch for service at our site? Purchase order #127",
    "PO #127. Please confirm when you can send a tech.",
])
def test_dispatch_service_requests_cannot_be_file_only_confirmations(req, incoming, order, body):
    path = seed(req, order)
    row = incoming("Dispatch confirmation", body)
    assert row["state"] == "Review" and not row.get("order_id")
    assert orders._read(path, []) == [order]
    no_receipt(req)


def test_parcel_and_original_pdf_stay_together(req, incoming, order):
    path = seed(req, order)
    original = pdf("Vendor: Sample Hardware", PARCEL)
    row = incoming("Shipping notice", "Your order documents are attached.", files=(original,))
    assert row["state"] == "Approved" and row["order_id"] == order["id"]
    assert row["packing_file"] and center.attachment(req, row["packing_file"]).body == original
    assert row["packing_source"] == order["id"] and row["tracking"] == CODE
    updated, = orders._read(path, [])
    assert updated["tracking_number"] == CODE and updated["received_status"] == "Not received"
    no_receipt(req)


@pytest.mark.parametrize("exception", ["Short shipped", "Discrepancy", "Credit memo", "Amount due", "Short-shipped"])
def test_packing_exception_beyond_card_excerpt_blocks_tracking(req, incoming, order, exception):
    path = seed(req, order)
    original = pdf(PARCEL, *(["Stainless steel door hardware and fitting kit, satin finish"] * 27), exception)
    row = incoming("Packing slip", "See attached.", files=(original,))
    assert exception not in row["files"][0]["excerpt"]
    assert row["tracking"] == CODE and any("full supplier attachment" in msg for msg in row["warnings"])
    pds_shipment_inbox.recheck(req, after_sync=True)
    saved = stored(req, row["id"])
    assert saved["state"] == "Review" and not saved.get("order_id")
    assert not saved.get("auto_shipment") and not saved.get("packing_source")
    assert orders._read(path, []) == [order]
    no_receipt(req)


@pytest.mark.parametrize("changes", [{"job_id": "another-job"}, {"po_number": "PO-00401"}])
def test_packing_slip_badge_does_not_follow_reassigned_or_renumbered_order(req, incoming, order, changes):
    seed(req, order)
    row = incoming("Packing slip", "PO #127")
    assert row["state"] == "Approved" and row["packing_source"] == order["id"]
    moved = dict(order, **changes)
    seed(req, moved)
    job = {"id": moved["job_id"]}
    pds_shipment_tracking.attach_to_jobs(req, [job])
    assert not job.get("shipments") and not job.get("shipment_labels")
    assert not Sources(req).links(row)
    assert stored(req, row["id"]) == row


def test_clipped_pdf_page_must_be_reviewed_before_linking(req, incoming, order, monkeypatch):
    from pypdf import PageObject
    original = PageObject.extract_text

    def large_page(self, *args, **kwargs):
        return original(self, *args, **kwargs) + ("\nHardware " * 2100) + "\nPO #999"

    monkeypatch.setattr(PageObject, "extract_text", large_page)
    path = seed(req, order)
    row = incoming("Packing slip", "See attached.", files=(pdf(PARCEL),))
    assert any("original PDF" in msg for msg in row["warnings"])
    assert row["state"] == "Review" and not row.get("order_id")
    assert orders._read(path, []) == [order]
    no_receipt(req)
