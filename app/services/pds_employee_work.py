"""Supporting activity for the PDS employee report, separate from document bonus counts."""
from app.services import pds_document_activity as activity
from app.services.pds_tax_report import records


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
        for order in records(request, "pds_purchase_orders/records.json"):
            if order.get("deleted_at"):
                continue
            job = activity._linked_job(dict(job_id=order.get("job_id"), job_number=order.get("work_order_number") or order.get("work_order"), customer=order.get("customer")), jobs)
            add("Purchase order", order.get("id") or order.get("po_number"), order.get("created_at"),
                names.get(str(order.get("created_by_id"))) or order.get("created_by"), order.get("po_number", ""),
                order.get("vendor", ""), job, status=order.get("status", ""), po_id=order.get("id", ""))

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
