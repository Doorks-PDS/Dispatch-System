"""Read-only job paperwork projection. No original files, billing fields or edits."""
import json
from pathlib import Path
import re

from fastapi import APIRouter, HTTPException, Request, Response

from app.routers import document_vault, pds_purchase_orders
from app.services.pds_roles import ACCOUNT_ROLES, scope_text


router = APIRouter(prefix="/documents", tags=["documents"])


def _key(value):
    return " ".join(str(value or "").split()).casefold()


def _lines(rows):
    if isinstance(rows, str):
        try:
            rows = json.loads(rows)
        except (ValueError, RecursionError):
            return []
    if not isinstance(rows, list):
        return []
    result = []
    for line in rows:
        if not isinstance(line, dict):
            continue
        description = scope_text(line.get("description") or line.get("item") or
                                 line.get("part_number") or line.get("code") or line.get("sku"))
        if not description or description.startswith(("{", '["', "[{")):
            continue
        qty = str(line.get("qty", line.get("quantity", ""))).strip()
        result.append({"description": description, "quantity": qty if re.fullmatch(r"\d+(?:\.\d+)?", qty) else None})
    return result


@router.get("/job-scope/{job_id}")
def job_scope(job_id: str, request: Request, response: Response):
    pds_purchase_orders._guard(request)
    user = request.state.auth_user
    if not isinstance(user, dict) or user.get("role", request.state.auth_role) not in ACCOUNT_ROLES:
        raise HTTPException(403, "Staff access required.")
    response.headers["Cache-Control"] = "private, no-store"
    state = request.app.state
    calendar = state.calendar_store
    job = calendar.get_job(job_id)
    if not job or job.get("platform", "pds") != "pds":
        raise HTTPException(404, "Job not found.")
    number = _key(job.get("job_number"))
    customer = _key(job.get("customer") or job.get("customer_name"))
    unique = number and sum(_key(j.get("job_number")) == number for j in calendar.list_jobs()) == 1

    def linked(row, *, external=False):
        if (not isinstance(row, dict) or row.get("platform", "pds") != "pds"
                or row.get("deleted") or row.get("deleted_at") or row.get("draft")
                or _key(row.get("status")) in {"draft", "deleted", "void", "voided", "cancelled", "canceled"}):
            return False
        name = _key(row.get("customer") or row.get("customer_name"))
        if name and customer and name != customer:
            return False
        if row.get("job_id"):
            return str(row["job_id"]) == job_id
        ref = _key(row.get("job_number") or row.get("work_order_number") or row.get("work_order"))
        # Older vault records have only the explicit job number. Never infer a
        # match from PDF text, a filename, or a customer name alone.
        return unique and ref == number and (external or (name and name == customer))

    items = []
    for doc in state.documents_store.list_indexed_documents():
        if not linked(doc):
            continue
        kind = doc.get("type") or doc.get("kind")
        if kind in ("estimate", "invoice"):
            items.append({"type": kind, "number": scope_text(doc.get("number") or doc.get("invoice_number")),
                          "scope": scope_text(doc.get("work")), "items": _lines(doc.get("items"))})
    for order in pds_purchase_orders.list_orders(request)["items"]:
        if not linked(order):
            continue
        lines = _lines(order.get("line_items"))
        description = scope_text(order.get("description"))
        if not lines and order.get("quantity") is not None:
            lines = _lines([order])
            if lines:
                description = ""
        items.append({"type": "purchase_order", "number": scope_text(order.get("po_number") or order.get("quickbooks_number")),
                      "scope": description, "items": lines})
    index = Path(state.data_dir) / "document_vault" / "pds" / "records.json"
    for doc in document_vault.read(index):
        if not linked(doc, external=True) or doc.get("library_scope") != "business":
            continue
        kind = doc.get("document_type")
        details = doc.get("extracted")
        if kind not in ("estimate", "invoice", "purchase_order"):
            continue
        details = details if isinstance(details, dict) else {}
        if details.get("customer") and customer and _key(details["customer"]) != customer:
            continue
        items.append({"type": kind, "number": scope_text(doc.get("document_number")),
                      "scope": scope_text(details.get("scope")),
                      "items": _lines(details.get("items") or details.get("line_items"))})
    return {"items": items}
