"""Office-only invoice summaries. Amounts use the customer PDF calculation."""
from math import isfinite

from app.services import pds_tax_cities
from app.services.documents_store import document_amounts
from app.services.invoice_terms import due_date


def numeric(value):
    if isinstance(value, bool):
        return None
    try:
        value = float(value)
    except (OverflowError, TypeError, ValueError):
        return None
    return value if isfinite(value) and value >= 0 else None


def summary(editor, site=""):
    city = pds_tax_cities.city_for(editor.get("service_address") or site)
    rate = numeric(editor.get("tax_rate"))
    exemption = editor.get("tax_exemption", "")
    if exemption not in ("", "tribal", "government") or (exemption and rate):
        exemption = ""
        rate = None
    if rate is not None and rate > 100:
        rate = None
    terms = str(editor.get("terms") or "").strip()
    result = dict(city="" if city == pds_tax_cities.REVIEW else city, terms=terms,
                  due_date=due_date(terms, editor.get("date")), tax_rate=rate,
                  exemption=exemption, amount=None, tax=None)
    if rate is None or not editor.get("items"):
        return result
    lines = []
    for item in editor["items"]:
        if not isinstance(item, dict):
            return result
        qty, price = numeric(item.get("qty")), numeric(item.get("rate"))
        if not qty or price is None:
            return result
        lines.append(dict(total=qty*price, taxable=bool(item.get("taxable", True))))
    _, _, tax, total = document_amounts(lines, rate)
    if isfinite(total):
        result.update(amount=f"{total:.2f}", tax=f"{tax:.2f}")
    return result


def can_verify_lines(issues, editor):
    """Only accept confirmations for exact lines visible on this card.

    Unknown work, notes-only parts, bulk supplies and conflicting labor all need the editor.
    """
    if not issues:
        return False
    for issue in issues:
        if issue.startswith("Confirm reported part and quantity · "):
            code = issue.split(" · ", 1)[1]
            matches = [item for item in editor["items"] if item.get("code") == code and
                       item.get("kind") == "part" and item.get("catalog_part_id")]
            if len(matches) != 1 or not numeric(matches[0].get("rate")):
                return False
        elif issue.startswith("Confirm one $25 miscellaneous parts charge for the small supplies. · "):
            matches = [item for item in editor["items"] if item.get("code") == "MISC"]
            if len(matches) != 1 or numeric(matches[0].get("qty")) != 1 or numeric(matches[0].get("rate")) != 25:
                return False
        else:
            return False
    return True
