"""One office-authorized estimating visit on a specific sent conversation.

Only the verified inbound handler can consume a watch. Keep bookings and delivery
receipts separate so an interrupted mail request can never trigger a second visit.
"""
from contextlib import ExitStack
from datetime import date, datetime, timedelta, timezone
from email.utils import getaddresses, parseaddr
from hashlib import sha256
import json
import logging
import os
import re
from zoneinfo import ZoneInfo

from fastapi import HTTPException
import requests

from app.services import (moses_email_transport as transport, pds_inquiry_reading as reading,
                          pds_mail_threads as threads, pds_ready_work as work)
from app.services.file_transaction import file_transaction
from app.services.pds_mail_routing import MOSES
from app.services.pds_mail_signature import signed_text

PACIFIC = ZoneInfo("America/Los_Angeles")
log = logging.getLogger(__name__)


def clock():
    return datetime.now(timezone.utc)


def digest(text):
    return sha256(text.encode()).hexdigest()


def sent_reference(sent):
    """Only accept the Message-ID of the actual sent provider receipt."""
    ident = sent["provider_id"]
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", ident):
        return ""
    try:
        result = requests.get("https://api.resend.com/emails/" + ident,
                              headers={"Authorization": "Bearer " + os.environ["RESEND_API_KEY"]},
                              timeout=6, allow_redirects=False)
        if result.status_code != 200:
            return ""
        obj = result.json()
        mid = str(obj.get("message_id") or "").strip()
        if not mid.startswith("<") and not mid.endswith(">"):
            mid = "<" + mid + ">"
        if (obj.get("id") == ident and threads.MESSAGE_ID.fullmatch(mid)
                and reading.addresses(obj.get("to")) == reading.addresses(sent["to"])
                and obj.get("subject") == sent["subject"]):
            return digest(mid)
    except (requests.RequestException, ValueError, TypeError, AttributeError, KeyError):
        pass
    return ""


def offer(row, sent, actor):
    if (row.get("channel") != "Email" or row.get("kind") != "Estimate request"
            or row.get("state") != "Review" or row.get("inbox_folder") in ("Trash", "Reviewed")
            or row.get("job_id") or row.get("acceptance") or row.get("po_number")
            or not row.get("scope") or not row.get("customer") or row.get("moses_cc")
            or not sent or str(row.get("reply_owner")) != str(actor)
            or sent.get("case_id") != row["id"] or sent.get("id") != row.get("reply_id")
            or sent.get("status") != "submitted" or not sent.get("provider_id")
            or sent.get("estimate_file") or sent.get("attachments")
            or sent.get("from") != MOSES or sent.get("reply_to") != MOSES
            or not re.search(r"\b(?:visit|assessment|walk.?through|site inspection)\b", sent.get("sent_text", ""), re.I)
            or threads.topic(row["subject"]) != threads.topic(sent["subject"])):
        return
    address = parseaddr(reading.case_view(row).get("original_sender") or row["sender"])[1].lower()
    if (not address or address.endswith("@prioritydoors.com") or len(sent["to"]) != 1
            or sent["to"][0].lower() != address or address != row["contact"].lower()
            or any(not re.fullmatch(r"[\w.+-]+@prioritydoors\.com", a, re.I) for a in sent["cc"])):
        return
    return address


def save(db, row, action, who="Moses"):
    row["version"] += 1
    row["history"].append(dict(actor=who, at=clock().isoformat(), action=action))
    db.execute("UPDATE cases SET data=? WHERE id=?", (json.dumps(row), row["id"]))


def _read(db, ident):
    found = db.execute("SELECT data FROM cases WHERE id=?", (ident,)).fetchone()
    if not found:
        raise HTTPException(404, "Inquiry unavailable.")
    return json.loads(found[0])


def configure(req, ident, data):
    from app.routers import pds_moses_center as center
    actor = center.admin(req)
    with center.database(req) as db:
        row = _read(db, ident)
    who = actor.get("name") or str(actor["id"])
    if data.enable:
        sent = center._case_reply(req, row)
        target = offer(row, sent, actor["id"])
        if not target or row.get("visit_watch") or not data.confirm:
            raise HTTPException(409, "Review the sent assessment request and its customer first.")
        today = clock().astimezone(PACIFIC).date()
        if not (data.start and data.end and today <= data.start <= data.end <= today + timedelta(days=30)
                and (data.end - data.start).days < 7 and data.end.weekday() < 5
                and clock() - timedelta(days=14) <= datetime.fromisoformat(sent["updated_at"]) <= clock()):
            raise HTTPException(422, "Choose up to seven days within the next month for a recent inquiry.")
        transport.ready(MOSES)
        parent = sent_reference(sent)
        plan = dict(state="watching", target=target, cc=sent["cc"], actor=str(actor["id"]),
                    start=str(data.start), end=str(data.end), half_day=data.half_day,
                    sent=digest(sent["provider_id"]), parent=parent, since=clock().isoformat(),
                    version=data.version + 1)
        action = "Enabled one estimating visit with a confirmation reply"
    else:
        plan = row.get("visit_watch") or {}
        if plan.get("state") != "watching":
            raise HTTPException(409, "This inquiry is no longer waiting for approval.")
        plan.update(state="off")
        action = "Stopped automatic visit scheduling"
    with center.database(req) as db:
        db.execute("BEGIN IMMEDIATE")
        row = _read(db, ident)
        if row["version"] != data.version:
            raise HTTPException(409, "This request changed. Refresh the inbox.")
        if data.enable:
            for raw, in db.execute("SELECT data FROM cases WHERE id!=? AND json_extract(data,'$.channel')='Email'", (ident,)):
                other = json.loads(raw)
                if (other.get("visit_watch", {}).get("state") == "watching"
                        and other["visit_watch"]["end"] >= str(today)):
                    raise HTTPException(409, "A visit is already being watched. Only one pilot is allowed at a time.")
                if (threads.topic(other["subject"]) == threads.topic(row["subject"])
                        and target in reading.addresses(other.get("original_sender") or other["sender"])
                        and datetime.fromisoformat(other["created"]) > datetime.fromisoformat(sent["updated_at"])):
                    raise HTTPException(409, "A newer reply arrived. Review it before scheduling.")
        row["visit_watch"] = plan
        save(db, row, action, who)
    return {"state": plan["state"]}


def evidence(email, row, plan, sent):
    """Match a direct response to our original outbound message, never by subject alone."""
    target = plan["target"]
    headers = {k.lower(): v for k, v in (email.get("headers") or {}).items()}
    auth = email.get("authentication") or {}
    reply_to = email.get("reply_to") or headers.get("reply-to")
    expected = {MOSES, os.getenv("PDS_INBOUND_MOSES", "").lower()} - {""}
    if (not reading.addresses(email.get("to")).intersection(expected)
            or not re.match(r"^re\s*:", email.get("subject", ""), re.I)
            or len(getaddresses([email.get("from", "")])) != 1
            or (reply_to and reading.addresses(reply_to) != {target})
            or row.get("moses_cc") or row.get("forwarded_by") or row["sender"] != email["from"]
            or not row.get("mail_id") or not email.get("text") or row["body"] != email["text"]
            or any(k in headers for k in ("auto-submitted", "list-id", "resent-from", "x-autoreply", "x-autorespond"))
            or auth.get("dmarc") not in (None, "pass")):
        raise ValueError("Verify the direct customer reply before scheduling.")
    mid = headers.get("in-reply-to", "").strip()
    if plan["parent"] and digest(mid) != plan["parent"]:
        raise ValueError("The message does not directly reply to the selected email.")
    # A provider may omit the authentication summary or the send-time Message-ID.
    # If either is unavailable, require the entire quoted offer plus the other signal.
    if not plan["parent"] or auth.get("dmarc") != "pass":
        if (not (plan["parent"] or auth.get("dmarc") == "pass") or not threads.MESSAGE_ID.fullmatch(mid)
                or work.norm(sent["sent_text"]) not in work.norm(re.sub(r"(?m)^> ?", "", email["text"]))):
            raise ValueError("Moses could not verify the original sent message. Review the request.")
    received = datetime.fromisoformat(row["received_at"])
    if not datetime.fromisoformat(plan["since"]) <= received <= clock() + timedelta(minutes=5):
        raise ValueError("Review the timing of this reply.")
    view = reading.case_view(row)
    if (row.get("state") != "Review" or row["version"] != 1 or row.get("history")
            or row.get("job_id") or row.get("reply_id") or row.get("acceptance")
            or view.get("warnings") or any(not a.get("signature_image") for a in view.get("files", []))):
        raise ValueError("Check attachments and any other office actions before booking.")


def appointment(req, source, row, plan, email, html_text):
    from app.routers import pds_moses_center as center, pds_calendar_tasks as tasks
    from app.services import pds_visit_fit, pds_visit_reply
    sent = center._case_reply(req, source)
    actors = req.app.state.users_store.list_users()
    if (source["version"] != plan["version"] or not sent
            or not any(str(a["id"]) == plan["actor"] and a.get("active") and a.get("role") == "office_admin" for a in actors)
            or offer(source, sent, plan["actor"]) != plan["target"] or plan["cc"] != sent["cc"]
            or digest(sent["provider_id"]) != plan["sent"]):
        raise ValueError("The inquiry, staff access or sent message changed.")
    evidence(email, row, plan, sent)
    start, end = date.fromisoformat(plan["start"]), date.fromisoformat(plan["end"])
    details = pds_visit_reply.parse(email["text"], start, end)
    if html_text is not None and details != pds_visit_reply.parse(html_text, start, end):
        raise ValueError("The two email versions disagree about the visit.")
    day = date.fromisoformat(details["day"])
    slot = datetime.fromisoformat(details["day"] + "T" + details["time"]).replace(tzinfo=PACIFIC)
    close = "11:00" if day == end and plan["half_day"] else "15:00"
    if (day.weekday() >= 5 or not start <= day <= end or not "08:00" <= details["time"] <= close
            or slot < clock() + timedelta(hours=48)):
        raise ValueError("The requested time is outside the offer or less than 48 hours away.")
    if source.get("address") and work.norm(source["address"]) != work.norm(details["address"]):
        raise ValueError("Confirm the change of jobsite.")
    state = req.app.state
    transport.ready(MOSES)
    with ExitStack() as locks:
        for path in (state.calendar_store.path, tasks.path_for(req), state.timeoff_store.path,
                     state.timeoff_store.path.with_name("time_cards.json")):
            locks.enter_context(file_transaction(path))
        jobs = work.snapshot(req)
        if work.has_match({**source, "address": details["address"]}, jobs):
            raise ValueError("Check the existing work at this address first.")
        person = pds_visit_fit.fit(req, {**details, "scope": source["scope"]}, today=clock().astimezone(PACIFIC).date())
        description = "On-site assessment only. " + source["scope"]
        payload = dict(kind="sales_lead", status="Scheduled", date=str(day), pds_register=True,
                       customer=source["customer"], email=plan["target"], contact=details["contact"],
                       phone=details.get("phone") or "", address=details["address"], description=description,
                       job_notes=description, office_notes="Estimating visit only. No repairs or vendor terms authorized.",
                       quote_assigned_to=person["name"], created_by="moses", created_by_name="Moses",
                       initial_visit=dict(employee_ids=[person["id"]], time=details["time"], order=""))
        job = state.calendar_store.create_job(payload, intake_id="center-" + source["id"], intake_digest=source["id"])
    when = slot.strftime("%A, %B %-d at %-I:%M %p Pacific")
    body = signed_text(f"Hello,\n\nThanks for confirming. We’ve scheduled the on-site assessment for {when} at "
                       f"{details['address']}. We’ll check in with {details['contact']} when we arrive."
                       "\n\nIf anything changes, please reply here.\n\nMoses\nPriority Door Systems")
    outgoing = dict(to=[plan["target"]], cc=plan["cc"], subject=sent["subject"], text=body,
                    reply_to=MOSES, thread_headers=threads.reply_headers(row, [plan["target"]]),
                    **{"from": MOSES})
    return job, when, outgoing


def consume(req, source_id, email, html_text):
    """Reserve a single attempt before transport. Never run on page loads or backfill."""
    from app.routers import pds_moses_center as center
    sender = parseaddr(email.get("from", ""))[1].casefold()
    with center.database(req) as db:
        found = db.execute("""SELECT id FROM cases WHERE json_extract(data,'$.visit_watch.state')='watching'
                           AND json_extract(data,'$.visit_watch.target')=?""", (sender,)).fetchall()
        if not found:
            return
        db.execute("BEGIN IMMEDIATE")
        row = json.loads(db.execute("SELECT data FROM cases WHERE source=?", (source_id,)).fetchone()[0])
        matches = [r for ident, in found if (r := _read(db, ident)).get("visit_watch", {}).get("state") == "watching"
                   and threads.topic(r["subject"]) == threads.topic(row["subject"])]
        if len(matches) != 1:
            return
        original = matches[0]
        plan = original["visit_watch"]
        try:
            job, when, outgoing = appointment(req, original, row, plan, email, html_text)
        except Exception as exc:
            reason = str(exc) if type(exc) is ValueError else "Verify the reply, timing and staffing before booking."
            if type(exc) is not ValueError:
                log.warning("Visit sent to office review (%s)", type(exc).__name__)
            plan.update(state="review", note=reason)
            row["visit_note"] = reason
            for item in (row, original):
                save(db, item, "Visit needs review. " + reason)
            return
        plan.update(state="booked", note=when)
        row.update(thread_key=original.get("thread_key") or original["id"], state="Approved", routing_pending=False,
                   customer=job["customer"], address=job["address"], site_contact=job["contact"], scope=job["description"],
                   auto_visit=True, visit_note=when, confirmation="check")
        for item in (row, original):
            item.update(job_id=job["id"], job_number=job["job_number"])
            save(db, item, "Scheduled estimating visit " + job["job_number"] + " · " + when)
        # Keep the original vendor checklist in review. Never accept financial terms.
        delivery = dict(body=outgoing["text"], to=outgoing["to"], subject=outgoing["subject"],
                        cc=outgoing["cc"], date=clock().isoformat(), sender=MOSES)
    try:
        result = transport.send_resend(outgoing, idempotency_key="pds-visit-" + original["id"])
        delivery["receipt"] = transport.delivery_receipt(result)["provider_message_id"]
    except Exception:
        log.warning("Booked estimating visit needs delivery review")
    with center.database(req) as db:
        db.execute("BEGIN IMMEDIATE")
        row = _read(db, row["id"])
        original = _read(db, original["id"])
        ok = bool(delivery.get("receipt"))
        row.update(confirmation="accepted" if ok else "check", visit_delivery=delivery)
        if not ok:
            row.update(state="Review", inbox_folder="Inbox")
        original["visit_watch"]["state"] = "confirmed" if ok else "check"
        for item in (row, original):
            save(db, item, "Confirmation accepted by email provider" if ok else "Visit booked. Verify confirmation delivery.")
