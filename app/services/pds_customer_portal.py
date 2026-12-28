"""Mailbox-verified access to PDS customer records, separate from employee sessions."""

import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path
from uuid import uuid4

from fastapi import HTTPException
from app.services.pds_invoice_purpose import is_invoice_copy
from app.services import pds_mail_routing as routing
from app.services import moses_email_transport as transport, moses_pds_document_email as delivery
from app.services import pds_desktop_directory as directory, pds_desktop_masters as masters
from app.services import pds_desktop_numbers as numbers, pds_qbwc as desktop
from app.services import pds_portal_context as dialogue
from app.services.pds_conversation_tasks import office_today, language_fields
from app.services.pds_visit_slot import awaits_crew, scheduled_visits, visit_slot

COOKIE = "__Secure-pds-portal"
EMAIL = re.compile(r"[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+")
SCHEMA = """
CREATE TABLE IF NOT EXISTS challenges(token TEXT PRIMARY KEY, email TEXT NOT NULL, customer TEXT NOT NULL, expires INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY, email TEXT NOT NULL, customer TEXT NOT NULL, csrf TEXT NOT NULL, expires INTEGER NOT NULL, primary_access INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS verified_mailboxes(customer TEXT NOT NULL,email TEXT NOT NULL,
 first_verified INTEGER NOT NULL,last_verified INTEGER NOT NULL,sign_ins INTEGER NOT NULL,PRIMARY KEY(customer,email));
CREATE INDEX IF NOT EXISTS verified_by_last ON verified_mailboxes(last_verified);
CREATE TABLE IF NOT EXISTS paused_access(customer TEXT NOT NULL,email TEXT NOT NULL,PRIMARY KEY(customer,email));
CREATE TABLE IF NOT EXISTS office_history(id INTEGER PRIMARY KEY,created INTEGER NOT NULL,actor TEXT NOT NULL,
 action TEXT NOT NULL,customer TEXT NOT NULL,email TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS limits(bucket TEXT PRIMARY KEY,window INTEGER NOT NULL,count INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS requests(id TEXT PRIMARY KEY,email TEXT NOT NULL, customer TEXT NOT NULL, retry TEXT NOT NULL,
 kind TEXT NOT NULL,job_id TEXT NOT NULL,address TEXT NOT NULL,details TEXT NOT NULL,status TEXT NOT NULL,
 created TEXT NOT NULL, UNIQUE(email,customer,retry));
"""


def origin():
    from urllib.parse import urlsplit

    raw = os.getenv("PDS_CUSTOMER_PORTAL_ORIGIN", "").strip()
    if not raw:
        return ""  # Explicit office enablement, independent of the QB connector and existing email drafts.
    try:
        parts = urlsplit(raw)
        if (
            parts.hostname in ("localhost", "127.0.0.1")
            and parts.port
            and parts.netloc == f"{parts.hostname}:{parts.port}"
            and parts.scheme == "https"
            and parts.path in ("", "/")
            and not parts.query
            and not parts.fragment
        ):
            return "https://" + parts.netloc
    except ValueError:
        return ""
    if (
        parts.scheme == "https"
        and parts.hostname
        and parts.netloc == parts.hostname
        and parts.path in ("", "/")
        and not parts.query
        and not parts.fragment
        and re.fullmatch(r"[a-z0-9.-]+", parts.hostname)
    ):
        return "https://" + parts.hostname
    return ""


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


@contextmanager
def db(request):
    with closing(
        sqlite3.connect(Path(request.app.state.data_dir) / "pds_customer_portal.sqlite3", timeout=12)
    ) as conn, conn:
        conn.row_factory = sqlite3.Row
        conn.executescript(SCHEMA)
        yield conn


def limit(request, key, maximum, seconds=900):
    now = int(time.time())
    window = now // seconds
    with db(request) as conn:
        conn.execute(
            "DELETE FROM limits WHERE window < ? AND bucket LIKE ?", (window - 2, str(seconds) + ":%")
        )
        conn.execute("DELETE FROM challenges WHERE expires<=?", (now,))
        conn.execute("DELETE FROM sessions WHERE expires<=?", (now,))
        bucket = str(seconds) + ":" + digest(key)
        conn.execute(
            "INSERT INTO limits VALUES (?,?,1) ON CONFLICT(bucket) DO UPDATE SET count=CASE WHEN window=excluded.window THEN count+1 ELSE 1 END, window=excluded.window",
            (bucket, window),
        )
        count = conn.execute("SELECT count FROM limits WHERE bucket=?", (bucket,)).fetchone()[0]
    return count <= maximum


def sent(request):
    return [
        r["snapshot"]
        for r in delivery._load(delivery._file(request))
        if r.get("state") == "sent" and isinstance(r.get("snapshot"), dict)
        and not is_invoice_copy(r["snapshot"])
    ]


def verified_recipient(snap, email):
    return email in snap.get("portal_contacts", []) and email in [
        v.casefold() for v in snap.get("to_recipients", []) if isinstance(v, str)
    ]


def mailboxes(value):
    return {
        email.strip().casefold()
        for email in re.split(r"[,;]", str(value or ""))
        if EMAIL.fullmatch(email.strip())
    }


def eligible_accounts(request, email):
    """Each verified mailbox signs into one company at a time. Membership grants no record access."""
    crm = request.app.state.crm_store
    customers = {r["id"]: r for r in crm.list_customers() if r.get("id")}
    allowed = {
        cid
        for cid, row in customers.items()
        if email in mailboxes(row.get("email")) | mailboxes(row.get("invoice_email"))
    }
    contacts = {c.get("customer_id") for c in crm.list_contacts() if email in mailboxes(c.get("email"))}
    jobs = {j["id"]: j for j in request.app.state.calendar_store.list_jobs() if j.get("id")}
    allowed.update(
        j.get("customer_id")
        for j in jobs.values()
        if j.get("customer_id") in contacts and email in mailboxes(j.get("contact_email") or j.get("email"))
    )
    for snap in sent(request):
        cid = snap.get("portal_customer_id")
        job = jobs.get(snap.get("job_id"), {})
        if (
            cid
            and job.get("customer_id") == cid
            and verified_recipient(snap, email)
            and (
                cid in contacts
                or email
                in (
                    mailboxes(job.get("contact_email") or job.get("email"))
                    | mailboxes(job.get("invoice_email"))
                )
            )
        ):
            allowed.add(cid)
    return {cid: customers[cid] for cid in allowed if cid in customers}


def memberships(request, email, connection=None):
    accounts = eligible_accounts(request, email)
    if not accounts:
        return {}

    def active(conn):
        paused = {
            row[0] for row in conn.execute("SELECT customer FROM paused_access WHERE email=?", (email,))
        }
        return {cid: customer for cid, customer in accounts.items() if cid not in paused}

    if connection is not None:
        return active(connection)
    with db(request) as conn:
        return active(conn)


def email_fields(request, doc, job, recipients):
    base = origin()
    cid = doc.get("customer_id")
    if not base or not cid or job.get("customer_id") != cid:
        return {}
    rows = [r for r in request.app.state.crm_store.list_customers() if r.get("id") == cid]
    if len(rows) != 1:
        return {}
    choices = mailboxes(rows[0].get("email")) | mailboxes(rows[0].get("invoice_email"))
    for contact in request.app.state.crm_store.list_contacts(customer_id=cid):
        if contact.get("customer_id") == cid:
            choices.update(mailboxes(contact.get("email")))
    choices.update(mailboxes(job.get("contact_email") or job.get("email")))
    choices.update(mailboxes(job.get("invoice_email")))
    allowed = sorted({x.casefold() for x in recipients} & choices)
    return dict(portal_customer_id=cid, portal_contacts=allowed)


def mail_login(request, email, accounts):
    links = []
    keys = []
    with db(request) as conn:
        conn.execute("BEGIN IMMEDIATE")
        for cid, customer in sorted(accounts.items(), key=lambda pair: pair[1]["company_name"].casefold()):
            if conn.execute(
                "SELECT 1 FROM paused_access WHERE email=? AND customer=?", (email, cid)
            ).fetchone():
                continue
            token = secrets.token_urlsafe(32)
            keys.append(digest(token))
            conn.execute(
                "INSERT INTO challenges VALUES(?,?,?,?)", (keys[-1], email, cid, int(time.time()) + 900)
            )
            links.append(customer["company_name"] + "\n" + origin() + "/pds-portal#token=" + token)
    if not keys:
        return
    message = dict(
        to=email,
        subject="Sign in to your Priority Door Systems portal",
        text="Choose the company you want to open. These private links expire in 15 minutes.\n\n"
        + "\n\n".join(links)
        + "\n\nIf you did not request this email, you can ignore it.",
        reply_to=routing.MOSES,
    )
    message["from"] = routing.MOSES
    try:
        transport.send_resend(message, idempotency_key="portal-" + keys[0])
    except Exception:
        with db(request) as conn:
            conn.executemany("DELETE FROM challenges WHERE token=?", [(k,) for k in keys])
        import logging

        logging.getLogger(__name__).warning(
            "PDS portal sign-in email unavailable. Check the configured sending identity."
        )


def verify(request, token):
    session = secrets.token_urlsafe(32)
    now = int(time.time())
    with db(request) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT * FROM challenges WHERE token=? AND expires>?", (digest(token), now)
        ).fetchone()
        if not row:
            raise HTTPException(401, "This sign-in link expired or was already used.")
        customer = memberships(request, row["email"], conn).get(row["customer"])
        primary = bool(customer and row["email"] in mailboxes(customer.get("email")))
        if not customer or customer["id"] != row["customer"]:
            raise HTTPException(401, "Request a new sign-in link.")
        conn.execute("DELETE FROM challenges WHERE email=? AND customer=?", (row["email"], row["customer"]))
        conn.execute(
            "INSERT INTO verified_mailboxes VALUES(?,?,?,?,1) ON CONFLICT(customer,email) DO UPDATE "
            "SET last_verified=excluded.last_verified, sign_ins=sign_ins+1",
            (row["customer"], row["email"], now, now),
        )
        conn.execute(
            "INSERT INTO sessions VALUES(?,?,?,?,?,?)",
            (
                digest(session),
                row["email"],
                row["customer"],
                secrets.token_urlsafe(24),
                now + 8 * 3600,
                int(primary),
            ),
        )
    return session


def principal(request, write=False):
    if not origin():
        raise HTTPException(404, "Customer portal unavailable.")
    token = digest(request.cookies.get(COOKIE, ""))
    with db(request) as conn:
        row = conn.execute(
            "SELECT * FROM sessions WHERE token=? AND expires>?", (token, int(time.time()))
        ).fetchone()
    if not row:
        raise HTTPException(401, "Sign in to your customer account.")
    customer = memberships(request, row["email"]).get(row["customer"])
    primary = bool(customer and row["email"] in mailboxes(customer.get("email")))
    if not customer or customer["id"] != row["customer"] or int(primary) != row["primary_access"]:
        raise HTTPException(403, "Contact PDS about your account access.")
    if write and not hmac.compare_digest(
        row["csrf"].encode(), request.headers.get("X-Portal-CSRF", "").encode()
    ):
        raise HTTPException(403, "Refresh your portal before continuing.")
    return dict(
        email=row["email"], cid=row["customer"], customer=customer, primary=primary, csrf=row["csrf"]
    )


def invoice_data(request, doc, cid):
    ref = numbers.scoped_refs(request).get("invoice:" + doc["number"])
    if not ref or numbers.source_hash("invoice", doc) != ref.get("source_hash"):
        return {}
    rec = desktop.qb._load(desktop._path(request))["items"]
    row = rec.get("portal_invoices", {}).get(
        masters.queue_key(ref["quickbooks_company_id"], "invoice", doc["number"]), {}
    )
    if (
        not row
        or row.get("error")
        or row["customer"] != cid
        or row["txn"] != ref["quickbooks_record_id"]
        or row.get("balance") is None
    ):
        return {}
    # Check that the account link and authorization still match the same transaction.
    current = directory.reference_for(request, rec, "customers", cid, "")
    if not current or current["list_id"] != row["party"]:
        return {}
    return dict(
        balance=row["balance"],
        as_of=row.get("as_of"),
        payments=row.get("payments", []),
        pay_url=row["pay_url"] if float(row["balance"]) > 0 else "",
    )


def records(request, p):
    from urllib.parse import quote

    cid = p["cid"]
    with db(request) as conn:
        requests = [
            dict(r)
            for r in conn.execute(
                "SELECT id,kind,job_id,address,details,status,email FROM requests WHERE customer=? AND email=? ORDER BY created DESC",
                (cid, p["email"]),
            )
        ]
    owner_jobs = {r["job_id"] for r in requests if r["kind"] == "dispatch"}
    for r in requests:
        r.pop("email")
    jobs = {
        r["id"]: r
        for r in request.app.state.calendar_store.list_jobs()
        if r.get("id") and r.get("customer_id") == cid
    }
    owner_jobs.update(
        j["id"] for j in jobs.values() if p["email"] in mailboxes(j.get("contact_email") or j.get("email"))
    )
    docs = {
        r.get("filename"): r
        for r in request.app.state.documents_store.list_documents()
        if r.get("customer_id") == cid
    }
    visible = {}
    for snap in sent(request):
        job = jobs.get(snap.get("job_id"))
        name = snap.get("filename")
        doc = docs.get(name)
        if (
            not doc
            or not job
            or doc.get("job_id") != job["id"]
            or snap.get("kind") not in ("invoice", "estimate")
            or doc.get("type") != snap["kind"]
            or doc.get("number") != snap.get("number")
            or not name
            or Path(name).name != name
            or name != str(doc["number"]) + ".pdf"
            or (snap.get("portal_customer_id") and snap["portal_customer_id"] != cid)
        ):
            continue
        recipients = {str(v).strip().casefold() for v in snap.get("to_recipients") or [snap.get("to")]}
        if p["email"] not in recipients:
            continue
        if snap.get("portal_customer_id"):
            if not verified_recipient(snap, p["email"]):
                continue
        elif (
            str(snap.get("customer") or "").strip().casefold()
            != p["customer"]["company_name"].strip().casefold()
        ):
            continue
        owner_jobs.add(job["id"])
        visible[name] = (
            dict(
                kind=snap["kind"],
                number=snap.get("quickbooks_number") or doc["number"],
                filename=name,
                address=job.get("address", ""),
                job_number=job.get("job_number", ""),
                download="/pds-portal/documents/" + quote(name, safe=""),
                **(invoice_data(request, doc, cid) if snap["kind"] == "invoice" else {}),
            ),
            snap,
        )
    public_jobs = []
    for job in jobs.values():
        if job["id"] not in owner_jobs:
            continue
        visits = []
        for visit in scheduled_visits([job]):
            if visit.get("assignment_tentative") or awaits_crew(visit):
                continue
            slot = visit_slot(visit)
            day = visit.get("date", "")
            if day and (
                visit.get("assigned_employee_ids")
                or visit.get("assigned_lead_id")
                or visit.get("assigned_technician_ids")
                or slot["visit_order"]
                or slot["visit_time"]
                or str(visit.get("status", "")).casefold() == "scheduled"
            ):
                visits.append(dict(date=day, time=slot["visit_time"]))
        visits.sort(key=lambda v: (v["date"], v["time"]))
        public_jobs.append(
            dict(
                id=job["id"],
                number=job.get("job_number", ""),
                address=job.get("address", ""),
                status=job.get("status", ""),
                visits=visits,
                date=visits[0]["date"] if visits else "",
            )
        )
    current = {j["id"]: j for j in public_jobs}
    for row in requests:
        if row["kind"] == "dispatch" and row["job_id"] in current:
            job = current[row["job_id"]]
            if job["date"] or str(job["status"]).casefold() not in ("dispatch", "new"):
                row["status"] = job["status"]
    return public_jobs, visible, requests


def dashboard(request, p):
    jobs, docs, requests = records(request, p)
    return dict(
        email=p["email"],
        company=p["customer"]["company_name"],
        csrf=p["csrf"],
        jobs=jobs,
        documents=[v[0] for v in docs.values()],
        requests=requests,
    )


def submit(request, p, data):
    jobs, _, _ = records(request, p)
    job_id = data.job_id
    address = data.address.strip()
    details = data.details.strip()
    if not details or (data.kind == "dispatch" and not address):
        raise HTTPException(422, "Enter the site address and request details.")
    if data.kind == "reschedule":
        job = next((j for j in jobs if j["id"] == job_id), None)
        if not job:
            raise HTTPException(404, "Work order unavailable.")
        address = job["address"]
    elif job_id:
        raise HTTPException(422, "Select New work order or a scheduled work order.")
    cid, email = p["cid"], p["email"]
    with db(request) as conn:
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute(
            "SELECT 1 FROM paused_access WHERE customer=? AND email=?", (cid, email)
        ).fetchone():
            raise HTTPException(403, "Contact PDS about your account access.")
        row = conn.execute(
            "SELECT * FROM requests WHERE customer=? AND email=? AND retry=?",
            (cid, email, data.request_key),
        ).fetchone()
        if row:
            if (row["kind"], row["address"], row["details"]) != (data.kind, address, details) or (
                data.kind == "reschedule" and job_id != row["job_id"]
            ):
                raise HTTPException(409, "This request was already submitted with different details.")
            return dict(id=row["id"], job_id=row["job_id"], status=row["status"])
        key = digest(json.dumps([cid, email, data.request_key]))
        if data.kind == "dispatch":
            new = request.app.state.calendar_store.create_job(
                dict(
                    date=office_today().isoformat(),
                    kind="dispatch",
                    status="Dispatch",
                    customer_id=cid,
                    customer=p["customer"]["company_name"],
                    email=email,
                    address=address,
                    job_notes=details,
                    pds_register=True,
                    caller_name=email,
                    created_by="customer-portal",
                    created_by_name="Customer portal",
                ),
                intake_id="portal-" + key,
            )
            job_id = new["id"]
        ident = uuid4().hex
        status = "Ready to schedule" if data.kind == "dispatch" else "Awaiting office review"
        conn.execute(
            "INSERT INTO requests VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                ident,
                email,
                cid,
                data.request_key,
                data.kind,
                job_id,
                address,
                details,
                status,
                directory.now(),
            ),
        )
        return dict(id=ident, job_id=job_id, status=status)


def chat(request, p, text, context=""):
    jobs, docs, _ = records(request, p)
    words = text.casefold()
    if re.fullmatch(
        r"\s*(?:start over|reset(?: (?:our |the )?conversation)?|new conversation)[.!]?\s*", words
    ):
        return dict(
            reply="We can start fresh. Which work order, invoice or new service request would you like to work on?",
            context="",
        )
    prior, pending, original = dialogue.read(request, p, COOKIE, context, jobs) if context else ([], "", "")
    if context and not prior:
        return dict(
            reply="Your previous work order is no longer selected. Which work order number or address should I use?"
        )
    fields = language_fields(
        "Extract intent (dispatch, reschedule, schedule, invoice, estimate or other), address and details from the message. Return a JSON object. Only use literal user text for address and details.",
        text,
    )
    intent = fields.get("intent")
    suggested_move = (
        len(prior) == 1
        and bool(re.search(r"\b(?:how about|could (?:we|you) do|instead)\b", words))
        and bool(
            re.search(
                r"\b(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|tomorrow|next week)\b",
                words,
            )
        )
    )
    if re.search(
        r"\b(move|reschedule|push (?:it |that |the visit )?back|change (?:the |my |our )?(?:date|visit|appointment))\b",
        words,
    ):
        intent = "reschedule"
    elif suggested_move:
        intent = "reschedule"
    elif re.search(
        r"\b(new (?:work order|dispatch|job)|service call|needs? (?:service|repair)|broken|not (?:closing|working))\b",
        words,
    ):
        intent = "dispatch"
    elif re.search(r"\b(paid|pay|payments?|balance|owe|outstanding|bills?)\b", words):
        intent = "invoice"
    elif re.search(r"\b(proposals?|quotes?)\b", words):
        intent = "estimate"
    elif re.search(r"\b(when|appointment|visits?|scheduled)\b", words):
        intent = "schedule"
    elif not isinstance(intent, str) or intent not in (
        "dispatch",
        "schedule",
        "invoice",
        "estimate",
        "reschedule",
    ):
        intent = next(
            (k for k in ("invoice", "estimate", "schedule") if k in words),
            "schedule" if "work order" in words else "other",
        )
    selected, named = dialogue.referenced_jobs(text, jobs)
    position = dialogue.ordinal(text)
    if position is not None and prior:
        selected = prior[position : position + 1]
        named = True
    followup = suggested_move or bool(
        re.search(r"\b(?:it|that|this|there|those|them|its|same (?:one|site|job))\b", words)
    )
    if pending and prior and (position is not None or (named and intent in ("other", "schedule"))):
        intent = pending
        details = original + " · " + text if original else text
    else:
        details = text
    if named and not selected and intent != "dispatch":
        return dict(
            reply="I could not find that work order in your account. Enter its number or service address."
        )
    if named and selected and intent == "other":
        intent = "schedule"
    if not named and followup and len(prior) == 1 and intent != "dispatch":
        selected = prior

    def remember(rows, action="", first_message=""):
        return dialogue.token(request, p, COOKIE, rows, action, first_message)

    if intent == "dispatch":
        match = re.search(r"\bat\s+(.+?)(?:[,;]\s*(?:the |our |door|it )|[.;]|$)", text, re.I)
        address = fields.get("address")
        if not isinstance(address, str) or address not in text:
            address = match[1].strip() if match else ""
        return dict(
            reply="I started a work order draft. Check the site address and describe the issue, then submit it to dispatch.",
            draft=dict(kind="dispatch", job_id="", address=address[:350], details=text),
        )
    if intent == "reschedule":
        choices = selected or (prior if followup and prior else jobs)
        if not selected and followup and not prior and len(choices) == 1:
            return dict(
                reply=dialogue.clarifying(choices, "would you like to move"),
                context=remember(choices, "reschedule", text),
            )
        if len(choices) > 1:
            return dict(
                reply=dialogue.clarifying(choices, "would you like to move"),
                context=remember(choices, "reschedule", text),
            )
        if not choices:
            return dict(reply="There are no work orders available to reschedule in this account.")
        job = choices[0]
        return dict(
            reply="Review the requested change for "
            + job["number"]
            + " at "
            + job["address"]
            + ". Dispatch will confirm the change.",
            draft=dict(kind="reschedule", job_id=job["id"], address=job["address"], details=details[:3500]),
            context=remember([job]),
        )
    if intent in ("invoice", "estimate"):
        if followup and not named and len(prior) > 1:
            selected = prior
        if len(selected) > 1 and followup:
            return dict(
                reply=dialogue.clarifying(selected, "do you mean"), context=remember(selected, intent)
            )
        chosen_ids = {j["id"] for j in selected}
        entries = [
            (r, snap)
            for r, snap in docs.values()
            if r["kind"] == intent and (not chosen_ids or snap["job_id"] in chosen_ids)
        ]
        rows = [r for r, _ in entries]
        exact = [
            r
            for r in rows
            if str(r["number"]).casefold() in words or r["filename"].split(".")[0].casefold() in words
        ]
        if exact:
            rows = exact
        elif re.search(r"\b(?:JS|RE)\d{5,}\b", text, re.I):
            rows = []
        doc_jobs = {snap["job_id"] for r, snap in entries if r in rows}
        focused = selected if len(selected) == 1 else [j for j in jobs if j["id"] in doc_jobs]
        return dict(
            context=remember(focused) if len(focused) == 1 else "",
            reply="\n".join(
                r["number"]
                + (
                    " · Balance $" + r["balance"] + " as of " + r["as_of"][:10]
                    if "balance" in r
                    else (" · Balance awaiting QuickBooks confirmation" if intent == "invoice" else "")
                )
                for r in rows[:20]
            )
            or "There are no issued " + intent + "s available to this account.",
        )
    if intent == "schedule":
        if not selected and re.search(r"\b\d{4}-\d+\b", text):
            return dict(reply="I could not find that work order in your account.")
        from app.services.moses_schedule_lookup import day_from

        day = day_from(text)
        matching = selected or jobs
        if day or "next visit" in words or "next appointment" in words:
            dates = sorted(
                (v["date"], v["time"], j["number"], j["address"], j["id"])
                for j in matching
                for v in j["visits"]
                if (v["date"] == day if day else v["date"] >= office_today().isoformat())
            )
            if not dates:
                return dict(
                    context=remember(matching) if len(matching) == 1 else "",
                    reply="There are no confirmed visits "
                    + ("on " + day if day else "coming up")
                    + " for these work orders.",
                )
            return dict(
                context=(
                    remember([j for j in matching if j["id"] == dates[0][4]])
                    if (not day or len({r[4] for r in dates}) == 1)
                    else ""
                ),
                reply="\n".join(" · ".join(filter(None, line[:4])) for line in dates[: 20 if day else 1]),
            )
        return dict(
            context=remember(matching) if len(matching) <= 8 else "",
            reply="\n".join(
                " · ".join(filter(None, [j["number"], j["address"], j["date"] or j["status"]]))
                for j in (selected or jobs)[:20]
            )
            or "There are no work orders available to this account.",
        )
    return dict(
        reply="I can look up your work orders, estimates or invoices, start a service call, or help request a different visit time."
    )
