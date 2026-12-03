"""Supporting activity for the PDS employee report, separate from document bonus counts."""
import re
from app.services import pds_document_activity as activity
from app.services.pds_tax_report import records


def signoff_employee(row, roster):
    raw = str(row.get("primary_technician") or row.get("completed_by") or row.get("techs") or "").strip()
    # The sign-off checkbox stores a literal crew suffix inside completed_by.
    name = re.split(r"\s*\+\s*|;|\s+/\s+|\s+&\s+|\s+and\s+|\n", raw, maxsplit=1, flags=re.I)[0].strip()
    known = {str(n).casefold(): n for n in roster if n}
    if name.casefold() in known:
        return known[name.casefold()]
    if re.fullmatch(r"additional tech(?:nician)?s? on\s?site",name,re.I):
        return ""
    first, sep, others = name.partition(",")
    if sep and (first.strip().casefold() in known or (len(first.split())>1 and len(others.split())>1)):
        return known.get(first.strip().casefold(), first.strip())
    return name


def report(request, month):
    result = activity.report(request, month)
    jobs = activity._records(activity._configured_path(request, "calendar_store", "path", "calendar_jobs.json"), "Jobs", "jobs")
    users = activity._records(activity._configured_path(request, "users_store", "path", "users.json"), "Users", "items")
    user = request.state.auth_user
    office = request.state.auth_role in ("office", "office_admin")
    unlocked = office and bool(user.get("id")) and request.session.get("accounting_pin_user") == str(user["id"])
    names = {str(u["id"]): u.get("name") for u in users if u.get("id")}
    items = []
    seen = set()

    def add(kind, key, stamp, name, number, customer="", job=None, **extra):
        when = activity._when(stamp)
        if not when or when.strftime("%Y-%m") != month or (kind, key) in seen:
            return
        seen.add((kind, key))
        items.append(dict(kind=kind, employee=name or "Unassigned", date=when.date().isoformat(), number=number,
                          customer=customer, job_id=(job or {}).get("id", ""), job_number=(job or {}).get("job_number", ""), **extra))

    for job in jobs:
        for index, form in enumerate(job.get("completion_forms") or []):
            if not isinstance(form, dict):
                continue
            name = form.get("technician_name")
            if not office and str(name or "").casefold() != str(user.get("name") or "").casefold():
                continue
            category = form.get("form_kind") or ("recommendation" if job.get("kind") == "sales_lead" or
                (form.get("recommendations") and not form.get("time_in") and not form.get("time_out")) else "completion")
            label = "Recommendation form" if category == "recommendation" else "Completion form"
            add(label, (job.get("id"), form.get("id") or index), form.get("created_at") or form.get("date"), name,
                "Form " + str(index + 1), job.get("customer", ""), job, status=form.get("status_update", ""))

    if office:
        orders = records(request, "pds_purchase_orders/records.json")
        by_id = {o["id"]:o for o in orders if o.get("id")}
        for receipt in records(request, "moses_pds/moses_po_delivery_actions.json"):
            if receipt.get("state") != "sent" or receipt.get("platform") != "pds":
                continue
            order = by_id.get(receipt.get("record_id"), {})
            snap = receipt.get("snapshot") or {}
            actor = str(receipt.get("decided_by") or receipt.get("requested_by") or "")
            add("Purchase order sent", receipt.get("id"), receipt.get("completed_at"), names.get(actor),
                snap.get("number"), snap.get("vendor"), activity._linked_job(order, jobs), po_id=order.get("id"))
        for order in orders:
            if order.get("deleted_at"):
                continue
            job = activity._linked_job(dict(job_id=order.get("job_id"), job_number=order.get("work_order_number") or order.get("work_order"), customer=order.get("customer")), jobs)
            add("Purchase order", order.get("id") or order.get("po_number"), order.get("created_at"),
                names.get(str(order.get("created_by_id"))) or order.get("created_by"), order.get("po_number", ""),
                order.get("vendor", ""), job, status=order.get("status", ""), po_id=order.get("id", ""))

    if office:
        from pathlib import Path
        root = Path(request.app.state.data_dir)
        # Only report the reference and work date. Payroll amounts, reasons for leave
        # and signatures do not belong in the office activity view.
        for filename, label, date_key, name_key in (
            ("time_cards.json", "Time card", "date", "technician_name"),
            ("timeoff_requests.json", "Time off request", "created_at", "employee_name"),
        ):
            data = activity._read(root / filename, label, {"items": []})
            for row in data.get("items", []):
                if row.get("id"):
                    add(label, row["id"], row.get(date_key), row.get(name_key) or row.get("employee_name"),
                        row.get("date") or row.get("start_date") or label, status=row.get("status", ""))
        for row in records(request, "pds_takeoffs/takeoffs.json"):
            add("Takeoff", row.get("id"), row.get("created_at"), row.get("created_by"),
                row.get("takeoff_type"), row.get("customer", ""), activity._linked_job(row, jobs))
        documents = activity._records(activity._configured_path(request, "documents_store", "index_path", "documents_index.json"), "Documents", "items")
        for row in documents:
            if row.get("type") == "signoff":
                add("Sign-off", row.get("filename") or row.get("id"), row.get("created_at") or row.get("date"),
                    signoff_employee(row, names.values()), row.get("number"), row.get("customer", ""), activity._linked_job(row, jobs))
        for door in records(request, "door_logs.json"):
            add("Door record", door.get("id"), door.get("created_at"), door.get("created_by_name"),
                door.get("door_location") or "Opening", door.get("customer", ""))
            for entry in door.get("history") or []:
                if isinstance(entry, dict) and (entry.get("id") or entry.get("source_key")):
                    add("Door service entry", (door.get("id"), entry.get("id") or entry.get("source_key")),
                        entry.get("date") or entry.get("created_at"), entry.get("technician"),
                        entry.get("door_location") or "Service entry", door.get("customer", ""), activity._linked_job(entry, jobs))

    from app.routers.receipts import receipt_scope
    from fastapi import HTTPException
    try:
        receipt_owner = receipt_scope(request)
        may_read_receipts = True
    except HTTPException as exc:
        if exc.status_code != 403:
            raise
        may_read_receipts = False
    if may_read_receipts:
        for receipt in records(request, "receipts/receipts.json"):
            if receipt.get("deleted_at") or not receipt.get("id"):
                continue
            uid = str(receipt.get("uploaded_by_id") or "")
            if receipt_owner and uid != receipt_owner:
                continue
            add("Packing slip" if receipt.get("document_type") == "Packing Slip" else "Receipt upload", receipt["id"],
                receipt.get("created_at"), names.get(uid), receipt.get("receipt_number") or receipt.get("po_number") or receipt.get("filename", ""),
                receipt.get("vendor", ""), receipt_id=receipt["id"], status=receipt.get("authorization_status", ""))
    result.update(supporting=sorted(items, key=lambda i: i["date"], reverse=True), uploads_locked=office and not unlocked)
    return result
