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


def personal(item, category=None):
    """Whole personal receipts take precedence over any prefilled line categories."""
    def private(value):
        label = ''.join(ch for ch in str(value or '').casefold() if ch.isalnum())
        return label in ('personal','nonbusiness','personalnonbusiness')
    return (item.get('expense_scope') == 'personal' or private(item.get('category'))
            or private(category))


def distinct(a, b):
    """Two different printed card endings or receipt numbers distinguish equal charges."""
    for field in ('card_last4', 'receipt_number'):
        left, right = (str(row.get(field) or '').strip().casefold() for row in (a,b))
        if left and right and left != right:
            return True
    return False


def matchable(charge, receipt):
    if (personal(receipt) or personal(charge) or charge.get("exclude_from_expenses") or charge.get("direction_unknown") or
            str(charge.get("currency") or "USD").upper() != "USD" or receipt.get("deleted_at") or
            receipt.get("document_type", "Receipt") != "Receipt" or
            charge.get("category") in {"Card Payment / Transfer", "Refund / Credit", "Personal / Nonbusiness"}):
        return False
    try:
        amount = cents(charge.get("amount"))
        delta = (date.fromisoformat(charge["date"]) - date.fromisoformat(receipt["date"])).days
        return (amount > 0 and amount == cents(receipt.get("amount")) and abs(delta) <= 5 and
                not distinct(charge, receipt))
    except (HTTPException, KeyError, TypeError, ValueError):
        return False


def links(statements):
    for statement in statements:
        if not statement.get("deleted_at"):
            for index, charge in enumerate(statement.get("transactions") or []):
                if charge.get("matched_receipt_id"):
                    yield statement, index, charge


def link_exact_receipts(statements, receipts):
    """Pair only one-to-one matches across all open statements, preserving manual decisions."""
    from collections import defaultdict
    from app.services.statement_review import merchant
    def clean(value):
        return " ".join(str(value or "").casefold().split())
    linked = {row["matched_receipt_id"] for _, _, row in links(statements)}
    by_amount = defaultdict(list)
    for receipt in receipts:
        if receipt.get("id") and receipt["id"] not in linked and not receipt.get("deleted_at"):
            try:
                by_amount[cents(receipt.get("amount"))].append(receipt)
            except HTTPException:
                continue
    matches, claimants = [], defaultdict(int)
    for statement in statements:
        if statement.get("deleted_at"):
            continue
        for charge in statement.get("transactions") or []:
            if charge.get("expense_scope") == "personal" or charge.get("matched_receipt_id") or charge.get("receipt_link_suppressed") or charge.get("po_number"):
                continue
            try:
                candidates = by_amount.get(cents(charge.get("amount")), [])
            except HTTPException:
                continue
            exact = []
            for receipt in candidates:
                if not matchable(charge, receipt):
                    continue
                number, other = clean(charge.get("receipt_number")), clean(receipt.get("receipt_number"))
                vendor = merchant(charge.get("vendor"))
                if not vendor or vendor != merchant(receipt.get("vendor")) or (number and other and number != other):
                    continue
                card = clean(charge.get("card_last4"))
                if (number and number == other) or (len(card)==4 and card == clean(receipt.get("card_last4"))):
                    exact.append(receipt["id"])
            for ident in exact:
                claimants[ident] += 1
            if len(exact) == 1:
                matches.append((charge, exact[0]))
    count = 0
    for charge, ident in matches:
        if claimants[ident] == 1:
            charge["matched_receipt_id"] = ident
            count += 1
    return count
