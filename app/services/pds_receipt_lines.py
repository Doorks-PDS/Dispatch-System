"""Receipt item allocations and statement matching, using the original paid total."""
import json
from datetime import date
from decimal import Decimal, InvalidOperation
from fastapi import HTTPException


def cents(value):
    try:
        n = Decimal(str(value))
        if not n.is_finite() or abs(n) > 100000000 or n != n.quantize(Decimal(".01")):
            raise ValueError()
        return int(n * 100)
    except (InvalidOperation, ValueError, TypeError):
        raise HTTPException(400, "Enter a valid amount in dollars and cents.")


def lines(value, total=None):
    if isinstance(value, str):
        try:
            value = json.loads(value or "[]")
        except ValueError:
            raise HTTPException(400, "Invalid receipt items.")
    if not isinstance(value, list) or len(value) > 250:
        raise HTTPException(400, "Use up to 250 receipt items.")
    result = []
    subtotal = 0
    for row in value:
        if not isinstance(row, dict) or not str(row.get("description") or "").strip():
            raise HTTPException(400, "Give each receipt item a description.")
        amount = cents(row.get("amount"))
        subtotal += amount
        result.append({"description": str(row["description"]).strip()[:300], "amount": amount / 100,
                       "category": str(row.get("category") or "").strip()[:100]})
    if total is not None and subtotal > cents(total):
        raise HTTPException(400, "Receipt items exceed the amount paid. Check discounts and duplicated totals.")
    return result


def matchable(charge, receipt):
    if (charge.get("exclude_from_expenses") or receipt.get("deleted_at") or
            receipt.get("document_type", "Receipt") != "Receipt" or
            charge.get("category") in {"Card Payment / Transfer", "Refund / Credit", "Personal / Nonbusiness"}):
        return False
    try:
        amount = cents(charge.get("amount"))
        delta = (date.fromisoformat(charge["date"]) - date.fromisoformat(receipt["date"])).days
        return (amount > 0 and amount == cents(receipt.get("amount")) and abs(delta) <= 5 and
                not (charge.get("card_last4") and receipt.get("card_last4") and
                     charge["card_last4"] != receipt["card_last4"]))
    except (HTTPException, KeyError, TypeError, ValueError):
        return False


def links(statements):
    for statement in statements:
        if not statement.get("deleted_at"):
            for index, charge in enumerate(statement.get("transactions") or []):
                if charge.get("matched_receipt_id"):
                    yield statement, index, charge
