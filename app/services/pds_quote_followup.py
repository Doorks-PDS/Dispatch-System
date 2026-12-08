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


def pending_documents(job):
    """Only an explicitly requested estimate or invoice belongs in its queue."""
    status = str(job.get("status") or "").strip().casefold().replace(" / ", "/")
    chosen = chosen_document(job)
    if chosen:
        return (chosen,)
    if status == "to be quoted" and not job.get("sent_quote_number"):
        return ("estimate",)
    if status == "to be invoiced" and not job.get("invoice_number"):
        return ("invoice",)
    return ()


def can_prepare_invoice(job):
    """An office-initiated invoice can use a completed visit without creating a billing to-do."""
    return bool(job and ("invoice" in pending_documents(job) or (
        job.get("status") in {"Complete", "Complete/Quote", "Done"} and not job.get("invoice_number"))))
