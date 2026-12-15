"""SDC ticket links over the existing workspace and document-vault stores.

An order ID is the authoritative new link. Historical job/order numbers are
accepted only when they identify one saved SDC order. A customer name alone is
never a relationship. This module never reads PDS or retired Doorks stores.
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import quote

from fastapi import HTTPException

COLLECTIONS = ("estimates_invoices", "purchase_orders", "expenses")
ORDER_REF_FIELDS = ("order_number", "ref", "job_number", "work_order_number")
DOC_REF_FIELDS = ("work_order_number", "job_number", "order_number")


def _text(value):
    return str(value or "").strip()


def _norm(value):
    return _text(value).casefold()


def workspace_path(request, kind):
    return Path(request.app.state.data_dir) / "business_workspaces" / "sdc" / (kind + ".json")


def _rows(path):
    from app.routers.workspaces import load
    try:
        rows = load(path)
    except (ValueError, TypeError, OSError) as exc:
        raise HTTPException(500, "SDC records could not be read; no changes were made") from exc
    if any(not isinstance(row, dict) for row in rows):
        raise HTTPException(500, "Invalid SDC records; no changes were made")
    return rows


def order_reference(order):
    return next((_text(order.get(key)) for key in ORDER_REF_FIELDS if _text(order.get(key))), _text(order.get("id")))


def _orders(request):
    return _rows(workspace_path(request, "orders"))


def require_order(request, order_id, *, orders=None):
    if not isinstance(order_id, str) or not 1 <= len(order_id) <= 100:
        raise HTTPException(422, "Choose a saved SDC order")
    rows = _orders(request) if orders is None else orders
    matches = [row for row in rows if _text(row.get("id")) == order_id]
    if not matches:
        raise HTTPException(404, "SDC order not found")
    if len(matches) != 1:
        raise HTTPException(409, "This SDC order ID is duplicated; review the saved records")
    return matches[0]


def _reference_owners(orders):
    owners = {}
    for order in orders:
        identifier = _text(order.get("id"))
        if not identifier:
            continue
        for key in ORDER_REF_FIELDS:
            ref = _norm(order.get(key))
            if ref:
                owners.setdefault(ref, set()).add(identifier)
    return owners


def _estimate_owners(orders):
    owners = {}
    for order in orders:
        estimate_id = _text(order.get("source_estimate_id"))
        if estimate_id:
            owners.setdefault(estimate_id, set()).add(_text(order.get("id")))
    return owners


def match_order(row, order, orders, *, collection=""):
    """Return a proved relationship or an empty string; never fuzzy-match."""
    order_id = _text(order.get("id"))
    explicit = _text(row.get("source_order_id"))
    if explicit:
        return "order_id" if explicit == order_id else ""
    # Approved estimates may have created an order before explicit links existed.
    if collection == "estimates_invoices":
        source_estimate = _text(order.get("source_estimate_id"))
        if source_estimate and _estimate_owners(orders).get(source_estimate) == {order_id}:
            if _text(row.get("id")) == source_estimate or _text(row.get("source_estimate_id")) == source_estimate:
                return "source_estimate"
    owners = _reference_owners(orders)
    refs = [_norm(row.get(key)) for key in DOC_REF_FIELDS if _norm(row.get(key))]
    matched = [owners[ref] for ref in refs if ref in owners]
    if matched and all(candidates == {order_id} for candidates in matched):
        return "unique_order_number"
    return ""


def validate_link(request, kind, data, existing=None):
    """Validate new or edited SDC links while the workspace lock is held."""
    if kind not in COLLECTIONS:
        return
    existing = existing or {}
    if "source_order_id" not in data and not existing.get("source_order_id"):
        return
    incoming = data.get("source_order_id", existing.get("source_order_id"))
    if not isinstance(incoming, str):
        raise HTTPException(422, "SDC order link must be a saved order ID")
    order_id = incoming.strip()
    previous = _text(existing.get("source_order_id"))
    if previous and order_id != previous:
        raise HTTPException(409, "This record is linked to another SDC order; review its existing ticket")
    if not order_id:
        data.pop("source_order_id", None)
        return
    order = require_order(request, order_id)
    merged = {**existing, **data}
    # Do not permit a prefilled ticket to be relabeled as a different customer.
    expected_customer = _norm(order.get("customer") or order.get("customer_name"))
    actual_customer = _norm(merged.get("customer") or merged.get("customer_name"))
    prior_customer = _norm(existing.get("customer") or existing.get("customer_name"))
    if expected_customer and actual_customer and expected_customer != actual_customer and (not previous or actual_customer != prior_customer):
        raise HTTPException(409, "Customer does not match the linked SDC order")
    accepted_refs = {_norm(order.get(key)) for key in ORDER_REF_FIELDS if _norm(order.get(key))}
    accepted_refs.add(_norm(order_id))
    for key in DOC_REF_FIELDS:
        value = _norm(merged.get(key))
        # An exact existing link survives a later order-number correction. Keep
        # the historical number printed on an invoice; reject new mismatches.
        if value and value not in accepted_refs and (not previous or value != _norm(existing.get(key))):
            raise HTTPException(409, "Order number does not match the linked SDC order")
    data["source_order_id"] = order_id


def assign_document_number(request, data, records):
    """Reserve SDC estimate/invoice numbers under the existing workspace lock."""
    kind = _norm(data.get("document_type"))
    if kind not in {"estimate", "invoice"}:
        raise HTTPException(422, "Choose Estimate or Invoice")
    prefix = "EST" if kind == "estimate" else "INV"
    path = workspace_path(request, "estimates_invoices").parent / (kind + "_sequence.json")
    current = 0
    if path.exists():
        try:
            counter = json.loads(path.read_text(encoding="utf-8"))
            current = int(counter["last"])
            if current < 0:
                raise ValueError()
        except (OSError, ValueError, TypeError, KeyError) as exc:
            raise HTTPException(500, "SDC document sequence needs review; no document was created") from exc
    for row in records:
        match = re.fullmatch(re.escape(prefix) + r"-(\d+)", _text(row.get("document_number")), re.I)
        if match:
            current = max(current, int(match.group(1)))
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump({"last": current + 1}, stream)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)
    data["document_type"] = "Estimate" if kind == "estimate" else "Invoice"
    data["document_number"] = f"{prefix}-{current + 1:05d}"


def _money(value):
    if value in (None, ""):
        return None
    try:
        amount = Decimal(str(value))
        return format(amount, ".2f") if amount.is_finite() else None
    except (InvalidOperation, ValueError, TypeError):
        return None


def _card(collection, row, match):
    if collection == "estimates_invoices":
        kind = _norm(row.get("document_type"))
    elif collection == "purchase_orders":
        kind = "purchase_order"
    elif collection == "expenses":
        kind = "expense"
    else:
        kind = _norm(row.get("document_type")) or "other"
    identifier = _text(row.get("id"))
    return {
        "id": identifier, "collection": collection, "document_type": kind,
        "number": _text(row.get("document_number") or row.get("po_number") or row.get("reference")),
        "title": _text(row.get("vendor") or row.get("customer") or row.get("description") or row.get("original_filename"))[:240],
        "date": _text(row.get("document_date") or row.get("date") or row.get("created_at"))[:30],
        "status": _text(row.get("authorization_status") or row.get("status") or row.get("review_status")),
        "amount": _money(row.get("total", row.get("amount"))),
        "match": match,
        "file_url": f"/document-vault/sdc/{quote(identifier, safe='')}/file" if collection == "document_vault" and row.get("attachment") else "",
        "notes": _text(row.get("notes")) if collection == "document_vault" else "",
    }


def _vault_rows(request):
    return _rows(Path(request.app.state.data_dir) / "document_vault" / "sdc" / "records.json")


def receipt_po(document, purchase_orders):
    """A printed PO must uniquely identify a saved Saddleback purchase order."""
    number=_norm(document.get('po_number'))
    if not number:
        return None
    matches=[row for row in purchase_orders if _norm(row.get('po_number'))==number]
    if len(matches)!=1:
        return None
    po=matches[0]
    if document.get('source_order_id') and po.get('source_order_id') and document['source_order_id']!=po['source_order_id']:
        return None
    return po


def ticket_context(request, order_id):
    from app.routers import document_vault as vault, workspaces as ws
    ws.guard(request, "sdc", "orders")
    with ws._lock, vault._lock:
        orders = _orders(request)
        order = require_order(request, order_id, orders=orders)
        documents = []
        ambiguous = 0
        owners = _reference_owners(orders)
        refs = {_norm(order.get(key)) for key in ORDER_REF_FIELDS if _norm(order.get(key))}
        purchase_orders = _rows(workspace_path(request,"purchase_orders"))
        for kind in (*COLLECTIONS, "document_vault"):
            rows = _vault_rows(request) if kind == "document_vault" else _rows(workspace_path(request, kind))
            for row in rows:
                match = match_order(row, order, orders, collection=kind)
                if not match and kind=='document_vault' and row.get('document_type') in ('receipt','packing_slip') and not any(
                        row.get(k) for k in ('source_order_id',*DOC_REF_FIELDS)):
                    po=receipt_po(row,purchase_orders)
                    if po and match_order(po,order,orders,collection='purchase_orders'):
                        match='purchase_order'
                if match:
                    documents.append(_card(kind, row, match))
                elif not row.get("source_order_id") and any(
                    _norm(row.get(key)) in refs and len(owners.get(_norm(row.get(key)), set())) > 1
                    for key in DOC_REF_FIELDS
                ):
                    ambiguous += 1
        documents.sort(key=lambda row: (row["date"], row["number"]), reverse=True)
        return {"order": dict(order), "order_reference": order_reference(order), "documents": documents,
                "ambiguous_references": ambiguous, "workspace": "sdc"}


def guard_order_delete(request, order_id):
    context = ticket_context(request, order_id)
    if context["documents"] or context["ambiguous_references"]:
        raise HTTPException(409, "This SDC order has linked or ambiguous documents. Keep the order to preserve its history.")


def ticket_brief(request, order_id):
    """Deterministic read-only context usable even when the live agent is off."""
    context = ticket_context(request, order_id)
    order = context["order"]
    documents = context["documents"]
    counts = {kind: sum(row["document_type"] == kind for row in documents)
              for kind in ("estimate", "invoice", "purchase_order", "receipt", "expense")}
    missing = []
    if not counts["estimate"]:
        missing.append("No estimate is linked to this order.")
    if not counts["invoice"]:
        missing.append("No invoice is linked to this order.")
    if context["ambiguous_references"]:
        missing.append(f'{context["ambiguous_references"]} historical document reference(s) need an explicit order link.')
    unverified = [label for key, label in (("payment_received", "payment received"), ("sales_tax_collected", "sales tax collected"), ("shipping_cost", "shipping cost")) if _money(order.get(key)) is None]
    if unverified:
        missing.append("Unverified order breakdown: " + ", ".join(unverified) + ".")
    return {
        "workspace": "sdc", "order_id": order_id, "order_reference": context["order_reference"],
        "customer": _text(order.get("customer") or order.get("customer_name")),
        "status": _text(order.get("status")), "item": _text(order.get("item") or order.get("description"))[:1000],
        "document_counts": counts, "documents": documents, "review_items": missing,
        "read_only": True, "source": "Saved SDC order and its linked records",
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }


def ticket_review_text(request, order_id):
    brief = ticket_brief(request, order_id)
    heading = " · ".join(filter(None, [brief["customer"], brief["order_reference"], brief["status"]]))
    lines = [heading, brief["item"]]
    documents = brief["documents"]
    if documents:
        lines.extend(["", f"Linked documents ({len(documents)})"])
        for document in documents[:12]:
            label = document["document_type"].replace("_", " ").title()
            ref = document["number"] or document["title"]
            lines.append(" · ".join(filter(None, [label, ref, document["status"]])))
        if len(documents) > 12:
            lines.append(f"Open the order ticket to see the remaining {len(documents) - 12}.")
    else:
        lines.append("No documents are linked to this order.")
    if brief["review_items"]:
        lines.extend(["", "For office review", *brief["review_items"]])
    return "\n".join(lines)
