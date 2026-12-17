"""Prepare office drafts and move narrowly verified estimate replies into Open Work."""
from datetime import datetime, timedelta, timezone
from email.utils import getaddresses
import json
import logging
import os
import re
from pathlib import Path

from fastapi import HTTPException

from app.services import pds_estimate_replies as replies, pds_inquiry_reading as reading
from app.services import moses_pds_document_email as delivery
from app.services.file_transaction import file_transaction
from app.services.moses_intake_directory import address_key
from app.services.pds_visit_slot import lacks_crew_and_slot, open_work_bucket, primary_on_calendar

MOSES = {"id": "moses", "name": "Moses"}
CLOSED = {"complete", "completed", "invoiced", "done", "cancelled", "canceled"}
KINDS = {"Service request": "dispatch", "Estimate request": "sales_lead", "Estimate approval": "approvals"}


def norm(value):
    return " ".join(str(value or "").lower().split())


def snapshot(req):
    # CalendarStore.list_jobs() can backfill approvals. A morning preview is read-only.
    path = getattr(getattr(req.app.state, "calendar_store", None), "path", None)
    if not path:
        return None
    jobs = json.loads(Path(path).read_text(encoding="utf-8"))["jobs"]
    return [job for job in jobs if isinstance(job, dict) and job.get("id") and (job.get("platform") or "pds") == "pds"]


def active_site(job, site):
    if norm(job.get("status")) in CLOSED:
        return False
    left, right = address_key(norm(job.get("address")).split(",")[0]), address_key(norm(site).split(",")[0])
    return bool(left and right and ((left + " ").startswith(right + " ") or (right + " ").startswith(left + " ")))


def has_match(row, jobs):
    ref = norm(row.get("work_order_reference"))
    for job in jobs:
        if ((row.get("po_number") and norm(row["po_number"]) == norm(job.get("po_number")))
                or job.get("reception_intake_id") == "center-" + row["id"]
                or active_site(job, row.get("address"))):
            return True
        if ref and (ref == norm(job.get("work_order_reference"))
                    or "customer work order " + ref in norm(job.get("office_notes"))):
            return True
    return False


def draft(row):
    """A ready draft still requires the office to approve the dispatch or lead."""
    if (row.get("kind") not in ("Service request", "Estimate request")
            or row.get("suggested_work") not in ("Dispatch", "Sales lead")
            or row.get("job_reference") or row.get("inbox_followup") or row.get("acceptance")
            or row.get("warnings") or row.get("vendor_onboarding") or row.get("signature_review")
            or (row.get("work_order_review") or {}).get("nte_conflict")):
        return ""
    if not all(norm(row.get(k)) for k in ("customer", "address", "contact", "scope")):
        return ""
    # Drop repeated metadata only if the exact value is already on the ticket.
    values = {norm(row.get(k)) for k in ("customer", "address", "phone", "contact", "site_contact", "po_number")}
    lines = []
    for line in row["scope"].splitlines():
        label, sep, value = line.partition(":")
        if (sep and norm(label) in ("customer", "company", "address", "service address", "site address",
                                   "site contact", "phone", "email", "po") and norm(value) in values):
            continue
        lines.append(line)
    scope = "\n".join(lines).strip()
    if not scope or re.search(r"\b(?:cancel(?:led)?|disregard|duplicate|hold off|do not (?:dispatch|send|schedule)|already scheduled)\b", scope, re.I):
        return ""
    return scope


def candidate(row):
    return (row.get("state") == "Review" and row.get("kind") in KINDS and row.get("channel") == "Email"
            and row.get("mail_to") and not row.get("moses_cc") and not row.get("job_id")
            and not row.get("reply_id") and row.get("inbox_folder") not in ("Reviewed", "Trash"))


def prepare(req, row):
    if not candidate(row) or not (scope := draft(row)):
        return
    try:
        jobs = snapshot(req)
        if jobs is not None and not has_match(row, jobs):
            row.update(scope=scope, routing_pending=False,
                       lane="Reception" if row["kind"] == "Service request" else "Estimates")
    except (ValueError, OSError, KeyError, TypeError):
        logging.getLogger(__name__).warning("Calendar unavailable. Keeping request for office review.")


def preview(req, db, rows=None):
    """Summarize ready cases without reserving numbers, moving messages or sending replies."""
    groups = {key: [] for key in KINDS.values()}
    if rows is None:
        rows = [json.loads(raw) for raw, in db.execute("SELECT data FROM cases ORDER BY rowid DESC")]
    if not any(candidate(row) for row in rows):
        return groups
    try:
        jobs = snapshot(req)
    except (ValueError, OSError, KeyError, TypeError):
        return groups
    if jobs is None:
        return groups
    threads, seen = set(), set()
    for row in rows:
        thread = row.get("thread_key") or row["id"]
        if thread in threads:
            continue
        threads.add(thread)
        if not candidate(row):
            continue
        bucket = KINDS[row["kind"]]
        if bucket == "approvals":
            # The office can inspect the exact issued scope even when sender authentication
            # is missing. The normal approval endpoint rechecks the file and its fingerprint.
            try:
                doc, _ = replies.match(req, row)
            except (AttributeError, ValueError, OSError, KeyError, TypeError, HTTPException):
                continue
            title, site = doc["customer"], doc.get("service_address") or doc.get("address")
            scope, key = replies.approved_scope(doc), ("estimate", doc["number"])
            if not site or not scope or any(job.get("approved") and
                    (doc.get("job_id") == job["id"] or doc["number"] in (
                        job.get("estimate_number"), job.get("sent_quote_number"))) for job in jobs):
                continue
        else:
            scope = draft(row)
            if not scope or has_match(row, jobs):
                continue
            title, site = row["customer"], row["address"]
            key = ("request", norm(title), norm(site), norm(scope))
        if key not in seen:
            seen.add(key)
            groups[bucket].append(dict(id=row["id"], kind=row["kind"], title=title, address=site,
                                       description=scope[:500], bucket=bucket))
    return groups


def direct_reply(email):
    """Only provider API evidence qualifies. Never infer authentication from mail headers."""
    auth = email.get("authentication")
    inbox = os.getenv("PDS_INBOUND_MOSES", "").strip().casefold()
    if (not isinstance(auth, dict) or auth.get("dmarc") != "pass"
            or not inbox or inbox not in reading.addresses(email.get("to"))
            or email.get("attachments") or not email.get("text")):
        return False
    headers = email.get("headers") or {}
    if not isinstance(headers, dict) or any(k.lower() in ("auto-submitted", "x-autoreply", "list-id", "resent-from")
                                            for k in headers):
        return False
    senders = getaddresses([email.get("from", "")])
    return (len(senders) == 1 and "@" in senders[0][1]
            and not senders[0][1].casefold().endswith("@prioritydoors.com"))


def answer(body, number):
    """A deliberately smaller grammar than the suggestion used for office review."""
    text = norm(replies.latest_response(body))
    return bool(re.fullmatch(
        r"approved(?:[ ,:-]+(?:estimate\s*#?\s*)?" + re.escape(number.lower()) + r")?[.!]*"
        r"(?:\s+" + replies.BILLING_PO.pattern + r"[.!]*)?"
        r"(?:\s+(?:thank you|thanks)[.!]*)?", text, re.I))


def safe_plan(req, row, html_text):
    doc, digest = replies.match(req, row)
    number = doc["number"]
    site = doc.get("service_address") or doc.get("address")
    if not (doc["customer"].strip() and norm(site) and replies.approved_scope(doc) and answer(row["body"], number)):
        return
    if html_text is not None and (not answer(html_text, number)
                      or norm(replies.latest_response(html_text)) != norm(replies.latest_response(row["body"]))):
        return
    sender = getaddresses([row["sender"]])[0][1].casefold()
    subject = re.sub(r"^re:\s*", "", row["subject"], flags=re.I)
    if subject == row["subject"]:
        return
    now = datetime.now(timezone.utc)
    accepted = []
    for record in delivery._load(delivery._file(req)):
        snap = record.get("snapshot", {})
        if snap.get("kind") != "estimate" or snap.get("number") != number:
            continue
        if record.get("state") not in ("sent", "denied", "not_sent", "expired"):
            return
        if record["state"] != "sent":
            continue
        if (snap.get("workspace") != "pds" or snap.get("pdf_sha256") != digest
                or not record.get("provider_message_id") or record.get("status_sync") == "needs_review"
                or snap.get("job_id", "") != doc.get("job_id", "")):
            return
        if (sender in {a.casefold() for a in snap.get("to_recipients") or [snap["to"]]}
                and norm(subject) == norm(snap["subject"])
                and norm(snap.get("site_address")) == norm(site)
                and norm(snap.get("customer")) == norm(doc["customer"])):
            accepted.append(datetime.fromisoformat(record["completed_at"]))
    if not accepted or not timedelta() <= now - min(accepted) <= timedelta(days=30):
        return
    if row.get("received_at"):
        received = datetime.fromisoformat(row["received_at"])
        if received < min(accepted) or received > now + timedelta(minutes=5):
            return
    approvals = req.app.state.document_approvals_store
    if "estimate:" + number in json.loads(approvals.path.read_text(encoding="utf-8"))["items"]:
        return
    jobs = snapshot(req)
    po = replies.requested_billing_po(row["body"])
    if any(job["id"] != doc.get("job_id") and (job.get("reception_intake_id") == "approved-estimate-" + number
            or ((po or doc.get("po_number")) and norm(job.get("po_number")) == norm(po or doc.get("po_number"))))
            for job in jobs):
        return
    matches = [job for job in jobs if job["id"] == doc.get("job_id")
               or number in (job.get("estimate_number"), job.get("sent_quote_number"), job.get("matched_estimate_number"))
               or (doc.get("job_number") and job.get("job_number") == doc["job_number"])]
    if doc.get("job_id"):
        if len(matches) != 1 or matches[0]["id"] != doc["job_id"]:
            return
        job = matches[0]
        if (job.get("approved") or job.get("status") != "Quote Sent" or job.get("sent_quote_number") != number
                or job.get("estimate_number") not in ("", None, number)
                or job.get("invoice_number") or job.get("completion_forms") or job.get("scheduled_date")
                or primary_on_calendar(job) or not lacks_crew_and_slot(job)
                or norm(job.get("address")) != norm(site)
                or (doc.get("customer_id") and job.get("customer_id") != doc["customer_id"])):
            return
        from app.services.pds_estimate_progress import progress
        if progress(req, job["id"])["tracked"]:
            return
    elif (matches or doc.get("job_number") or not doc.get("service_address")
          or any(active_site(job, site) for job in jobs)):
        return
    return doc, po, sender


def process(req, source, email, html_text):
    """Called only after a signed inbound event and provider fetch. No replay on inbox reads."""
    from app.routers import pds_moses_center as center
    if not direct_reply(email):
        return
    with center.database(req) as db:
        db.execute("BEGIN IMMEDIATE")
        stored = db.execute("SELECT data FROM cases WHERE source=?", (source,)).fetchone()
        if not stored:
            return
        row = json.loads(stored[0])
        if (not candidate(row) or row["kind"] != "Estimate approval" or row.get("version") != 1
                or row.get("history") or row.get("routing_pending") or row.get("files") or row.get("warnings")
                or row.get("forwarded_by") or row["sender"] != email["from"]
                or row["subject"] != email["subject"] or row["body"] != email["text"]):
            return
        try:
            state = req.app.state
            approvals = state.document_approvals_store
            with (file_transaction(state.documents_store.index_path),
                  file_transaction(state.calendar_store.path), approvals._lock):
                plan = safe_plan(req, row, html_text)
                if not plan:
                    return
                doc, po, sender = plan
                job = replies.work(req, doc, MOSES, apply=True, billing_po=po, new_job_email=sender)
                if open_work_bucket(job) != "dispatch":
                    raise ValueError("Job requires office review.")
                approvals.set_approval("estimate:" + doc["number"], dict(approved=True, approved_at=job["approved_at"],
                    estimate_number=doc["number"], filename=doc["filename"], customer=doc["customer"]))
            row.update(state="Approved", job_id=job["id"], job_number=job["job_number"], auto_open_work=True,
                       customer=doc["customer"], address=job["address"], scope=job["description"],
                       po_number=job.get("po_number") or "", version=row["version"] + 1)
            row["history"].append(dict(at=center.now(), actor="Moses",
                action="Prepared Open Work " + job["job_number"] + " from approved estimate " + doc["number"]))
        except (HTTPException, ValueError, AttributeError, KeyError, TypeError, OSError):
            row["auto_reason"] = "Review the sender, estimate version and job before recording this approval."
        db.execute("UPDATE cases SET data=? WHERE source=?", (json.dumps(row), source))
