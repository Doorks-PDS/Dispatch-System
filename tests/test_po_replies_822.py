"""Customer PO replies projected from a synthetic, read-only Moses inbox."""
from contextlib import closing
from io import BytesIO
from types import SimpleNamespace
import json
import sqlite3

import pytest
from fastapi import HTTPException
from reportlab.pdfgen.canvas import Canvas

from app.services import pds_po_replies as replies
from app.services.pds_invoice_purpose import PO_UPDATE_NOTE
from test_pds_document_activity_609 import ctx as ctx


TOPIC = "Re: PO update requested · Invoice #JS00822 · PO #OLD-1"
REPLY = "Please use revised PO #NEW-421 and reupload the invoice."
BUYER = "Buyer <buyer@example.test>"


@pytest.fixture
def inbox(ctx):
    doc, job = ctx.add("invoice", "JS00822")
    doc.update(po_number="OLD-1", job_number="1226-18", customer_id="acct")
    job.update(po_number="OLD-1", job_number="1226-18", customer_id="acct", contact_email="buyer@example.test")
    ctx.save()
    state = ctx.request.app.state
    state.documents_store.list_indexed_documents = lambda: ctx.docs
    db = state.data_dir / "moses_intake.sqlite3"

    def incoming(subject=TOPIC, body=REPLY, sender=BUYER, files=(), **values):
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("CREATE TABLE IF NOT EXISTS cases(id TEXT PRIMARY KEY,source TEXT UNIQUE,data TEXT)")
            conn.execute("CREATE TABLE IF NOT EXISTS files(id TEXT,case_id TEXT,name TEXT,content BLOB)")
            ident = "%032x" % (conn.execute("SELECT count(*) FROM cases").fetchone()[0]+1)
            metadata = []
            for index, (name, excerpt, raw) in enumerate(files):
                key = ident + str(index)
                conn.execute("INSERT INTO files VALUES (?,?,?,?)", (key, ident, name, raw))
                metadata.append(dict(id=key, name=name, excerpt=excerpt))
            row = dict(id=ident, subject=subject, body=body, sender=sender, state="Review",
                       received_at="2026-12-28T19:00:00+00:00", version=3, files=metadata,
                       kind="Invoice correspondence", channel="Email", job_id="")
            row.update(values)
            conn.execute("INSERT INTO cases VALUES (?,?,?)", (ident, "incoming-"+ident, json.dumps(row)))
            return ident

    def dispatch(qb="", **overrides):
        event = ctx.sent(doc)
        event["snapshot"].update(to="ap@example.test", to_recipients=["ap@example.test"],
                                 quickbooks_number=qb, service_note=PO_UPDATE_NOTE)
        event.update(overrides)
        ctx.save()
        return event

    def review():
        ctx.save()
        before = {p: p.read_bytes() for p in state.data_dir.rglob("*") if p.is_file()}
        items = replies.candidates(ctx.request)
        assert before == {p: p.read_bytes() for p in state.data_dir.rglob("*") if p.is_file()}
        return items

    return SimpleNamespace(incoming=incoming, dispatch=dispatch, review=review,
                           state=state, doc=doc, job=job, ctx=ctx)


def test_empty_inbox_does_not_create_or_modify_stores(inbox):
    assert inbox.review() == []
    assert not (inbox.state.data_dir / "moses_intake.sqlite3").exists()


@pytest.mark.parametrize("role,platform", [("office","pds"),("lead","pds"),("tech","pds"),("office_admin","sdc")])
def test_signed_in_admin_only(inbox, role, platform):
    inbox.ctx.request.state.auth_role = role
    inbox.ctx.request.session["active_platform"] = platform
    with pytest.raises(HTTPException) as error:
        inbox.review()
    assert error.value.status_code == 403


@pytest.mark.parametrize("body,expected", [
    ("Please use purchase order number: AL-98/99.", "AL-98/99"),
    ("The correct P.O. is 0003009.", "0003009"),
    ("Please reference PO Number PO-1194 on the invoice.", "PO-1194"),
    ("We've increased PO #OLD-1. Please resubmit.", "OLD-1"),
    ("The PO remains the same. New total: $2,345.12.", "OLD-1"),
    ("Use PO #BX-765.\n> PO #OLD-1 invoice JS99999", "BX-765"),
    ("Use PO #BX-765.\nOn Friday, we wrote:\nInvoice #JS00888 · PO #BAD-65", "BX-765"),
    ("PO #77441 has been revised.\n-----Original Message-----\nPlease ignore PO 8892.", "77441"),
])
def test_only_current_customer_words_are_evidence(inbox, body, expected):
    ident = inbox.incoming(body=body)
    result, = inbox.review()
    assert result["id"] == ident and result["version"] == 3
    assert result["number"] == "JS00822" and result["job_id"] == inbox.job["id"]
    assert result["sender"] == "buyer@example.test" and result["invoice_reference"] == "JS00822"
    assert result["po_number"] == expected and not result["warning"]
    assert "JS99999" not in result["evidence"] and "BAD-65" not in result["evidence"]
    if "$" in body:
        assert result["amount"] == "2345.12"


def test_replies_in_received_order_and_existing_link_remains_visible(inbox):
    first = inbox.incoming(received_at="2026-12-28T14:31:00-08:00", job_id=inbox.job["id"])
    last = inbox.incoming(received_at="2026-12-28T22:30:00Z")
    inbox.job["po_number"] = inbox.doc["po_number"] = "NEW-421"
    result = inbox.review()
    assert [r["id"] for r in result] == [first, last]
    assert result[0]["linked_job_id"] == inbox.job["id"]


def test_unique_sent_snapshot_for_quickbooks_number(inbox):
    inbox.dispatch("QB-4198")
    inbox.incoming(subject=TOPIC.replace("JS00822","QB-4198"), sender="ap@example.test")
    result, = inbox.review()
    assert result["number"] == "JS00822" and result["invoice_reference"] == "QB-4198"
    assert result["po_number"] == "NEW-421"


@pytest.mark.parametrize("change", ["wrong_job","wrong_company","not_sent","future_send","same_qb_number"])
def test_never_resolve_qb_number_on_conflict(inbox, change):
    event = inbox.dispatch("QB-4198")
    if change == "wrong_job":
        event["snapshot"]["job_id"] = "another"
    elif change == "wrong_company":
        event["snapshot"]["customer"] = "Someone Else"
    elif change == "not_sent":
        event.update(state="uncertain")
    elif change == "future_send":
        event.update(completed_at="2027-01-01T00:00:00Z")
    else:
        inbox.dispatch("QB-4198")["snapshot"]["number"] = "JS00900"
    inbox.incoming(subject=TOPIC.replace("JS00822","QB-4198"), sender="ap@example.test")
    result, = inbox.review()
    assert result["warning"] and not (result["job_id"] or result["number"] or result["po_number"])


@pytest.mark.parametrize("extra", [
    dict(sender="buyer@elsewhere.test"),
    dict(subject="RE: PO update requested · Invoice #JS00823"),
    dict(subject="Revised PO #13812"),
    dict(body="Change the PO to KD-8192 for JS00992."),
    dict(body="Please use new PO #1363 for job #1226-72."),
    dict(directory_links={"customer_id":"other"}),
    dict(job_id="another-job"),
])
def test_unknown_sender_mixed_account_and_ambiguous_requests_stay_unlinked(inbox, extra):
    inbox.incoming(**extra)
    result, = inbox.review()
    assert result["warning"] and not (result["job_id"] or result["number"] or result["po_number"])


@pytest.mark.parametrize("change", ["company","account","missing","platform","duplicate"])
def test_revalidate_saved_document_and_job(inbox, change):
    inbox.incoming()
    if change == "company":
        inbox.doc["customer"] = "Other Company"
    elif change == "account":
        inbox.doc["customer_id"] = "different"
    elif change == "missing":
        inbox.doc["job_id"] = "missing"
    elif change == "platform":
        inbox.job["platform"] = "sdc"
    else:
        inbox.ctx.docs.append(dict(inbox.doc))
    result, = inbox.review()
    assert result["warning"] and not result["number"] and not result["po_number"]


@pytest.mark.parametrize("body", [
    "All done, please resubmit.",
    "Here are PO #NEW-1 and PO #NEW-2.",
    "Do not use PO #12345.",
    "The old PO #OLD-1 is wrong.",
    "Will update PO #9999 next week.",
    "PO #12345 or PO #12346?",
    "Please use PO #NEW-1. Updated total $102.00 and new amount $532.00.",
])
def test_ambiguous_conditional_or_missing_number_needs_manual_confirmation(inbox, body):
    inbox.incoming(body=body)
    result, = inbox.review()
    assert result["job_id"] and result["warning"] and not result["po_number"]


@pytest.mark.parametrize("data", [
    dict(invoice_po_action={"action":"dismissed"}), dict(channel="Phone"), dict(kind="Spam"),
    dict(state="Denied"), dict(inbox_folder="Trash"), dict(moses_cc=True), dict(reply_example=True),
    dict(body="Thanks!\nOn Tuesday Moses wrote:\nPO #OLD-1"),
    dict(subject="Automatic reply: "+TOPIC, body="I am unavailable."),
    dict(subject="Order confirmation #944",body="New PO #211, invoice JS00822"),
    dict(subject="A different service request", body="Our main door is dragging."),
])
def test_not_a_po_response(inbox, data):
    inbox.incoming(**data)
    assert inbox.review() == []


def test_verified_directory_contact_and_ambiguous_contact(inbox):
    contacts = [dict(customer_id="acct", email="manager@example.test")]
    inbox.state.crm_store = SimpleNamespace(list_customers=lambda: [], list_contacts=lambda: contacts)
    inbox.incoming(sender="manager@example.test")
    assert inbox.review()[0]["number"] == "JS00822"
    contacts.append(dict(customer_id="another", email="manager@example.test"))
    assert not inbox.review()[0]["number"]


def test_trusted_forward_does_not_use_old_or_office_po(inbox):
    body = ("FYI PO #OFFICE-1\n-----Forwarded message-----\nFrom: Buyer <buyer@example.test>\n"
            "Subject: "+TOPIC+"\n\nHere is the revised PO #NEW-421.\nOn Friday we wrote:\nPO #OLD-1")
    inbox.incoming(subject="FW: "+TOPIC, body=body, sender="office@prioritydoors.com", mail_trust="office")
    inbox.incoming(subject="FW: "+TOPIC, body=body, sender="unknown@example.test")
    untrusted, trusted = inbox.review()
    assert trusted["po_number"] == "NEW-421" and trusted["sender"] == "buyer@example.test"
    assert not untrusted["job_id"] and untrusted["warning"]


def test_short_cover_and_readable_customer_pdf(inbox):
    buf = BytesIO()
    canvas = Canvas(buf)
    canvas.drawString(20, 700, "Purchase Order Number: PO-77384")
    canvas.drawString(20, 660, "Invoice #JS00822")
    canvas.drawString(20, 620, "Order Total: $1,245.26")
    canvas.save()
    inbox.incoming(body="Please see attached.", files=[("New PO.pdf", "", buf.getvalue())])
    result, = inbox.review()
    assert result["po_number"] == "PO-77384" and result["amount"] == "1245.26"
    assert result["files"][0]["name"] == "New PO.pdf"
    assert "PO-77384" in result["evidence"] and "OLD-1" not in result["evidence"]


def test_conflicting_pdf_and_text_require_review(inbox):
    inbox.incoming(files=[("Revised PO.pdf", "Purchase Order #ANOTHER-55", b"%PDF")])
    result, = inbox.review()
    assert result["warning"] and not result["po_number"]


def test_never_extract_a_po_from_a_filename(inbox):
    inbox.incoming(body="See attached.", files=[("PO_11998.pdf", "", b"unreadable")])
    result, = inbox.review()
    assert result["warning"] and not result["po_number"]


def test_moses_intake_and_quoted_subject(inbox):
    from app.routers import pds_moses_center as center

    data = center.Input(subject=TOPIC, sender=BUYER, body=REPLY)
    ident = center.store(inbox.ctx.request, data, 'original-822', auto_route=True)
    result, = inbox.review()
    assert result["id"] == ident and result["number"] == "JS00822"
    assert not result["warning"] and result["po_number"] == "NEW-421"


@pytest.mark.parametrize("body", [
    "Please change PO 12345 to 2312.",
    "Please use new PO #4500-A or 4500-B.",
    "Use PO 3565 and 3566 for invoice JS00822.",
    "Please use either PO #4391, #4392.",
])
def test_an_unlabelled_second_number_is_not_safe(inbox, body):
    inbox.incoming(body=body)
    result, = inbox.review()
    assert result["warning"] and not result["po_number"]


@pytest.mark.parametrize("body,number", [
    ("It is approved. Use PO-77624.", "PO-77624"),
    ("Please reference PO14781.", "PO14781"),
    ("Please reference PO #PO-14781.", "PO-14781"),
    ("Your purchase order is now Rev-0421.", "Rev-0421"),
    ("The PO has not changed. The limit is now $525.00.", "OLD-1"),
])
def test_explicit_customer_reference_is_preserved(inbox, body, number):
    inbox.incoming(body=body)
    result, = inbox.review()
    assert result["po_number"] == number and not result["warning"]


def test_new_message_subject_is_distinct_from_quoted_reply_subject(inbox):
    inbox.incoming(subject="Revised PO #3564 · Invoice JS00822", body="Please reupload.")
    inbox.incoming(subject="Re: Revised PO #3564 · Invoice JS00822", body="Please reupload.")
    reply, message = inbox.review()
    assert message["po_number"] == "3564"
    assert not reply["po_number"] and reply["warning"]


def test_supplier_documents_are_not_po_replies(inbox):
    inbox.incoming(subject="Invoice #5048", sender="sales@example.test",kind="Supplier bill",
                   body="Your invoice against PO #11991 is ready. Please use our new payment address.")
    assert inbox.review() == []


def test_check_scan_against_original(inbox):
    inbox.incoming(body="Please see attached.", files=[("po_scan.pdf","Purchase Order #22461",b"%PDF")],
                   warnings=["Verify the scanned text against po_scan.pdf."])
    result, = inbox.review()
    assert result["po_number"] == "22461" and "original attachment" in result["warning"]


def test_renamed_staff_forward_uses_original_invoice_reference(inbox):
    body = ("Please handle this\n-----Forwarded message-----\nFrom: Buyer <buyer@example.test>\n"
            "Sent: Monday\nSubject: "+TOPIC+"\n\nRevised PO #GW-483. Please resubmit.")
    inbox.incoming(subject="FW: Please process", body=body, sender="office@prioritydoors.com", mail_trust="office")
    result, = inbox.review()
    assert result["number"] == "JS00822" and result["po_number"] == "GW-483"


def test_same_po_does_not_silently_accept_a_different_current_number(inbox):
    inbox.incoming(body="Same PO. The new total is $1,175.00.")
    inbox.doc["po_number"] = "DIFFERENT-44"
    result, = inbox.review()
    assert not result["po_number"] and result["warning"]


@pytest.mark.parametrize("text", [
    "PO-4432 is no longer valid.",
    "PO #4432 was rejected.",
    "This PO #4432 expired.",
    "PO #4432 is still awaiting approval.",
    "We haven’t approved PO #4432 yet.",
    "PO #4432 hasn't been approved.",
    "PO #4432 has not yet been authorized.",
    "We are working on PO #4432.",
    "The PO #4432 is being reviewed.",
    "New PO #4432 will be approved next week.",
    "Use PO #4432 once purchasing approves it.",
    "Use PO #4432 if you receive approval.",
    "PO #4432 requires manager approval.",
    "We'll send PO #4432 tomorrow.",
    "We’re working on the revision to PO #4432.",
    "PO #4432 is under review.",
    "Use PO #4432 after it is approved.",
    "Use PO #4432 subject to final approval.",
    "PO #4432 is valid only when authorized.",
    "PO #4432 has been revoked.",
    "PO #4432 needs to be approved.",
    "PO #4432 has been submitted for final approval.",
    "PO #4432 is with purchasing. We’ll issue it tomorrow.",
    "Use PO #4432 upon final approval.",
])
def test_invalid_incomplete_or_future_authorization_is_never_prefilled(inbox, text):
    inbox.incoming(body=text)
    result, = inbox.review()
    assert result["number"] == "JS00822" and result["warning"]
    assert not result["po_number"] and not result["amount"]


@pytest.mark.parametrize("text", [
    "We raised the PO to 4550.50.",
    "PO is 980.00 now, resubmit.",
    "The PO is 4,550.50 for the job.",
    "We increased the PO to 7000.",
    "PO is 500 USD.",
    "PO number: 99.95.",
    "We increased our purchase order to 4500.",
])
def test_dollar_amount_is_not_an_order_number(inbox, text):
    inbox.incoming(body=text)
    result, = inbox.review()
    assert result["warning"] and not result["po_number"]


@pytest.mark.parametrize("excerpt", [
    "Purchase order #NEW-421\nStatus: REJECTED",
    "Purchase order #NEW-421\nPO still awaiting approval.",
    "EXPIRED",
    "NOT APPROVED",
    "Status: under\nreview",
])
def test_attachment_status_must_not_be_overruled_by_a_cover_email(inbox, excerpt):
    inbox.incoming(files=[("Purchase order.pdf", excerpt, b"%PDF")])
    result, = inbox.review()
    assert result["warning"] and not result["po_number"]


def test_explicit_price_edit_requires_review_even_if_the_po_is_clear(inbox):
    inbox.incoming(body="Use PO 123. Edit amount to $500.")
    result, = inbox.review()
    assert result["po_number"] == "123" and result["amount"] == "500.00"
    assert "amount change" in result["warning"]


def test_negative_status_only_in_older_quoted_text_does_not_override_latest_reply(inbox):
    inbox.incoming(body="PO #NEW-421 has been approved.\nOn Tuesday, Buyer wrote:\nPO #NEW-421 is pending.")
    result, = inbox.review()
    assert result["po_number"] == "NEW-421" and not result["warning"]
