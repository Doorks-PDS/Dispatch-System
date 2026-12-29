"""Office-only, read-only previews of the amounts on saved PDS documents."""

from decimal import Decimal, InvalidOperation
import json
from math import isfinite

from app.services.documents_store import document_amounts
from app.services.pds_roles import can_view_prices


def _text(value):
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return ""
    return " ".join(str(value).split())


def _first(row, *names):
    return next((row[k] for k in names if row.get(k) not in ("", None)), None)


def _line(row, *, purchase=False):
    code = _text(
        _first(row, "item", "code", "part_number", "sku", "item_type") if purchase else row.get("code")
    )
    label = _text(row.get("description")) or code
    kind = _text(row.get("kind") or row.get("item_type")).casefold()
    if kind in ("labor", "labour") or code.upper() in ("LABOR", "CREW"):
        kind = "labor"
    elif kind in ("trip", "fuel", "fee", "service") or code.upper() in ("TRIP", "FUEL", "FREIGHT"):
        kind = "service"
    elif kind in ("part", "parts") or row.get("catalog_part_id") or row.get("part_id") or (purchase and code):
        kind = "part"
    else:
        kind = "other"
    return dict(
        label=label,
        code=code,
        qty="",
        unit=_text(_first(row, "unit", "uom")),
        rate=None,
        amount=None,
        kind=kind,
    )


def _number(value):
    """Reject absent or invalid inputs instead of coercing them to free work."""
    if isinstance(value, bool):
        return None
    try:
        n = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return n if isfinite(n) else None


def document(doc):
    # Keep all intermediate precision, taxable flags and final rounding identical
    # to DocumentsStore._write_pdf, including credits and materials deposits.
    result = dict(source="unavailable", total=None, subtotal=None, tax=None, lines=[])
    items = doc.get("items")
    if doc.get("_read_only_pdf_fallback") or not isinstance(items, list) or not items:
        return result
    priced = []
    for item in items:
        if not isinstance(item, dict):
            continue
        line = _line(item)
        result["lines"].append(line)
        qty, rate = _number(item.get("qty")), _number(item.get("rate"))
        if qty is not None:
            line["qty"] = f"{qty:g}"
        if rate is not None:
            line["rate"] = f"{rate:.2f}"
        if not qty or rate is None or not isfinite(qty * rate):
            continue
        line["amount"] = f"{qty * rate:.2f}"
        priced.append(dict(total=qty * rate, taxable=bool(item.get("taxable", True))))
    tax_rate = _number(doc.get("tax_rate"))
    if len(priced) != len(items) or tax_rate is None or not 0 <= tax_rate <= 100:
        return result
    if doc.get("tax_exemption") and (tax_rate or doc["tax_exemption"] not in ("tribal", "government")):
        return result
    subtotal, _, tax, total = document_amounts(priced, tax_rate)
    if isfinite(total) and isfinite(subtotal) and isfinite(tax):
        result.update(source="saved", subtotal=f"{subtotal:.2f}", tax=f"{tax:.2f}", total=f"{total:.2f}")
    return result


def _decimal(raw):
    try:
        value = Decimal(_text(raw))
    except InvalidOperation:
        return None
    if value.is_finite() and -20 <= value.adjusted() <= 20:
        return value
    return None


def _money(value):
    if value is None:
        return None
    return f"{value:.2f}"


def _po_lines(row):
    raw = row.get("line_items")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw) if raw.strip() else []
        except (ValueError, RecursionError):
            return []
    if raw:
        return raw if isinstance(raw, list) else []
    # Older purchase orders store one line directly on the order.
    if any(_text(row.get(k)) for k in ("description", "item", "item_type", "part_number", "sku")):
        return [row]
    return []


def purchase_order(order):
    # The local PO PDF prints the saved total. Only use a linked QuickBooks
    # snapshot as a separate, labelled source, never add its lines to a local PO.
    total = _decimal(_first(order, "total", "amount"))
    desktop = order.get("desktop_order")
    linked = isinstance(desktop, dict) and not order.get("desktop_order_missing")
    desktop_total = _decimal(desktop.get("total")) if linked else None
    use_desktop = total is None and desktop_total is not None and not order.get("quickbooks_revision_changed")
    if use_desktop:
        total = desktop_total
        raw = desktop.get("lines")
        rows = raw if isinstance(raw, list) else []
    else:
        rows = _po_lines(order)
    lines, prices = [], []
    for item in rows:
        if not isinstance(item, dict):
            continue
        line = _line(item, purchase=True)
        qty = _decimal(_first(item, "quantity", "qty"))
        rate = _decimal(_first(item, "unit_cost", "rate", "unit_price"))
        amount = _decimal(item.get("amount")) if use_desktop else None
        if amount is None and qty and rate is not None:
            amount = qty * rate
        if amount is not None:
            prices.append(amount)
        line.update(qty=format(qty, "f") if qty is not None else "", rate=_money(rate), amount=_money(amount))
        lines.append(line)
    # Native QuickBooks lines can contain freight, tax and group rollups.
    subtotal = sum(prices) if not use_desktop and prices and len(prices) == len(rows) else None
    return dict(
        source="quickbooks" if use_desktop else "saved" if total is not None else "unavailable",
        total=_money(total),
        subtotal=_money(subtotal),
        lines=lines,
        desktop_total=_money(desktop_total),
        tax=None if use_desktop else _money(_decimal(order.get("tax"))),
        shipping=None if use_desktop else _money(_decimal(order.get("shipping"))),
    )


def previews(request, items, *, purchases=False):
    if (
        not getattr(request.state, "auth_user", None)
        or not can_view_prices(request)
        or request.session.get("active_platform") != "pds"
    ):
        return items
    result = []
    for item in items:
        if (item.get("platform") or item.get("workspace") or "pds") == "pds" and (
            purchases or item.get("type") in ("invoice", "estimate")
        ):
            summary = purchase_order(item) if purchases else document(item)
            item = dict(item, hub_summary=summary)
        result.append(item)
    return result
