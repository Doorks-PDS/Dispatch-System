"""File a verified invoice acknowledgment in Reviewed, without resolving the case."""
from datetime import datetime, timezone
import json
import os
import re

from fastapi import HTTPException

from app.services import moses_pds_document_email as mail, pds_inquiry_reading as reading
from app.services import pds_mail_routing as routing

# Narrow subjects only. Match the entire outgoing subject against the sent ledger as well.
SUBJECT = re.compile(
    r"(?P<prefix>re|auto(?:matic)?[ -]?reply): *(?P<issued>invoice #(?P<number>JS\d{5,}) - .+)", re.I)
THANKS = re.compile(
    r"(?:received[,! .]+)?(?:thanks|thank you)(?: (?:very much|so much|for sending (?:this|that|it)(?: over)?))?[.!]*", re.I)
RECEIPT = re.compile(
    r"(?:(?:we(?:['’]ve| have)? received (?:your|the) invoice|your invoice (?:has been|was) received)"
    r"(?:[.!] (?:thank you|this mailbox is not monitored|do not reply(?: to this email)?))?[.!]*)", re.I)
PROTECTED = (
    "inbox_folder", "history", "intake_reviewed", "owner", "note", "job_id", "job_number", "reply_job_id",
    "reply_id", "reply_owner", "auto_intake", "auto_filing", "payment_confirmation", "bill_id", "payment_id",
    "expense_id", "statement_id", "mail_signal", "files", "warnings", "mail_cc", "moses_cc", "forwarded_by",
    "original_sender", "entered_by", "reply_example", "document_change", "billing_review", "acceptance",
    "work_order_review", "suggested_work", "po_number", "triage", "ticket_override", "portal_anchors",
    "signature_review", "auto_visit", "inbox_followup", "source_links", "mail_trust", "pickup_pending",
)


def _text(value):
    return " ".join(value.split())


def authenticated(email):
    """Only trust provider metadata on the original inbound event, never text or copied headers."""
    auth = email.get("authentication")
    if (not isinstance(auth, dict) or auth.get("dmarc") != "pass" or email.get("attachments")
            or email.get("cc") or email.get("bcc") or email.get("reply_to")):
        return False
    if not SUBJECT.fullmatch(email.get("subject") or "") or not (email.get("text") or "").strip():
        return False
    headers = email.get("headers") or {}
    if not isinstance(headers, dict) or any(
        value and str(field).casefold() in {"cc", "bcc", "reply-to", "list-unsubscribe", "resent-from"}
        for field, value in headers.items()
    ):
        return False
    # The plain text alternative cannot hide a request made in the rendered email.
    if email.get("html"):
        from app.routers.pds_moses_center import PlainHTML
        parser = PlainHTML()
        parser.feed(email["html"])
        parser.close()
        if parser.links or _text("".join(parser.parts)) != _text(email["text"]):
            return False
    return True


def _issued(req, row, title, sender):
    """Metadata-only check. A webhook has no office user or permission to read document details."""
    events = []
    for event in mail._load(mail._file(req)):
        snap = event.get("snapshot") or {}
        if (snap.get("kind") == "invoice" and snap.get("workspace", "pds") == "pds"
                and snap.get("number") == title["number"].upper()):
            events.append(event)
    # An outstanding revision, PO request or ambiguous repeat stays in the office queue.
    if len(events) != 1:
        return False
    event, = events
    snap = event["snapshot"]
    provider = event.get("provider_message_id")
    linked = (row.get("directory_links") or {}).get("customer_id")
    if (event.get("state") != "sent" or not provider or not snap.get("pdf_sha256")
            or sender not in reading.addresses(snap.get("to_recipients") or snap.get("to"))
            or (linked and linked != snap.get("document_customer_id"))
            or snap.get("email_purpose", "delivery") != "delivery"
            or title["issued"].casefold() != snap["subject"].casefold()):
        return False
    received = datetime.fromisoformat(row["received_at"])
    sent = datetime.fromisoformat(event["completed_at"])
    if not (sent.tzinfo and received.tzinfo and sent <= received):
        return False
    invalid = set()
    delivery = mail._delivery_events(req, {provider}, invalid_providers=invalid).get(provider, {})
    status = delivery.get("delivery_status") or event.get("delivery_status")
    return not invalid and status in {"accepted_by_provider", "sent_by_provider", "delivered_to_recipient_server"}


def file_if_safe(req, db, row):
    """Run inside the intake transaction, only for a new, untouched, direct invoice reply."""
    if (row.get("ack_authenticated") is not True or row.get("channel") != "Email"
            or row.get("state") != "Review" or row.get("lane") != "Invoices" or row.get("version") != 1
            or row.get("kind") not in {"Invoice correspondence", "Invoice receipt confirmation"}
            or any(row.get(key) for key in PROTECTED)):
        return False
    # Deliberately inspect the entire text. Trimming a signature at "Thanks" could hide a PO request.
    body = _text(row.get("body", ""))
    title = SUBJECT.fullmatch(row.get("subject", ""))
    if not title or not (RECEIPT.fullmatch(body) or
                         (title["prefix"].lower() == "re" and THANKS.fullmatch(body))):
        return False
    destinations = {routing.MOSES, *routing.OFFICE}
    destinations.update(os.getenv("PDS_INBOUND_" + name, "").strip().casefold()
                        for name in ("MOSES", "ACCOUNTING", "RECEPTION"))
    try:
        sender = reading.mailbox(row["sender"])[1].casefold()
        target = reading.addresses(row.get("mail_to"))
        if (len(target) != 1 or not target <= destinations or not sender or sender.endswith("@prioritydoors.com")
                or reading.addresses(row["sender"]) != {sender} or sender != row["contact"].casefold()
                or not _issued(req, row, title, sender)):
            return False
    except (HTTPException, OSError, TypeError, AttributeError, ValueError, KeyError, OverflowError):
        return False

    action = dict(at=datetime.now(timezone.utc).isoformat(), actor="Moses", action="Moved to Reviewed",
                  note="Simple acknowledgment from a verified invoice recipient. No payment recorded.")
    updated = dict(row, version=2, inbox_folder="Reviewed", history=[action])
    return db.execute("UPDATE cases SET data=? WHERE id=? AND data=?",
                      (json.dumps(updated), row["id"], json.dumps(row))).rowcount == 1
