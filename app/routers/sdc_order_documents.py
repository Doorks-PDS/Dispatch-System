"""SDC order ticket documents, backed by the existing workspace/vault stores."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal, Optional

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel

from app.services import sdc_order_documents as service

router = APIRouter(prefix="/sdc/order-tickets", tags=["sdc-order-tickets"])


class LinkRequest(BaseModel):
    collection: Literal["estimates_invoices", "purchase_orders", "expenses", "document_vault"]
    record_id: str


@router.get("/{order_id}")
def ticket(order_id: str, request: Request):
    from app.services import sdc_order_mail
    context=service.ticket_context(request, order_id)
    context['atlas_messages']=sdc_order_mail.related(request,order_id)
    return context


@router.get("/{order_id}/brief")
def brief(order_id: str, request: Request):
    return service.ticket_brief(request, order_id)


@router.get("/{order_id}/candidates")
def candidates(order_id: str, request: Request, collection: str, q: str = ""):
    from app.routers import document_vault as vault, workspaces as ws
    ws.guard(request, "sdc", "orders")
    if collection not in (*service.COLLECTIONS, "document_vault"):
        raise HTTPException(422, "Choose a supported SDC document collection")
    if len(q) > 120:
        raise HTTPException(422, "Search is limited to 120 characters")
    with ws._lock, vault._lock:
        orders = service._orders(request)
        order = service.require_order(request, order_id, orders=orders)
        rows = service._vault_rows(request) if collection == "document_vault" else service._rows(service.workspace_path(request, collection))
        found = []
        needle = q.strip().casefold()
        for row in rows:
            if row.get("source_order_id"):
                continue
            haystack = " ".join(str(row.get(key) or "") for key in ("document_number", "document_type", "po_number", "customer", "vendor", "description", "original_filename", "work_order_number", "job_number", "reference"))
            if needle and needle not in haystack.casefold():
                continue
            # Never offer an established link to another saved order.
            if any(service.match_order(row, other, orders, collection=collection) for other in orders if other.get("id") != order_id):
                continue
            found.append(service._card(collection, row, service.match_order(row, order, orders, collection=collection)))
        found.sort(key=lambda row: (row["date"], row["number"]), reverse=True)
        return {"items": found[:50], "matching_count": len(found), "limit": 50}


@router.post("/{order_id}/link")
def link(order_id: str, payload: LinkRequest, request: Request):
    from app.routers import document_vault as vault, workspaces as ws
    from app.services.doorks_po_lock import po_write_lock
    from contextlib import nullcontext
    ws.guard(request, "sdc", "orders")
    po_guard = po_write_lock(request, "sdc") if payload.collection == "purchase_orders" else nullcontext()
    with po_guard, ws._lock, vault._lock:
        orders = service._orders(request)
        order = service.require_order(request, order_id, orders=orders)
        path = vault.paths(request, "sdc")[1] if payload.collection == "document_vault" else service.workspace_path(request, payload.collection)
        rows = service._rows(path)
        matches = [row for row in rows if str(row.get("id") or "") == payload.record_id]
        if len(matches) != 1:
            raise HTTPException(404 if not matches else 409, "Choose one saved SDC document")
        row = matches[0]
        previous = str(row.get("source_order_id") or "")
        if previous and previous != order_id:
            raise HTTPException(409, "This document is already linked to another SDC order")
        if any(service.match_order(row, other, orders, collection=payload.collection) for other in orders if other.get("id") != order_id):
            raise HTTPException(409, "This document belongs to another saved SDC order")
        if previous == order_id:
            return {"item": service._card(payload.collection, row, "order_id"), "already_linked": True}
        customer = service._norm(row.get("customer") or row.get("customer_name"))
        expected = service._norm(order.get("customer") or order.get("customer_name"))
        if customer and expected and customer != expected:
            raise HTTPException(409, "Document customer does not match this SDC order")
        row["source_order_id"] = order_id
        actor = getattr(request.state, "auth_user", {})
        row["order_linked_by"] = str(actor.get("id") or actor.get("username") or actor.get("name") or "office_admin")
        row["order_linked_at"] = datetime.now(timezone.utc).isoformat()
        (vault.write if payload.collection == "document_vault" else ws.save)(path, rows)
        return {"item": service._card(payload.collection, row, "order_id"), "already_linked": False}


@router.post("/{order_id}/documents")
async def upload(order_id: str, request: Request, document_type: str = Form(...),
                 vendor: str = Form(""), document_number: str = Form(""),
                 document_date: str = Form(""), notes: str = Form(""),
                 file: Optional[UploadFile] = File(None)):
    from app.routers import document_vault as vault, workspaces as ws
    ws.guard(request, "sdc", "orders")
    if document_type not in {"receipt", "purchase_order", "estimate", "invoice", "packing_slip", "vendor_bill", "other"}:
        raise HTTPException(422, "Choose a supported ticket document type")
    # The vault validates and saves the order link under the workspace lock.
    order = service.require_order(request, order_id)
    return await vault.create(
        platform="sdc", request=request, document_type=document_type, vendor=vendor,
        document_number=document_number, document_date=document_date, po_number="",
        job_number=service.order_reference(order), notes=notes, extracted_json="",
        library_scope="business" if document_type in {"estimate", "invoice", "purchase_order"} else "accounting",
        file=file, source_order_id=order_id,
    )
