"""Reviewable fields for estimates, invoices and purchase orders uploaded as originals."""
import re
from decimal import Decimal

KINDS = {"estimate", "invoice", "purchase_order"}
LABELS = {
    "total": r"(?:(?:grand|document|estimate|invoice|purchase order|order|proposal)\s+)?total(?: amount)?",
    "cost": r"(?:our|internal|direct|estimated|total) cost",
    "subtotal": r"sub\s*total",
    "tax": r"(?:sales )?tax",
    "freight": r"(?:freight|shipping)(?: charges?)?",
}
PROMPT = (", total (final document price including tax and freight, even if already paid), "
          "cost (only an explicitly identified internal or direct cost), subtotal, tax, freight, "
          "currency (printed currency code), customer, scope (one brief factual summary). "
          "Never substitute balance due, unit price, customer price or a deposit for total or internal cost")


def money(value):
    raw = str(value if value is not None else "").strip().replace("$", "").replace(",", "")
    if not re.fullmatch(r"-?\d{1,13}(?:\.\d{1,2})?", raw):
        return ""
    return format(Decimal(raw), ".2f")


def clean(fields):
    result = {key: money(fields.get(key)) for key in LABELS}
    result.update({key: str(fields.get(key) or "").strip()[:350] for key in ("customer", "scope")})
    currency = str(fields.get("currency") or "").strip().upper()
    result["currency"] = currency if re.fullmatch("[A-Z]{3}", currency) else ""
    return {key: value for key, value in result.items() if value}


def from_text(text, kind):
    values = {}
    for key, label in LABELS.items():
        matches = re.findall(r"^\s*" + label + r"[ \t]*[:=]?[ \t]*\$?[ \t]*(-?[\d,]+(?:\.\d{1,2})?)[ \t]*(?:USD)?[ \t]*$", text, re.I | re.M)
        if len(set(matches)) == 1:
            values[key] = matches[0]
    for key in ("customer", "scope"):
        match = re.search(r"^[ \t]*" + key + r"[ \t]*:[ \t]*(.+)$", text, re.I | re.M)
        if match:
            values[key] = match[1]
    result = clean(values)
    label = {"estimate": "estimate|proposal|quote", "invoice": "invoice", "purchase_order": "purchase order|p\\.?o\\.?"}[kind]
    number = re.search(r"\b(?:" + label + r")[ \t]*(?:number|no\.?|#)?[ \t]*[:#]?[ \t]*((?=[\w-]*\d)[\w-]+)", text, re.I)
    if number:
        result["document_number"] = number[1]
    return result
