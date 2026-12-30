"""Bind a proposed Moses reply to one document actually issued to its audience.

A number in an email can locate a candidate. It cannot establish authorization,
the customer's current balance, or permission to change or resend the document.
"""
from contextlib import closing
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sqlite3

from fastapi import HTTPException

from app.services import moses_pds_document_email as mail, pds_inquiry_reading as reading
from app.services import pds_mail_routing as routing, pds_mail_threads as threads
from app.services.pds_document_queue import job_index
from app.services import pds_desktop_numbers as desktop
from app.services.pds_roles import can_view_prices

_LOCAL = re.compile(r"(?<![\w/-])(?:RE|JS)\d{5,}(?![\w/-])", re.I)
_NUMBERED = re.compile(
    r"\b(?:invoice|inv\.?|quickbooks)(?!\w)\s*(?:(?:no\.?|number|num)\s*)?[:# ]*"
    r"((?=[a-z0-9./_-]{0,40}\d)[a-z0-9](?:[a-z0-9./_-]{0,38}[a-z0-9])?)(?![\w/-])", re.I
)
_UNSAFE = {"Spam", "Trash", "Denied"}
_ERRORS = (ValueError, KeyError, TypeError, AttributeError, OSError, HTTPException, sqlite3.Error)


def _read_once(req, path, load):
    # Several drafts can appear on one screen. Keep only request-local snapshots
    # of the indexes, invalidated even between two steps in one request.
    if not path or not Path(path).is_file():
        return load()
    info = Path(path).stat()
    stamp = (info.st_ino, info.st_mtime_ns, info.st_size)
    if not hasattr(req.state, "reply_document_inputs"):
        req.state.reply_document_inputs = {}
    cache = req.state.reply_document_inputs
    if path not in cache or cache[path][0] != stamp:
        cache[path] = stamp, load()
    return cache[path][1]


def _stamp(raw):
    if not raw:
        return None
    t = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def _refs(text):
    return {value.upper() for value in _LOCAL.findall(text) + _NUMBERED.findall(text)}


def _thread_refs(req, row, sender):
    """Only inherit a number from a direct, same-author email reference.

    A subject, a mailbox, or a shared thread key alone is never sufficient.
    """
    ids = {ref for ref in row.get("mail_refs", []) if threads.MESSAGE_ID.fullmatch(ref)}
    thread = row.get("thread_key")
    if not thread or not ids:
        return set()
    path = Path(req.app.state.data_dir) / "moses_intake.sqlite3"
    if not path.is_file():
        return set()
    refs = set()
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True, timeout=1)) as db:
        for raw, in db.execute("SELECT data FROM cases WHERE json_extract(data,'$.thread_key')=?", (thread,)):
            peer = json.loads(raw)
            if (peer.get("mail_id") not in ids or peer.get("entered_by") or peer.get("forwarded_by")
                    or reading.addresses(peer.get("sender")) != {sender}):
                continue
            refs.update(_refs(peer["subject"] + "\n" + reading.reply_request(
                peer["subject"], peer.get("body", ""), peer["sender"])))
    return refs


def _incoming(row):
    if (row.get("channel", "Email") != "Email" or row.get("entered_by") or row.get("moses_cc")
            or row.get("reply_example") or any(row.get(k) in _UNSAFE for k in ("kind", "lane", "state", "inbox_folder"))):
        return
    subject, body, sender = row.get("subject", ""), row.get("body", ""), row["sender"]
    text = reading.reply_request(subject, body, sender)
    source, original, _ = reading.forward(subject, body, sender)
    if source:
        if row.get("mail_trust") != "office":
            return
        sender = source.get("original_sender", "")
        for line in original.lstrip().splitlines()[:12]:
            header = re.match(r"^(?:sent|date|to|cc|bcc|subject|reply-to|message-id):", line.lstrip("> "), re.I)
            if not header:
                break
            if header[0].casefold() == "subject:":
                subject += "\n" + line.partition(":")[2][:500]
                break
    who = reading.mailbox(sender)[1].casefold()
    if not who or who.endswith("@prioritydoors.com") or reading.addresses(sender) != {who}:
        return
    if str(row.get("contact") or who).strip().casefold() != who:
        return
    return who, subject + "\n" + text


def _audience(snap):
    result = set()
    for name in ("to", "cc"):
        raw = snap.get(name+"_recipients") or snap.get(name) or []
        result.update(a.casefold() for a in mail._mailboxes(raw, field=name, maximum=20))
    return result


def _active(record):
    return (record and (record.get("platform") or record.get("workspace") or "pds") == "pds"
            and not any(record.get(k) for k in ("deleted", "deleted_at", "archived", "archived_at",
                                               "_read_only_pdf_fallback", "void", "voided"))
            and str(record.get("status") or "").casefold() not in
            {"inactive", "deleted", "void", "voided", "canceled", "cancelled", "archived"})


def _identity(req, row, doc, snap, context):
    name = " ".join(doc.get("customer", "").casefold().split())
    if not name or name != " ".join(snap.get("customer", "").casefold().split()):
        return False
    job_id = snap.get("job_id") or ""
    job_no = snap.get("job_number") or ""
    if (any(v and v != job_id for v in (doc.get("job_id"), row.get("job_id"), row.get("reply_job_id")))
            or any(v and v != job_no for v in (doc.get("job_number"), row.get("job_number")))
            or set(reading.JOB.findall(context)) - {job_no}):
        return False
    job = {}
    if job_id:
        path = getattr(req.app.state.calendar_store, "path", None)
        job = _read_once(req, path, lambda: job_index(req, [snap])).get(job_id)
        if (not _active(job) or (job_no and job_no != job.get("job_number"))
                or name != " ".join((job.get("customer") or job.get("customer_name") or "").casefold().split())):
            return False
        if not doc.get("job_id") and not doc.get("job_number"):
            return False
    elif job_no or doc.get("job_number"):
        return False
    cid = doc.get("customer_id") or job.get("customer_id")
    linked = (row.get("directory_links") or {}).get("customer_id")
    return all(not v or v == cid for v in (job.get("customer_id"), snap.get("document_customer_id"), linked))


def _document(req, row, event, context, alias):
    store = req.app.state.documents_store
    snap = event["snapshot"]
    number = snap["number"]
    kind = snap["kind"]
    filename = number + ".pdf"
    if not _LOCAL.fullmatch(number) or snap.get("filename") != filename:
        return
    # Use only the saved index, never recovered PDFs or other workspaces.
    if hasattr(store, "list_indexed_documents"):
        index = _read_once(req, getattr(store, "index_path", None), store.list_indexed_documents)
        docs = [d for d in index if d.get("filename") == filename or d.get("number") == number]
    else:
        docs = [store.get_document(filename)]
    if len(docs) != 1:
        return
    doc = docs[0]
    if (not _active(doc) or doc.get("filename") != filename or doc.get("number") != number
            or doc.get("type") != kind or (kind == "invoice") != number.startswith("JS")
            or not _identity(req, row, doc, snap, context)):
        return
    original = (store.dir / filename).resolve()
    if (original.parent != store.dir.resolve() or not original.is_file()
            or original.stat().st_size > 10*1024*1024):
        return
    raw = original.read_bytes()
    if not raw.startswith(b"%PDF") or desktop.digest(raw) != (snap.get("source_pdf_sha256") or snap.get("pdf_sha256")):
        return
    if snap.get("accounting_source_hash") and snap["accounting_source_hash"] != desktop.source_hash(kind, doc):
        return
    result = deepcopy(doc)
    if snap.get("quickbooks_number") or alias:
        # A JS invoice can be issued before its Desktop number is confirmed.
        # Recheck the active company's numbered copy and source before using
        # either that number or a reminder that references both numbers.
        issued, qb_number = desktop.invoice_attachment(req, filename)
        if not qb_number or (alias and alias != qb_number):
            return
        if snap.get("quickbooks_number") and (qb_number != snap["quickbooks_number"]
                or desktop.digest(issued.read_bytes()) != snap.get("pdf_sha256")):
            return
        result["issued_number"] = qb_number
    if snap.get("due_date"):
        result["issued_due_date"] = snap["due_date"]
    if event.get("completed_at"):
        result["issued_at"] = event["completed_at"]
    # A reminder can reference a Desktop number assigned after the original
    # send. Never treat that newer, unsent copy as the attachment they received.
    same_number = (snap.get("quickbooks_number") or "") == result.get("issued_number", "")
    result["_issued_pdf_sha256"] = snap["pdf_sha256"] if same_number else ""
    return result


def _resolve(req, row, recipients=None):
    if (not can_view_prices(req) or not getattr(req.state, "auth_user", None)
            or req.session.get("active_platform") != "pds"):
        return
    incoming = _incoming(row)
    if not incoming:
        return
    sender, context = incoming
    refs = _refs(context) or _thread_refs(req, row, sender)
    if not refs:
        return
    actor = routing.staff_email(req)
    defaults = threads.reply_defaults(row, actor)
    addresses = [defaults.get("to") or sender, *defaults["cc"]]
    if recipients is not None:
        current = mail._mailboxes(recipients, field="Reply", maximum=30)
        if sender not in {a.casefold() for a in current}:
            return
        addresses.extend(current)
    targets = {v.casefold() for v in addresses} - {routing.MOSES, *routing.OFFICE, *routing.REMINDER_COPIES, actor.casefold()}
    received = _stamp(row.get("received_at") or row.get("created"))
    # Unlike the immutable sent subject, later reminders may also carry a
    # QuickBooks reference verified after the original PDS email.
    external = {ref for ref in refs if not _LOCAL.fullmatch(ref)}
    if len(external) > 1:
        return
    aliases = {}
    if external:
        for key, link in desktop.scoped_refs(req).items():
            reference = link.get("quickbooks_number") or ""
            if key.startswith("invoice:") and reference.upper() in external:
                aliases[key.partition(":")[2]] = reference
        if len(aliases) > 1:
            return
    matches = []
    path = mail._file(req)
    for event in _read_once(req, path, lambda: mail._load(path)):
        snap = event.get("snapshot") or {}
        if (event.get("state") != "sent" or not event.get("provider_message_id")
                or snap.get("workspace", "pds") != "pds" or snap.get("kind") not in ("invoice", "estimate")):
            continue
        number = snap.get("number")
        candidates = {number, str(snap.get("quickbooks_number") or "").upper(), aliases.get(number, "").upper()}
        if not refs.intersection(candidates):
            continue
        if not refs.issubset(candidates) or (aliases and number not in aliases):
            return
        sent = _stamp(event.get("completed_at"))
        if received and sent and sent > received:
            continue
        audience = _audience(snap)
        if sender in audience:
            matches.append(event)
    if not matches:
        return
    numbers = {m["snapshot"]["number"] for m in matches}
    if len(numbers) != 1:
        return
    # Never use a revision issued after the customer wrote. When several
    # versions were sent to this customer, only a uniquely latest version can
    # qualify. Missing timestamps or a tie keep the question in office review.
    if len({m["snapshot"]["pdf_sha256"] for m in matches}) > 1:
        if not received or any(not m.get("completed_at") for m in matches):
            return
        last = max(_stamp(m["completed_at"]) for m in matches)
        matches = [m for m in matches if _stamp(m["completed_at"]) == last]
        if len({m["snapshot"]["pdf_sha256"] for m in matches}) > 1:
            return
    invalid = set()
    statuses = mail._delivery_events(req, {e["provider_message_id"] for e in matches}, invalid_providers=invalid)
    for event in reversed(matches):
        provider = event["provider_message_id"]
        status = statuses.get(provider, {}).get("delivery_status") or event.get("delivery_status")
        if (provider not in invalid and targets <= _audience(event["snapshot"]) and
                status in (None, "", "accepted_by_provider", "sent_by_provider", "delivered_to_recipient_server")):
            return _document(req, row, event, context, aliases.get(event["snapshot"]["number"]))


def resolve(req, row):
    """Return a verified saved document for an office draft or no details."""
    try:
        return _resolve(req, row)
    except _ERRORS:
        return None


def reply_recipients_ok(req, row, doc, recipients):
    """Recheck the current issued revision and reviewed audience before sending."""
    try:
        return bool(doc and recipients and _resolve(req, row, recipients) == doc)
    except _ERRORS:
        return False


def copy_pdf(req, doc):
    """Read the exact previously mailed attachment for a freshly resolved document."""
    try:
        if (not can_view_prices(req) or not getattr(req.state, "auth_user", None)
                or req.session.get("active_platform") != "pds" or not _active(doc)):
            return
        filename = doc["filename"]
        sha = doc["_issued_pdf_sha256"]
        if (not _LOCAL.fullmatch(doc["number"]) or filename != doc["number"] + ".pdf"
                or not re.fullmatch(r"[a-f0-9]{64}", sha)):
            return
        store = req.app.state.documents_store
        original = store.dir / filename
        qb = doc.get("issued_number", "")
        path = Path(req.app.state.data_dir) / "pds_desktop_pdfs" / (sha + ".pdf") if qb else original
        limit = 4 * 1024 * 1024
        if ((qb and path.parent.is_symlink()) or original.is_symlink()
                or not original.is_file() or original.stat().st_size > 10*1024*1024
                or path.is_symlink() or not path.is_file() or path.stat().st_size > limit):
            return
        # This also verifies the current Desktop company, number and source.
        selected, current = desktop.invoice_attachment(req, filename)
        if current != qb or selected != path:
            return
        with path.open("rb") as pdf:
            raw = pdf.read(limit + 1)
        if len(raw) <= limit and raw.startswith(b"%PDF") and desktop.digest(raw) == sha:
            return filename, raw
    except _ERRORS:
        return None
