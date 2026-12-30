"""Supporting activity for the PDS employee report, separate from document bonus counts."""
import re
from pathlib import Path

from fastapi import HTTPException
from app.services import pds_document_activity as activity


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
    root = Path(request.app.state.data_dir)

    def supporting_rows(filename, label, *, nested=False):
        # Supporting records cannot affect a sent-document count. Quarantine
        # damaged individual entries, but do not report an unreadable file as empty.
        data = activity._read(root / filename, label, {"items": []} if nested else [])
        rows = data
        if nested:
            rows = data.get("items") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            raise HTTPException(503, f"{label} records are invalid; activity is unavailable")
        valid = [row for row in rows if isinstance(row, dict) and (not nested or activity._text(row.get("id")))]
        if len(valid) != len(rows):
            message = f"{label} activity may be incomplete. Skipped {len(rows) - len(valid)} invalid entries."
            result["dashboard_warnings"].append(message)
            result["warnings"].append(message)
        return valid

    def add(kind, key, stamp, name, number, customer="", job=None, **extra):
        when = activity._when(stamp)
        if not when or when.strftime("%Y-%m") != month or (kind, key) in seen:
            return
        seen.add((kind, key))
        items.append(dict(kind=kind, employee=activity._text(name) or "Unassigned", date=when.date().isoformat(), number=number,
                          customer=customer, job_id=(job or {}).get("id", ""), job_number=(job or {}).get("job_number", ""), **extra))

    for job in jobs:
        indexed_forms = [(i, f, "") for i, f in enumerate(job.get("completion_forms") or [])]
        indexed_forms.extend((i, f, "recommendation") for i, f in enumerate(job.get("recommendation_forms") or []))
        for index, form, default_kind in indexed_forms:
            if not isinstance(form, dict):
                continue
            name = form.get("technician_name")
            if not office and str(name or "").casefold() != str(user.get("name") or "").casefold():
                continue
            category = default_kind or form.get("form_kind") or ("recommendation" if job.get("kind") == "sales_lead" or
                (form.get("recommendations") and not form.get("time_in") and not form.get("time_out")) else "completion")
            label = "Recommendation form" if category == "recommendation" else "Completion form"
            add(label, (job.get("id"), form.get("id") or index), form.get("created_at") or form.get("form_date") or form.get("date"), name,
                "Form " + str(index + 1), job.get("customer", ""), job, status=form.get("status_update", ""))

    if office:
        orders = supporting_rows("pds_purchase_orders/records.json", "Purchase order")
        for order in orders:
            if order.get("deleted_at"):
                continue
            job = activity._linked_job(dict(job_id=order.get("job_id"), job_number=order.get("work_order_number") or order.get("work_order"), customer=order.get("customer")), jobs)
            add("Purchase order", order.get("id") or order.get("po_number"), order.get("created_at"),
                names.get(str(order.get("created_by_id"))) or order.get("created_by"), order.get("po_number", ""),
                order.get("vendor", ""), job, status=order.get("status", ""), po_id=order.get("id", ""))

    if office:
        # Only report the reference and work date. Payroll amounts, reasons for leave
        # and signatures do not belong in the office activity view.
        from app.services.pds_absence_views import holiday_requests, sick_timecards
        cards = supporting_rows("time_cards.json", "Time card", nested=True)
        requests = supporting_rows("timeoff_requests.json", "Time off request", nested=True)
        for entry in requests:
            entry.setdefault("employee_name", "")
            entry["status"] = activity._text(entry.get("status"))
        for label, date_key, name_key, rows in (
            ("Time card", "date", "technician_name", [*cards, *sick_timecards(requests, month)]),
            ("Time off request", "created_at", "employee_name", [*requests, *holiday_requests(cards)]),
        ):
            for row in rows:
                if row.get("id"):
                    add(label, row["id"], row.get(date_key), row.get(name_key) or row.get("employee_name"),
                        row.get("date") or row.get("start_date") or label, status=row.get("status", ""))
        documents = activity._records(activity._configured_path(request, "documents_store", "index_path", "documents_index.json"), "Documents", "items")
        for row in documents:
            if row.get("type") == "signoff":
                add("Sign-off", row.get("filename") or row.get("id"), row.get("created_at") or row.get("date"),
                    signoff_employee(row, names.values()), row.get("number"), row.get("customer", ""), activity._linked_job(row, jobs))
    from app.routers.receipts import receipt_scope
    try:
        receipt_owner = receipt_scope(request)
        may_read_receipts = True
    except HTTPException as exc:
        if exc.status_code != 403:
            raise
        may_read_receipts = False
    if may_read_receipts:
        for receipt in supporting_rows("receipts/receipts.json", "Receipt"):
            if receipt.get("deleted_at") or not receipt.get("id"):
                continue
            uid = str(receipt.get("uploaded_by_id") or "")
            if receipt_owner and uid != receipt_owner:
                continue
            add("Packing slip" if receipt.get("document_type") == "Packing Slip" else "Receipt upload", receipt["id"],
                receipt.get("created_at"), names.get(uid), receipt.get("receipt_number") or receipt.get("po_number") or receipt.get("filename", ""),
                receipt.get("vendor", ""), receipt_id=receipt["id"], status=receipt.get("authorization_status", ""))
    items.sort(key=lambda item: item["date"], reverse=True)
    orders = [item for item in items if item["kind"] == "Purchase order"]
    result["totals"]["purchase_orders"] = len(orders)
    result.update(purchase_orders=orders, supporting=[item for item in items if item["kind"] != "Purchase order"],
                  uploads_locked=office and not unlocked)
    return result
