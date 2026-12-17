"""Verified inputs for a PDS purchase-order review draft.

These helpers read existing PDS jobs, suppliers and catalog records. They never
allocate a PO number, save a purchase order, contact a vendor, or alter stock.
Unknown purchase costs remain unknown instead of becoming a zero-dollar order.
"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from decimal import Decimal, InvalidOperation
from pathlib import Path

from fastapi import HTTPException
from app.services.pds_roles import can_view_prices


MISC_DESCRIPTION = "fasteners, lubricant, shims, etc."
DETAIL_FIELDS = frozenset(("supplier_id", "scope", "notes", "parts", "line_items", "selections", "tax", "shipping"))
LINE_FIELDS = frozenset(("part_id", "item", "part_number", "description", "quantity", "unit_cost"))
_MISC = re.compile(r"\bmisc(?:ellaneous)?[.\s]+(?:parts?|materials?|supplies)\b", re.I)
_NUMBER = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
_WORDS = {"one": "1", "two": "2", "three": "3", "four": "4", "five": "5",
          "six": "6", "seven": "7", "eight": "8", "nine": "9", "ten": "10"}


def _guard(request):
    if not getattr(request.state, "auth_user", None):
        raise HTTPException(401, "Sign in to use Moses")
    if (request.session.get("active_platform") != "pds" or not can_view_prices(request) or
            getattr(request.state, "auth_role", None) != "office_admin"):
        raise HTTPException(403, "Active PDS office-admin access required")


def _text(value, limit, field):
    if value is None:
        return ""
    if not isinstance(value, str) or len(value) > limit:
        raise HTTPException(422, "Invalid " + field)
    return value.strip()


def _normal(value):
    value = unicodedata.normalize("NFKD", str(value or "")).casefold()
    return " ".join(re.sub(r"[^\w]+", " ", "".join(c for c in value if not unicodedata.combining(c))).split())


def _name_key(value):
    words = _normal(value).split()
    if words[:1] == ["the"]:
        words = words[1:]
    while words and words[-1] in ("llc", "inc", "incorporated", "corp", "corporation", "ltd", "co", "company"):
        words.pop()
    return " ".join(words)


def _fingerprint(value):
    try:
        raw = json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    except (ValueError, TypeError) as exc:
        raise HTTPException(503, "A saved source record needs review") from exc
    return hashlib.sha256(raw.encode()).hexdigest()


def _suppliers(request):
    # snapshot() does not create the supplier directory or seed missing records.
    from app.services.pds_supplier_archive import snapshot, is_archived
    document, _ = snapshot(request)
    return [r for r in document["items"] if not is_archived(r)
            and not r.get("deactivated_at") and r.get("active") is not False
            and r.get("is_active") is not False]


def search_suppliers(request, query: str) -> dict:
    """Return bounded saved supplier choices; never choose or create a supplier."""
    _guard(request)
    query = _text(query, 120, "supplier search")
    needle = _name_key(query)
    if not needle:
        raise HTTPException(422, "Enter a supplier name")
    terms = needle.split()
    matches = []
    for row in _suppliers(request):
        ident = str(row.get("id") or "").strip()
        name = str(row.get("name") or "").strip()
        if not ident or not name:
            continue
        key = _name_key(name)
        if all(term in key for term in terms):
            matches.append({"id": ident[:160], "name": name[:250],
                            "address": str(row.get("address") or "")[:500], "exact_name_match": key == needle})
    matches.sort(key=lambda row: (not row["exact_name_match"], row["name"].casefold(), row["id"]))
    return {"workspace": "pds", "read_only": True, "matching_count": len(matches),
            "matches": matches[:12], "truncated": len(matches) > 12,
            "note": "Select one exact saved supplier ID. No supplier or purchase order was created."}


def _number(value, field, *, positive=False):
    if value is None or value == "":
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float, str, Decimal)):
        raise HTTPException(422, "Invalid " + field)
    try:
        result = Decimal(str(value).replace(",", ""))
        if not result.is_finite() or result < 0 or (positive and result == 0) or result > Decimal("10000000"):
            raise ValueError()
        if result.as_tuple().exponent < (-3 if positive else -2):
            raise ValueError()
    except (ValueError, InvalidOperation):
        raise HTTPException(422, "Enter a valid " + field)
    return result


def _inputs(request):
    values = getattr(request.state, "moses_user_inputs", [])
    if isinstance(values, str):
        values = [values]
    if not isinstance(values, list):
        return []
    return [value[:12000] for value in values[-12:] if isinstance(value, str)]


def _confirmed_number(request, requested, field, anchors=(), *, single_line=True, other_anchors=(), human_value=None):
    """Accept model-supplied numbers only when an explicit user statement supports them.

    Tool results and assistant messages are not evidence. A part number or job
    number cannot be reused as quantity. Multiple conflicting values in one
    statement stay unresolved; a later explicit user correction takes priority.
    """
    expected = _number(requested, field, positive=field == "quantity")
    if expected is None:
        return None
    # Only the authenticated HTTP form adapter sets this evidence. It is never
    # copied from model arguments, and callers bind it to the exact input line.
    if human_value is not None and _number(human_value, field, positive=field == "quantity") == expected:
        return expected
    anchors = [a for a in (_normal(a) for a in anchors) if a]
    other_anchors = [a for a in (_normal(a) for a in other_anchors) if a and a not in anchors]
    for raw in reversed(_inputs(request)):
        text = raw.casefold()
        for word, digit in _WORDS.items():
            text = re.sub(r"\b" + word + r"\b", digit, text)
        clauses = re.split(r"[;\n]", text)
        found = []
        for clause in clauses:
            normalized = _normal(clause)
            if not single_line and not any(anchor in normalized for anchor in anchors):
                continue
            if not single_line and any(anchor in normalized for anchor in other_anchors):
                # A sentence mixing several item names and one amount does not
                # establish how the amount is distributed between the items.
                continue
            if field == "quantity":
                if single_line:
                    revised = re.fullmatch(r"(?:(?:actually|please)[, ]+)?make (?:it|that) (" + _NUMBER + r") (?:units?|pieces?)[.!? ]*",clause.strip(),re.I)
                    if revised:
                        found.append(float(revised[1]))
                patterns = [r"\b(?:qty|quantity)\s*(?:is\s*|of\s*|to\s*|[:=]\s*)?(" + _NUMBER + r")\b"]
                # Exact SKU/item text after a count, e.g. "2 x MLRK1-AR".
                for anchor in anchors:
                    label = r"[\s\W]*".join(re.escape(word) for word in anchor.split())
                    patterns.append(r"(?<![\w.$])(" + _NUMBER + r")\s*(?:x\s*)?" + label + r"\b")
            elif field == "unit cost":
                patterns = [r"\b(?:unit\s+(?:cost|price)|rate|cost|price)\s*(?:is\s*|of\s*|to\s*|[:=]\s*)?\$?\s*(" + _NUMBER + r")\b",
                            r"\$(" + _NUMBER + r")\s*(?:each|ea\b|per\s+(?:unit|item)|a\s+piece)",
                            r"\bat\s+\$(" + _NUMBER + r")\b"]
            else:
                label = r"(?:shipping|freight)" if field == "shipping" else "tax"
                patterns = [r"\b" + label + r"\s*(?:is\s*|of\s*|[:=]\s*)?\$?\s*(" + _NUMBER + r")(?![\d.]|\s*%)"]
            for pattern in patterns:
                for match in re.finditer(pattern, clause):
                    try:
                        found.append(Decimal(match.group(1).replace(",", "")))
                    except InvalidOperation:
                        continue
        if found:
            return expected if set(found) == {expected} else None
    return None


def _verified_job(request, job):
    if not isinstance(job, dict):
        raise HTTPException(422, "Select a saved PDS job")
    ident = _text(job.get("id"), 160, "job ID")
    if not ident:
        raise HTTPException(422, "Select a saved PDS job")
    store = getattr(request.app.state, "calendar_store", None)
    if store is None:
        raise HTTPException(503, "PDS job records are unavailable")
    try:
        path = getattr(store, "path", None)
        if path is not None:
            saved = json.loads(Path(path).read_text(encoding="utf-8"))
            rows = saved.get("jobs") if isinstance(saved, dict) else None
        else:
            rows = store.list_jobs()
    except (OSError, ValueError, TypeError, UnicodeError) as exc:
        raise HTTPException(503, "PDS jobs could not be verified") from exc
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise HTTPException(503, "PDS job records need review")
    matches = [row for row in rows if isinstance(row, dict) and str(row.get("id") or "") == ident]
    if len(matches) != 1:
        raise HTTPException(409, "Select one exact saved PDS job")
    return matches[0]


def _catalog_cost(part, supplier):
    # Supplier purchase costs only; never fall back to price/customer_price/MSRP.
    sid = str(part.get("supplier_id") or part.get("vendor_id") or "").strip()
    name = str(part.get("supplier") or part.get("vendor") or "").strip()
    if sid and sid != str(supplier.get("id") or ""):
        return None, "Catalog price belongs to another supplier"
    if not sid and name and _name_key(name) != _name_key(supplier.get("name")):
        return None, "Catalog price belongs to another supplier"
    for key in ("supplier_cost", "supplier_rate", "supplier_price", "Cost", "cost"):
        value = part.get(key)
        if value in (None, ""):
            continue
        try:
            result = _number(value, "catalog supplier cost")
        except HTTPException:
            return None, "Catalog supplier cost requires review"
        return result, "saved_catalog:" + key
    return None, "Supplier cost is not saved"


def build_purchase_order(request, job: dict, details: dict) -> dict:
    _guard(request)
    return _build_order(request, job, details, for_stock=False)


def build_stock_order(request, details: dict) -> dict:
    _guard(request)
    return _build_order(request, None, details, for_stock=True)


def _build_order(request, job, details, *, for_stock):
    """Build an unnumbered editable PO draft from verified PDS sources."""
    if not isinstance(details, dict) or set(details) - DETAIL_FIELDS:
        raise HTTPException(422, "Unsupported purchase-order draft field")
    job = {} if for_stock else _verified_job(request, job)
    supplier_id = _text(details.get("supplier_id"), 160, "supplier ID")
    supplier = None
    if supplier_id:
        found = [row for row in _suppliers(request) if str(row.get("id") or "") == supplier_id]
        if len(found) != 1:
            raise HTTPException(409, "Select one active saved supplier")
        supplier = found[0]
        if not str(supplier.get("name") or "").strip():
            raise HTTPException(409, "Selected supplier has no saved name")
    scope = _text(details.get("scope"), 4000, "purchase scope")
    notes = _text(details.get("notes"), 4000, "purchase notes")
    provided = [key for key in ("parts", "line_items", "selections") if key in details]
    if len(provided) > 1:
        raise HTTPException(422, "Use one purchase-order line-items list")
    lines = details.get(provided[0], []) if provided else []
    if not isinstance(lines, list) or len(lines) > 24:
        raise HTTPException(422, "Use at most 24 purchase-order items")
    if not lines and _MISC.search(scope):
        lines = [{"item": "Miscellaneous parts", "description": MISC_DESCRIPTION}]
    human_details = getattr(request.state, "moses_document_human_details", {})
    human_details = human_details if isinstance(human_details, dict) else {}
    human_lines = human_details.get(provided[0], []) if provided else []
    human_lines = human_lines if isinstance(human_lines, list) else []
    missing = [] if supplier else ["Supplier"]
    editor_lines = []
    parts_sources = []
    seen = set()
    from app.services.moses_pds_document_sources_613 import _resolve_catalog_part, catalog_identity
    selected_anchors = []
    for line in lines:
        if not isinstance(line, dict):
            raise HTTPException(422, "Invalid purchase-order line")
        selected = _resolve_catalog_part(request, line["part_id"]) if line.get("part_id") else None
        selected_anchors.append(str(selected.get("part_number") or "") if selected else str(line.get("item") or line.get("part_number") or line.get("description") or ""))
    for index, line in enumerate(lines, 1):
        if not isinstance(line, dict) or set(line) - LINE_FIELDS:
            raise HTTPException(422, "Unsupported purchase-order line field")
        part_id = _text(line.get("part_id"), 200, "catalog part ID")
        item = _text(line.get("item") or line.get("part_number"), 150, "item")
        description = _text(line.get("description"), 1000, "description")
        source = {"line": index, "part_id": part_id}
        part = None
        if part_id:
            part = _resolve_catalog_part(request, part_id)
            part_id = catalog_identity(part)
            if part_id in seen:
                raise HTTPException(422, "Combine duplicate selected parts into one line")
            seen.add(part_id)
            item = str(part.get("part_number") or part.get("Item") or "")[:150]
            description = str(part.get("description") or part.get("Description") or "")[:1000]
            source.update(part_id=part_id, fingerprint=_fingerprint(part))
        miscellaneous = bool(_MISC.search(item) or (not part_id and _MISC.search(description)))
        if miscellaneous:
            item, description = "Miscellaneous parts", MISC_DESCRIPTION
        if not item and not description:
            raise HTTPException(422, "Describe each requested purchase item")
        if not part_id and not miscellaneous:
            # Free-text lines are useful drafts but do not claim catalog identity.
            source["identity"] = "user_description_unverified"
        human_line = human_lines[index - 1] if len(human_lines) >= index and human_lines[index - 1] == line else {}
        anchors = [item, description]
        others = [name for number, name in enumerate(selected_anchors, 1) if number != index]
        qty = _confirmed_number(request, line.get("quantity"), "quantity", anchors, single_line=len(lines) == 1, other_anchors=others, human_value=human_line.get("quantity"))
        cost = _confirmed_number(request, line.get("unit_cost"), "unit cost", anchors, single_line=len(lines) == 1, other_anchors=others, human_value=human_line.get("unit_cost"))
        source["quantity_source"] = ("human_form" if human_line else "user_statement") if qty is not None else "missing"
        source["cost_source"] = ("human_form" if human_line else "user_statement") if cost is not None else "missing"
        if cost is None and part and supplier and not miscellaneous:
            cost, source["cost_source"] = _catalog_cost(part, supplier)
        if qty is None:
            missing.append(f"Line {index} quantity")
        if cost is None:
            missing.append(f"Line {index} supplier cost")
        editor_lines.append({"item": item, "description": description, "quantity": float(qty) if qty is not None else None,
                             "rate": float(cost) if cost is not None else None, "unit": "",
                             **({"part_id": part_id} if part_id else {}),
                             "nonstock": miscellaneous or (part is not None and part.get("item_type") == "service")})
        parts_sources.append(source)
    if not editor_lines:
        missing.append("Purchase items and quantities")
    tax = _confirmed_number(request, details.get("tax"), "tax", human_value=human_details.get("tax"))
    shipping = _confirmed_number(request, details.get("shipping"), "shipping", human_value=human_details.get("shipping"))
    if tax is None:
        missing.append("Tax amount")
    if shipping is None:
        missing.append("Shipping or pickup charge")
    complete_amounts = bool(editor_lines) and all(line["quantity"] is not None and line["rate"] is not None for line in editor_lines)
    total = None
    if complete_amounts and tax is not None and shipping is not None:
        total = float((sum(Decimal(str(line["quantity"])) * Decimal(str(line["rate"])) for line in editor_lines)
                       + tax + shipping).quantize(Decimal("0.01")))
    editor = {"supplier_id": supplier_id, "vendor": str(supplier.get("name") or "") if supplier else "",
              "vendor_address": str(supplier.get("address") or "")[:2000] if supplier else "",
              "job_id": str(job.get("id") or ""), "work_order": str(job.get("job_number") or ""),
              "work_order_number": str(job.get("job_number") or ""), "customer": str(job.get("customer") or ""),
              "status": "Draft", "ship_to": "", "notes": notes or scope,
              "line_items": editor_lines, "description": "; ".join(line["description"] for line in editor_lines)[:3900],
              "item_type": editor_lines[0]["item"] if editor_lines else "", "total": total,
              "tax": float(tax) if tax is not None else None, "shipping": float(shipping) if shipping is not None else None}
    summary = "Purchase-order draft for " + (editor["vendor"] or "supplier to select")
    summary += " · Stock order" if for_stock else " · Job " + (editor["work_order_number"] or editor["job_id"])
    summary += ". " + ("Review missing details before saving." if missing else "Ready for office review.")
    return {"editor": editor, "summary": summary, "missing_fields": missing,
            "sources": {"job": None if for_stock else {"id": str(job.get("id") or ""), "fingerprint": _fingerprint(job)},
                        "supplier": {"id": supplier_id, "fingerprint": _fingerprint(supplier)} if supplier else None,
                        "parts": parts_sources}, "draft_only": True, "sent": False, "number_allocated": False}
