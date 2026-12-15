"""Use accepted vendor email receipts for PDS purchasing and dispatch."""
from decimal import Decimal, InvalidOperation
import json
from fastapi import HTTPException
from app.services.file_transaction import file_transaction

OPEN_PO = {"draft", "submitted"}
OPEN_DISPATCH = {"dispatch", "scheduled", "new", "approved", "quote", "quote sent", "complete/quote", "in progress", "to be quoted"}


def accepted(po, receipt):
    from app.services import moses_po_delivery as mail, pds_desktop_numbers as desktop
    snap = receipt.get("snapshot") or {}
    if (receipt.get("state") != "sent" or receipt.get("platform") != "pds" or
        receipt.get("record_id") != po.get("id") or not po.get("id") or
        snap.get("number") != po.get("po_number") or snap.get("vendor") != po.get("vendor")):
        return False
    if snap.get("source_hash"):
        return snap["source_hash"] == desktop.source_hash("supplier_po", po)
    # Historical receipts have no source hash. Match the actual saved PDF fields.
    try:
        return (bool(snap.get("to")) and Decimal(str(po.get("total"))) == Decimal(str(snap["total"]))
                and [list(line) for line in mail._line_items(po)] == snap.get("lines")
                and all(str(po.get(k) or "")[:limit] == snap.get(k, "") for k,limit in (("date",30),("ship_to",300),("notes",1000)))
                and (not (po.get("vendor_email") or po.get("supplier_email")) or
                     str(po.get("vendor_email") or po.get("supplier_email")).casefold() == str(snap["to"]).casefold()))
    except (KeyError, InvalidOperation, HTTPException, TypeError):
        return False


def receipt_index(request):
    from app.services.pds_tax_report import records
    receipts = {}
    for row in records(request, "moses_pds/moses_po_delivery_actions.json"):
        if row.get("platform") == "pds" and row.get("state") == "sent":
            receipts.setdefault(row.get("record_id"), []).append(row)
    return receipts


def apply(request, receipt):
    from app.routers import pds_purchase_orders as orders
    from app.services.doorks_po_lock import po_write_lock
    with po_write_lock(request, "pds"), orders._lock:
        path, _ = orders._paths(request)
        rows = orders._read(path, [])
        po = next((r for r in rows if r.get("id") == receipt["record_id"]), {})
        if not accepted(po, receipt) or str(po.get("status")).lower() in {"cancelled", "canceled", "void"}:
            return "Review the changed purchase order before updating the dispatch."
        if str(po.get("status") or "draft").casefold() in OPEN_PO:
            po["status"] = "Ordered"
            orders._write(path, rows)
        advance_dispatch(request, po)
    return ""


def advance_dispatch(request, po, *, eligible=OPEN_DISPATCH):
    from app.services import pds_quickbooks_purchase_orders as qb
    from app.services.job_history import editor_fields
    calendar = getattr(request.app.state, "calendar_store", None)
    if not calendar or not (po.get("job_id") or po.get("work_order") or po.get("work_order_number")):
        return ""
    with file_transaction(calendar.path):
        # Imported status labels can be normalized to Dispatch by list_jobs().
        # Check the saved status before advancing a ticket.
        job = qb._job(po, json.loads(calendar.path.read_text())["jobs"])
        if job and job.get("kind") == "dispatch" and str(job.get("status") or "").casefold() in eligible:
            calendar.update_job(job["id"], {"status":"Parts on Order", **editor_fields(request)})
