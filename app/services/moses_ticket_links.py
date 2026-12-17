"""Build chat links from saved PDS records; the browser opens the normal ticket."""
import re

from fastapi import HTTPException
from app.services.moses_pds_office_613 import _read
from app.services.pds_job_visibility import visible_jobs


def remember(request, rows):
    known = getattr(request.state, "moses_ticket_candidates", None)
    if known is None:
        return
    for row in rows:
        if isinstance(row, dict) and row.get("id"):
            known[str(row["id"])] = {
                key: str(row.get(key) or "")[:240]
                for key in ("id", "job_number", "customer", "status", "date", "address", "description")
            }


def linked_tickets(request, answer):
    known = getattr(request.state, "moses_ticket_candidates", {})
    # Additional office responses may come from read-only summaries rather than
    # the job search tool. Only resolve explicit job references against the store.
    refs = set(re.findall(r"\b(?:job|ticket)\s*(?:no\.?|number)?\s*[#:]*\s*([\w-]*\d[\w-]*)\b", answer, re.I))
    refs.update(re.findall(r"(?<![\w-])(\d{4}-\d{2,4})(?![\w-])", answer))
    if refs:
        store = getattr(request.app.state, "calendar_store", None)
        if store and hasattr(store, "list_jobs"):
            try:
                path = getattr(store, "path", None)
                rows = _read(path, "jobs") if path is not None else store.list_jobs()
                if isinstance(rows, list):
                    remember(request, (r for r in rows if isinstance(r, dict) and str(r.get("job_number")) in refs))
            except (HTTPException, OSError, ValueError, TypeError):
                pass
    text = answer.casefold()
    chosen = []
    for row in known.values():
        number, customer = row["job_number"], row["customer"]
        if (len(known) == 1 or (number and re.search(r"(?<![\w-])" + re.escape(number.casefold()) + r"(?![\w-])", text))
                or (customer and customer.casefold() in text)):
            chosen.append(row)
    return visible_jobs(request,chosen[:25])
