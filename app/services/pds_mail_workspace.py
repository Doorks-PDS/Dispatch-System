"""Role-scoped sent correspondence and reviewed writing assistance in PDS."""

from datetime import date, datetime, timezone
import re
from hashlib import sha256
from pathlib import Path
import json
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from app.services import pds_business_mail as mail, moses_pds_document_email as delivery
from app.services import (
    moses_business_mail as writing,
    moses_dispatch_send as dispatch,
    moses_po_delivery as po,
)
from app.services import pds_roles, pds_schedule_notifications as visits
from app.services.pds_conversation_tasks import language_fields
from app.services.directory_history import visible_row


def customers(request):
    mail.guard(request)
    crm = request.app.state.crm_store
    by_id = {}
    # The compose picker shares the CRM field projection. Billing contacts
    # and addresses are office-only even when the customer ID is known.
    for customer in crm.list_customers():
        r = visible_row(request, customer)
        if r.get("id"):
            by_id[r["id"]] = dict(id=r["id"], name=r["company_name"], addresses=[], contacts=[])
            target = by_id[r["id"]]
            target["addresses"] = list(
                dict.fromkeys(x for x in (r.get("address"), r.get("billing_address")) if x)
            )
            for k, label in [("email", r["company_name"]), ("invoice_email", "Accounts payable")]:
                if r.get(k):
                    target["contacts"].append(dict(name=label, email=r[k]))
    for contact in crm.list_contacts():
        c = visible_row(request, contact)
        target = by_id.get(c.get("customer_id"))
        if target and c.get("email"):
            target["contacts"].append(dict(name=c.get("name") or c["email"], email=c["email"]))
    sites = getattr(request.app.state, "address_store", None)
    rows = sites.list(limit=10000, saved_only=True, include_legacy=False) if sites else []
    rows += request.app.state.calendar_store.list_jobs()
    for source in rows:
        row = visible_row(request, source)
        target = by_id.get(row.get("customer_id"))
        if target and row.get("address") and row["address"] not in target["addresses"]:
            target["addresses"].append(row["address"])
    return list(by_id.values())


def assist(request, instruction, customer_id):
    mail.guard(request)
    customer = ""
    if customer_id:
        customer = next(
            (
                c["company_name"]
                for c in request.app.state.crm_store.list_customers()
                if c["id"] == customer_id
            ),
            "",
        )
        if not customer:
            raise HTTPException(404, "Choose a current customer.")
    instruction = instruction.strip()
    if not instruction:
        raise HTTPException(422, "Describe the email to draft.")
    result = language_fields(
        "Draft a concise professional email from Priority Door Systems using only the details in the request. "
        "Do not promise a price, payment, visit or completed action unless stated. Return JSON with strings subject and body. "
        "You have no sending tools. The selected recipient company is " + json.dumps(customer),
        instruction,
    )
    if (
        not isinstance(result.get("subject"), str)
        or not isinstance(result.get("body"), str)
        or not result["body"].strip()
    ):
        parts = writing.parts(instruction)
        topic = parts.get("topic")
        body = parts.get("body") or (
            f"Hello,\n\nCould you provide pricing and availability for {topic}?\n\nThank you,\nPriority Door Systems"
            if topic and parts.get("rfq")
            else ""
        )
        narrative = re.search(
            r"\b(?:saying|letting them know|telling them|that says)\s+(.+)", instruction, re.I | re.S
        )
        if narrative or not body:
            spoken = (narrative[1] if narrative else instruction).strip().rstrip(".")
            body = "Hello,\n\n" + spoken[:1].upper() + spoken[1:] + ".\n\nThank you,\nPriority Door Systems"
        result = dict(
            subject=parts.get("subject")
            or ("Quote request" if parts.get("rfq") else "Service update")
            + (" · " + customer if customer else ""),
            body=body,
        )
    return dict(subject=" ".join(result["subject"].split())[:180], body=result["body"].strip()[:12000])


def addresses(value):
    return ", ".join(str(v) for v in value) if isinstance(value, list) else str(value or "")


def activity(request, start, end):
    actor = mail.guard(request)
    if end < start:
        raise HTTPException(422, "Choose an end date on or after the start date.")
    role = request.state.auth_role
    office = pds_roles.can_view_prices(request)
    rows = []

    users = getattr(request.app.state, "users_store", None)
    accounts = {str(user["id"]): user.get("name") or user.get("username") or ""
                for user in (users.list_users() if users and office else []) if user.get("id")}
    viewer = request.state.auth_user
    accounts[actor] = viewer.get("name") or viewer.get("username") or ""
    private_folders = {sha256(key.encode()).hexdigest(): key for key in accounts}

    from app.services import pds_quickbooks_bridge as qb, pds_quickbooks_purchase_orders as qb_po
    handoffs = {}
    if office:
        try:
            for label, path in (("Invoice", qb._ledger_path(request)), ("Purchase order", qb_po._path(request))):
                handoffs[label] = qb._load(path)["items"]
        except (HTTPException, OSError):
            pass  # Email history stays available if a handoff ledger needs repair.

    def add(kind, state, at, provider, snap, reference="", staff_id="", staff_name="", accounting_receipt=None):
        if (
            state
            not in (
                "submitted",
                "sent",
                "sending",
                "needs_review",
                "review",
                "uncertain",
                "not_sent",
                "failed",
                "accepted",
                "sent_to_provider",
            )
            or not at
        ):
            return
        try:
            moment = datetime.fromisoformat(str(at).replace("Z", "+00:00"))
            if not moment.tzinfo:
                moment = moment.replace(tzinfo=timezone.utc)
            if not start <= moment.astimezone(ZoneInfo("America/Los_Angeles")).date() <= end:
                return
        except ValueError:
            return
        status = {
            "submitted": "Accepted by provider",
            "sent": "Accepted by provider",
            "accepted": "Accepted by provider",
            "needs_review": "Check provider status",
            "uncertain": "Check provider status",
            "review": "Check provider status",
            "sending": "Submission in progress",
        }.get(state, state.replace("_", " ").capitalize())
        if staff_name and not staff_id:
            matches = [key for key, label in accounts.items() if label.casefold() == staff_name.casefold()]
            if len(matches) == 1:
                staff_id = matches[0]
        staff_label = staff_name or accounts.get(staff_id)
        accounting = {}
        if office and accounting_receipt and kind in ("Invoice", "Purchase order"):
            from app.services.pds_sent_handoffs import qualifies
            if qualifies("invoice" if kind == "Invoice" else "supplier_po", accounting_receipt):
                prior = handoffs.get(kind, {}).get(snap.get("number")) or {}
                if prior.get("email_receipt_id") == accounting_receipt["id"]:
                    label = "Entered QuickBooks review"
                elif prior:
                    label = "Previously prepared · check current version"
                else:
                    label = "Check QuickBooks review"
                accounting = dict(accounting_review=label, accounting_number=snap.get("number"))
        rows.append(
            dict(
                kind=kind, **accounting, **({"doorks_invoice":snap.get("number")} if office and kind=="Invoice" else {}),
                subject=snap.get("subject") or kind,
                to=addresses(snap.get("to_recipients") or snap.get("to")),
                cc=addresses(snap.get("cc_recipients") or snap.get("cc")),
                body=snap.get("text") or snap.get("body") or "",
                reference=reference or "",
                status=status,
                at=moment.isoformat(),
                provider_id=provider or "",
                sender=snap.get("from", ""),
                staff_id=(staff_id or "name:" + staff_label) if staff_label else "",
                staff_name=staff_label or "Sender not recorded",
                reply_to=snap.get("reply_to", ""),
            )
        )

    from app.services.pds_center_access import unlocked
    center_open = unlocked(request)
    own = mail.folder(request)
    paths = own.parent.glob("*/*.json") if office else own.glob("*.json")
    for path in paths:
        row = json.loads(path.read_text())
        if not mail.visible_message(request, row) or (row.get('case_id') and not center_open):
            continue
        add("Business email", row.get("status"), row.get("updated_at"), row.get("provider_id"), row,
            staff_id=row.get("sent_by") or private_folders.get(path.parent.name, ""), staff_name=row.get("sent_by_name") or "")
    document_mail = delivery._load(delivery._file(request)) if office else []
    for row in document_mail:
        s = row.get("snapshot", {})
        add(
            str(s.get("kind", "Document")).title(),
            row.get("state"),
            row.get("completed_at") or row.get("decided_at"),
            row.get("provider_message_id"),
            s,
            s.get("quickbooks_number") or s.get("number"), staff_id=row.get("decided_by") or "", accounting_receipt=row,
        )
    if pds_roles.may_purchase(request, "pds"):
        from app.routers import pds_supplier_quotes as rfq

        for row in po._read(po._path(request, "pds")):
            s = row.get("snapshot", {})
            add(
                "Purchase order",
                row.get("state"),
                row.get("completed_at") or row.get("decided_at"),
                row.get("provider_message_id"),
                s,
                s.get("number"), staff_id=row.get("decided_by") or "", accounting_receipt=row,
            )
        for row in rfq._read(rfq._folder(request) / "requests.json"):
            add(
                "Supplier quote",
                "sent" if row.get("sent_at") else "needs_review" if row.get("send_intent_id") else "",
                row.get("sent_at") or row.get("send_requested_at"),
                row.get("provider_message_id"),
                dict(
                    to=row.get("sent_to") or row.get("supplier_email"),
                    cc=row.get("sent_cc"),
                    subject=row.get("sent_subject") or row.get("email_subject"),
                    body=row.get("sent_body") or row.get("email_message"),
                ),
                row.get("job_number"), staff_id=row.get("sent_by") or "",
                staff_name=next((entry.get("by") for entry in reversed(row.get("history") or [])
                                 if entry.get("action") == "send_intent" and entry.get("by")), ""),
            )
    if office and role == "office_admin":
        for row in dispatch._read(dispatch._path(request, "pds")):
            s = row.get("message", {})
            add(
                "Dispatch ETA",
                row.get("state"),
                row.get("completed_at") or row.get("decided_at"),
                row.get("provider_message_id"),
                s,
                s.get("job_number"), staff_id=row.get("decided_by") or "",
            )
        if (Path(request.app.state.data_dir) / "pds_schedule_notifications/approvals.sqlite3").is_file():
            with visits._db(request) as db:
                for row in db.execute("SELECT * FROM proposals WHERE decided_at IS NOT NULL"):
                    add(
                        "Customer schedule",
                        row["status"],
                        row["decided_at"],
                        row["provider_id"],
                        dict(
                            subject=row["subject"], body=row["message"], to=row["recipient"], cc=row["cc"]
                        ),
                        row["job_id"], staff_id=row["sent_by"] or "",
                    )
    if office and (Path(request.app.state.data_dir) / "pds_schedule_notifications/crew.sqlite3").exists():
        import sqlite3
        from contextlib import closing

        with closing(
            sqlite3.connect(Path(request.app.state.data_dir) / "pds_schedule_notifications/crew.sqlite3")
        ) as db:
            for day, person, status, provider, at, staff in db.execute(
                "SELECT day,person,status,provider_id,created_at,actor FROM reminders WHERE channel='email'"
            ):
                add(
                    "Crew schedule",
                    status,
                    at,
                    provider,
                    dict(subject="Crew schedule · " + day),
                    str(person), staff_id=staff or "",
                )
    events = delivery._delivery_events(request, {r["provider_id"] for r in rows if r["provider_id"]})
    for row in rows:
        if event := events.get(row["provider_id"]):
            row["status"] = event["delivery_status"].replace("_", " ").capitalize()
    return sorted(rows, key=lambda r: r["at"], reverse=True)
