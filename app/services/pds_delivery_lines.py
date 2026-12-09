"""PO receipt allocations. The receipt journal is also the source for warehouse additions."""
import hashlib
import json
import re
from collections import Counter
from decimal import Decimal
from fastapi import HTTPException


def view(order, events):
    raw = order.get("line_items") or []
    raw = json.loads(raw) if isinstance(raw, str) else raw
    counts = Counter()
    rows = {}
    for line in raw:
        sku = str(line.get("item") or "").strip()
        description = str(line.get("description") or "").strip()
        part = str(line.get("part_id") or "")
        identity = json.dumps([part, sku, description], ensure_ascii=False)
        counts[identity] += 1
        key = hashlib.sha256(f"{identity}:{counts[identity]}".encode()).hexdigest()[:32]
        rows[key] = dict(key=key, sku=sku, description=description, part_id=part,
                         ordered=float(line["quantity"]), received=0, backorder=False)
    legacy = 0
    for event in (line for entry in events if str(entry["po_id"]) == str(order["id"])
                  for line in entry.get("allocated_lines") or [entry]):
        row = rows.get(event.get("line_key"))
        if row is None:
            legacy += float(event["quantity"])
        else:
            row["received"] += float(event["quantity"])
            row["backorder"] = event.get("backorder", False)
    for row in rows.values():
        row["remaining"] = max(0, round(row["ordered"] - row["received"], 4))
    return list(rows.values()), round(legacy, 4)


def stock_catalog(request):
    from app.routers import data
    return {str(p["id"]): p for p in data._read_parts_catalog(data._parts_path(request)).get("items", [])
            if p.get("id") and not p.get("catalog_archived") and p.get("item_type") != "service"}


def number_index(catalog):
    index = {}
    for ident, part in catalog.items():
        key = normalized_number(part.get("part_number"))
        if key:
            index[key] = ident if key not in index else None
    return index


def normalized_number(value):
    return re.sub(r"[^a-z0-9]", "", str(value or "").lower())


def resolve_part(row, catalog, index):
    if row.get("part_id") in catalog:
        return row["part_id"]
    return index.get(normalized_number(row.get("sku"))) or ""


def allocations(po, events, payload, catalog):
    rows, legacy = view(po, events)
    index = number_index(catalog)
    available = {r["key"]: r for r in rows}
    result = []
    for line in payload.lines:
        row = available.pop(line.key, None)
        if row is None or line.quantity > row["remaining"]:
            raise HTTPException(409, "PO lines or quantities changed. Reopen the delivery.")
        if not line.quantity and not line.backorder:
            continue
        ident = line.catalog_id or resolve_part(row, catalog, index)
        part = catalog.get(ident)
        stock = line.stock
        if stock and (not part or part.get("catalog_archived") or part.get("item_type") == "service" or line.quantity != int(line.quantity)):
            raise HTTPException(409, "Warehouse receipts need a linked active catalog part and a whole quantity.")
        result.append(dict(line_key=row["key"], sku=row["sku"], description=row["description"],
                           part_id=ident, quantity=line.quantity, warehouse=stock and line.quantity>0,
                           to_inventory=stock and line.quantity>0, backorder=line.backorder and line.quantity<row["remaining"]))
    total = sum(Decimal(str(x["quantity"])) for x in result)
    remaining = sum(Decimal(str(r["remaining"])) for r in rows) - Decimal(str(legacy))
    if not result or total > remaining:
        raise HTTPException(409, "Check this shipment against the PO outstanding quantity.")
    return result
