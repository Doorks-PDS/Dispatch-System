"""Count office review tasks without producing tickets or sending replies."""

# A single primary action per open thread. Plural labels double as filter names.
ACTIONS = {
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
    if (row.get('shipment_review') or {}).get('status')=='waiting':
        return ''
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
        if not action:
            continue
        personal = action in ("Draft replies", "Deliveries to verify")
        if key in seen and not personal:
            continue
        seen.add(key)
        if row.get("routing_pending") and row["state"] == "Review":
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
