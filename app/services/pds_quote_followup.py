"""PDS document obligations and field recommendation text."""
from datetime import datetime, timezone
import re

_EMPTY = re.compile(
    r"(?:n[0o9]ne(?: required| needed)?|n\s*/?\s*a|no|nothing(?: else)?|"
    r"no (?:additional |further )?(?:work|repairs?|recommendations?)(?: required| needed| recommended)?|"
    r"not applicable)(?: at this time| at present| for now)?[. !]*", re.I)


def has_scope(text):
    return bool(text and text not in ('-', '—') and not _EMPTY.fullmatch(text))


def _instant(value):
    try:
        time = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return time if time.tzinfo else time.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def combined_cycle(job, at=None):
    """Identify one continuous Complete/Quote period, optionally at document creation."""
    history = job.get("status_history") or []
    if not isinstance(history, list):
        return ""
    status = job.get("status")
    instant = _instant(at) if at is not None else None
    if at is not None and not instant:
        return ""
    for change in reversed(history):
        if not isinstance(change, dict) or change.get("to") != status:
            return ""
        entered = _instant(change.get("changed_at"))
        if not entered:
            return ""
        if instant is None or instant >= entered:
            return entered.isoformat() if status == "Complete/Quote" else ""
        status = change.get("from")
    created = _instant(job.get("created_at"))
    return created.isoformat() if status == "Complete/Quote" and created and (not instant or instant >= created) else ""


def chosen_document(job):
    history = job.get("status_history") or []
    last = history[-1] if isinstance(history, list) and history and isinstance(history[-1], dict) else {}
    if last.get("from") == "Complete/Quote" and last.get("to") == job.get("status") and last.get("document_email_id"):
        return {"Quote":"estimate", "Complete":"invoice"}.get(job["status"])
    return None


def invoice_owner(job):
    return job.get("invoice_assigned_to") or job.get("invoice_assignee") or job.get("office_assigned_to") or ""


def review_documents(job, *, saved_invoice=False, open_estimates=False):
    """Documents the office can review for the ticket in its current status."""
    status = str(job.get("status") or "").strip().casefold().replace(" / ", "/")
    chosen = chosen_document(job)
    if chosen:
        return (chosen,)
    kinds = []
    if status in {"quote", "complete/quote", "to be quoted"} and (not job.get("sent_quote_number") or open_estimates):
        kinds.append("estimate")
    if status in {"complete", "complete/quote", "to be invoiced"} and job.get("kind") != "sales_lead":
        if saved_invoice or not (job.get("invoice_number") or job.get("invoice_no")):
            kinds.append("invoice")
    return tuple(kinds)


def pending_documents(job):
    """A named assignment or an accepted handoff is an actual to-do."""
    review = review_documents(job)
    status = str(job.get("status") or "").strip().casefold()
    if chosen_document(job) or status in {"to be quoted", "to be invoiced"}:
        return review
    return tuple(kind for kind in review if
                 (job.get("quote_assigned_to") if kind == "estimate" else invoice_owner(job)))


def can_prepare_invoice(job):
    """An office-initiated invoice can use a completed visit without creating a billing to-do."""
    return bool(job and ("invoice" in pending_documents(job) or (
        job.get("status") in {"Complete", "Complete/Quote", "Done"} and not job.get("invoice_number"))))
