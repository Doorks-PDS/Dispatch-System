"""Count office review tasks without producing tickets or sending replies."""

# A single primary action per open thread. Plural labels double as filter names.
ACTIONS = {
    "Flagged messages": "Flagged message",
    "Draft replies": "Draft reply",
    "Deliveries to verify": "Delivery to verify",
    "Estimate approvals": "Estimate approval",
    "Potential estimates": "Potential estimate",
    "Potential sales leads": "Potential sales lead",
    "Potential dispatches": "Potential dispatch",
    "Scheduling requests": "Scheduling request",
    "Replies to draft": "Reply to draft",
    "Customer questions": "Customer question",
    "Job updates": "Job update",
    "Purchase orders": "Purchase order",
    "Supplier bills": "Supplier bill",
    "Accounting items": "Accounting item",
    "Shipping updates": "Shipping update",
    "Documents": "Document",
    "Other messages": "Other message",
    "Possible spam messages": "Possible spam message",
}


def waiting_for_po(row):
    """An expected Web Connector refresh is not an office action."""
    return row.get('state') == 'Review' and row.get('inbox_folder') not in ('Reviewed', 'Trash') and (
        (row.get('shipment_review') or {}).get('status') == 'waiting' or
        (not row.get('shipment_review') and row.get('auto_intake') == 'waiting'))


def flag_reason(row):
    if (row.get('state') != 'Review' or row.get('inbox_folder') in ('Reviewed', 'Trash')
            or row.get('reply_status') in ('draft','needs_review') or waiting_for_po(row)):
        return ''
    if row.get('auto_reason'):
        return str(row['auto_reason'])[:220]
    if row.get('payment_confirmation'):
        return 'Verify the payment against the ledger before recording it.'
    if row.get('kind') in ('Financial statement','Supplier bill','Expense receipt') and row.get('warnings'):
        return 'Check the source document before filing.'
    return ''


def group(row):
    if row.get("inbox_folder") in ("Reviewed", "Trash") or row.get("state") in ("Denied", "Trash"):
        return ""
    if row.get("state") == "Resolved" and not row.get("inbox_folder"):
        return ""
    status = (row.get("my_reply") or {}).get("status")
    if status == "draft":
        return "Draft replies"
    if status == "needs_review":
        return "Deliveries to verify"
    if waiting_for_po(row):
        return ''
    if flag_reason(row):
        return 'Flagged messages'
    kind = (row.get("routing_pending") and row.get("suggested_kind")) or row["kind"]
    work = kind in ("Service request", "Estimate request")
    if row["state"] != "Review":
        if row["state"] == "Approved" and work and row.get("channel") != "Phone" and not row.get("reply_id"):
            return "Replies to draft"
        return "Other messages" if row.get("inbox_folder") == "Inbox" else ""
    if kind == "Spam":
        return "Possible spam messages"
    if row.get("reply_status") in ("draft", "needs_review"):
        return ""  # Another reviewer's draft.
    if row.get("reply_action") == "Review requested installation dates" or kind == "Schedule inquiry":
        return "Scheduling requests"
    if kind == "Estimate approval":
        return "Estimate approvals"
    if work and (row.get("job_id") or row.get("reply_id")):
        return "Job updates"
    if kind == "Estimate request":
        if row.get("estimate_review") == "site_visit" or row.get("channel") == "Phone":
            return "Potential sales leads"
        return "Potential estimates"
    if kind == "Service request":
        return {"Schedule": "Scheduling requests", "Parts on Order": "Shipping updates"}.get(
            row.get("suggested_work"), "Potential dispatches")
    if kind == "Large-scale bid" or row.get("suggested_work") == "Sales lead":
        return "Potential sales leads"
    if kind in ("Question", "Job status inquiry", "Service concern"):
        return "Customer questions"
    if kind in ("Customer purchase order", "Purchase order correspondence"):
        return "Purchase orders"
    if kind == "Supplier bill" and not row.get("bill_id"):
        return "Supplier bills"
    if kind in ("Financial statement", "Expense receipt", "Payment inquiry", "Invoice receipt confirmation", "Invoice correspondence"):
        return "Accounting items"
    if kind in ("Shipment", "Order confirmation", "Will-call pickup"):
        return "Shipping updates"
    if kind in ("Signed agreement", "Document request"):
        return "Documents"
    if kind in ("Work order correspondence", "Estimate correspondence"):
        return "Job updates"
    return "Other messages"


def summarize(rows):
    """Use newest-first inbox order. Personal drafts remain individually reviewable."""
    seen, counts, assignments = set(), {}, {}
    pending = 0
    for row in rows:
        key = row.get("thread_key") or row["id"]
        action = group(row)
        if not action or row["id"] in assignments:
            continue
        personal = action in ("Draft replies", "Deliveries to verify")
        # Several invoices from the same thread can each need a decision.
        # A newer conversation reply must never hide an older held document.
        flagged = action == 'Flagged messages'
        if key in seen and not personal and not flagged:
            continue
        if not flagged:
            seen.add(key)
        if not flagged and row.get("routing_pending") and row["state"] == "Review":
            pending += 1
        assignments[row["id"]] = action
        counts[action] = counts.get(action, 0) + 1
    actions = [{"name": name, "label": singular if counts[name] == 1 else name, "count": counts[name]}
               for name, singular in ACTIONS.items() if name in counts]
    phrases = [str(action["count"]) + " " + action["label"].lower() for action in actions]
    sentences = []
    if pending:
        sentences.append(f"You have {pending} new " + ("inquiry." if pending == 1 else "inquiries."))
    if phrases:
        if len(phrases) > 1:
            phrases[-1] = "and " + phrases[-1]
        sentences.append("Review " + (" " if len(phrases) == 2 else ", ").join(phrases) + ".")
    return {"pending": pending, "actions": actions, "assignments": assignments,
            "spoken": " ".join(sentences) or "You’re all caught up in Moses Center."}
