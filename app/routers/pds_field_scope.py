"""Read-only job paperwork projection. No original files, billing fields or edits."""
import json
from pathlib import Path
import re

from fastapi import APIRouter, HTTPException, Request, Response

from app.routers import document_vault, pds_purchase_orders
from app.services.pds_roles import STAFF_ROLES, scope_text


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


def _staff(request, response):
    pds_purchase_orders._guard(request)
    user = request.state.auth_user
    if not isinstance(user, dict) or user.get("role", request.state.auth_role) not in STAFF_ROLES:
        raise HTTPException(403, "Staff access required.")
    response.headers["Cache-Control"] = "private, no-store"


def _reference(row):
    return _key(row.get("job_number") or row.get("work_order_number") or row.get("work_order"))


def _linked(row, job, unique, *, external=False):
    if (not isinstance(row, dict) or row.get("platform", "pds") != "pds"
            or row.get("deleted") or row.get("deleted_at") or row.get("draft") or row.get("is_draft")
            or _key(row.get("status")) in {"draft", "deleted", "void", "voided", "cancelled", "canceled"}):
        return False
    customer = _key(job.get("customer") or job.get("customer_name"))
    name = _key(row.get("customer") or row.get("customer_name"))
    if name and customer and name != customer:
        return False
    if external:
        details = row.get("extracted")
        if row.get("library_scope") != "business":
            return False
        if isinstance(details, dict) and details.get("customer") and customer and _key(details["customer"]) != customer:
            return False
    if row.get("job_id"):
        return str(row["job_id"]) == str(job["id"])
    # Older vault records may only have a job number. Never infer a link
    # from PDF text, filenames or the customer name alone.
    return unique and _reference(row) == _key(job.get("job_number")) and (external or bool(name and name == customer))


def _vault(state):
    return document_vault.read(Path(state.data_dir) / "document_vault" / "pds" / "records.json")


def _number(row, external=False):
    value = row.get("document_number") if external else row.get("number") or row.get("invoice_number") or row.get("estimate_number")
    return scope_text(str(value or "")) if isinstance(value, (int, str)) else ""


@router.get("/field-index")
def field_index(request: Request, response: Response, q: str = "", mine: bool = False):
    """Search only the same public job and paperwork labels the field sees.
    Scope, quantities and lines load on demand through job_scope.
    """
    _staff(request, response)
    state = request.app.state
    if mine:
        from app.routers.pds_scheduling import my_jobs
        mine_ids = {row["id"] for row in my_jobs(request)["jobs"]}
    jobs = {}
    by_number = {}
    for job in state.calendar_store.list_jobs():
        if not isinstance(job, dict) or not job.get("id"):
            continue
        number = _key(job.get("job_number"))
        if number:
            by_number[number] = job if number not in by_number else None
        jobs[str(job["id"])] = job
    grouped = {}
    for external, source in ((False, state.documents_store.list_indexed_documents()), (True, _vault(state))):
        for doc in source:
            if not isinstance(doc, dict):
                continue
            kind = doc.get("document_type") if external else doc.get("type") or doc.get("kind")
            if kind not in {"estimate", "invoice"}:
                continue
            job = jobs.get(str(doc["job_id"])) if doc.get("job_id") else by_number.get(_reference(doc))
            if (not job or job.get("platform", "pds") != "pds" or not _linked(doc, job, True, external=external)):
                continue
            key = str(job["id"])
            if mine and key not in mine_ids:
                continue
            if key not in grouped:
                grouped[key] = dict(id=key, customer=scope_text(job.get("customer") or job.get("customer_name")),
                                    address=scope_text(job.get("address")),
                                    job_number=scope_text(str(job.get("job_number") or "")), documents=[])
            label = (kind.title() + " " + _number(doc, external)).strip()
            if label not in grouped[key]["documents"]:
                grouped[key]["documents"].append(label)
    terms = _key(q[:160]).split()
    recent = sorted(grouped.values(), key=lambda item: str(jobs[item["id"]].get("created_at") or jobs[item["id"]].get("date") or ""), reverse=True)
    matches = []
    for item in recent:
        text = _key(" ".join([item["customer"], item["address"], item["job_number"], *item["documents"]]))
        if all(term in text for term in terms):
            matches.append(item)
            if len(matches) > 30:
                break
    return {"items": matches[:30], "more": len(matches) > 30}


@router.get("/job-scope/{job_id}")
def job_scope(job_id: str, request: Request, response: Response):
    _staff(request, response)
    state = request.app.state
    calendar = state.calendar_store
    job = calendar.get_job(job_id)
    if not job or job.get("platform", "pds") != "pds":
        raise HTTPException(404, "Job not found.")
    number = _key(job.get("job_number"))
    unique = number and sum(_key(j.get("job_number")) == number for j in calendar.list_jobs()) == 1

    items = []
    for doc in state.documents_store.list_indexed_documents():
        if not _linked(doc, job, unique):
            continue
        kind = doc.get("type") or doc.get("kind")
        if kind in ("estimate", "invoice"):
            items.append({"type": kind, "number": _number(doc),
                          "scope": scope_text(doc.get("work")), "items": _lines(doc.get("items"))})
    for order in pds_purchase_orders.list_orders(request)["items"]:
        if not _linked(order, job, unique):
            continue
        lines = _lines(order.get("line_items"))
        description = scope_text(order.get("description"))
        if not lines and order.get("quantity") is not None:
            lines = _lines([order])
            if lines:
                description = ""
        items.append({"type": "purchase_order", "number": scope_text(order.get("po_number") or order.get("quickbooks_number")),
                      "scope": description, "items": lines})
    for doc in _vault(state):
        if not _linked(doc, job, unique, external=True):
            continue
        kind = doc.get("document_type")
        details = doc.get("extracted")
        if kind not in ("estimate", "invoice", "purchase_order"):
            continue
        details = details if isinstance(details, dict) else {}
        items.append({"type": kind, "number": _number(doc, True),
                      "scope": scope_text(details.get("scope")),
                      "items": _lines(details.get("items") or details.get("line_items"))})
    return {"items": items}
