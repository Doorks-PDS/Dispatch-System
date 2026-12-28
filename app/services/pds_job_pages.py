"""Read-only indexes for the dispatch board and searchable job history."""
import threading
from collections import defaultdict
from functools import lru_cache
from heapq import merge

from app.services.pds_invoice_purpose import is_invoice_copy
from app.services import pds_service_history as history
from app.services.pds_job_visibility import visible_jobs
from app.services.pds_document_brief import recommendation_text
from app.services.pds_visit_slot import scheduled_visits
from app.services.pds_quote_followup import invoice_owner, pending_documents, review_documents

_lock = threading.RLock()
PAGE_SIZE = 100


def current_snapshot(request):
    calendar = request.app.state.calendar_store
    with _lock:
        signature = calendar.listing_revision()
        saved = getattr(request.app.state, "job_board_snapshot", None)
        if saved and saved[0] == signature:
            return saved
        rows = calendar.list_jobs()
        groups = defaultdict(list)
        for job in rows:
            groups[job.get("status", "")].append(job)
        # The store can migrate older jobs when reading. A concurrent writer must
        # invalidate this snapshot even if it finishes before the next request.
        saved = (signature, rows, dict(groups))
        request.app.state.job_board_snapshot = saved
        return saved


def calendar_days(request):
    """Index lightweight visit cards once per saved calendar revision."""
    with _lock:
        snapshot = current_snapshot(request)
        cache = getattr(request.app.state, "calendar_day_index", None)
        if cache and cache[0] is snapshot:
            return cache[1]
        days = defaultdict(list)
        fields = ("id", "visit_id", "customer", "kind", "job_number", "status", "address")
        for visit in scheduled_visits(snapshot[1], calendar_only=True):
            if visit.get("date"):
                days[visit["date"]].append({key: visit.get(key) or "" for key in fields})
        request.app.state.calendar_day_index = (snapshot, days)
        return days


def page_of(rows, page):
    total = len(rows)
    last = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(max(1, page), last)
    start = (page - 1) * PAGE_SIZE
    return rows[start:start + PAGE_SIZE], dict(page=page, pages=last, total=total, page_size=PAGE_SIZE)


def card(job, *, board=False):
    fields = ("id", "source", "status", "kind", "date", "date_display", "customer", "customer_name",
              "job_number", "lead_number", "address", "estimate_number", "estimate_no", "invoice_number",
              "invoice_no", "po_number", "po_no", "quote_assigned_to", "sent_quote_number", "qb_documents")
    item = {key: job[key] for key in fields if job.get(key)}
    if board:
        if job.get("status")=="Complete/Quote":
            item["invoice_assigned_to"]=invoice_owner(job)
        item["pending_documents"] = pending_documents(job)
        if job.get("status") in ("Complete", "Complete/Quote", "Done"):
            item["completion_forms"] = [
                {key: form[key] for key in ("technician_name", "time_onsite_hours", "door_type") if key in form}
                for form in job.get("completion_forms") or [] if isinstance(form, dict)]
    else:
        description = next((job[k] for k in ("description", "job_notes", "work_performed", "tech_notes")
                            if job.get(k)), "")
        if not description:
            description = next((f["tech_notes"] for f in reversed(job.get("completion_forms") or [])
                                if isinstance(f, dict) and f.get("tech_notes")), "")
        item["description"] = str(description)[:400]
    return item


def review_jobs(request, groups):
    """Read existing paperwork across all board pages without changing tickets or billing status."""
    from app.services import moses_pds_document_email as mail
    from app.services.pds_estimate_progress import pending as awaiting_estimates

    store = getattr(request.app.state, "documents_store", None)
    documents = store.list_indexed_documents() if hasattr(store, "list_indexed_documents") else []
    directory = getattr(request.app.state, "data_dir", None)
    receipts = mail._load(mail._file(request)) if directory else []
    receipts = [r for r in receipts if not is_invoice_copy(r.get('snapshot'))]
    delivered = {(s.get("job_id"), s.get("number")) for r in receipts
                 if r.get("state") == "sent" and (s := r.get("snapshot") or {}).get("kind") == "invoice"}
    # A receipt also settles a combined job when its calendar reference was never copied back.
    from app.services.pds_quote_followup import combined_cycle
    sent_in_cycle = defaultdict(set)
    for receipt in receipts:
        snap = receipt.get("snapshot") or {}
        if (receipt.get("state") == "sent" and snap.get("document_cycle") and snap.get("job_id")
                and snap.get("invoice_purpose") != "materials_deposit" and snap.get("workspace") in (None, "", "pds")):
            sent_in_cycle[snap["job_id"],snap["document_cycle"]].add(snap.get("kind"))
    saved = {(d.get("job_id"), d.get("number"), str(d.get("customer") or "").strip().casefold())
             for d in documents if d.get("type") == "invoice" and d.get("invoice_purpose") != "materials_deposit"
             and (d.get("job_id"), d.get("number")) not in delivered}
    keys = ("id", "job_number", "customer", "address", "date", "kind", "status", "quote_assigned_to",
            "estimate_number", "invoice_number", "parts_needed", "recommendations")
    rows = []
    for status in ("Quote", "To Be Quoted", "Complete/Quote", "Complete", "To Be Invoiced"):
        for job in groups.get(status, ()):
            if str(job.get("source") or "").upper().startswith("LEGACY"):
                continue
            number = job.get("invoice_number") or job.get("invoice_no")
            unsent = (job.get("id"), number, str(job.get("customer") or "").strip().casefold()) in saved
            more = (directory and job.get("sent_quote_number") and status in {"Quote", "Complete/Quote"}
                    and awaiting_estimates(request, job["id"]))
            kinds = review_documents(job, saved_invoice=unsent, open_estimates=bool(more))
            if status == "Complete/Quote":
                settled = sent_in_cycle.get((job.get("id"),combined_cycle(job)), set())
                if "estimate" in settled and awaiting_estimates(request,job["id"]):
                    settled = settled - {"estimate"}
                kinds = tuple(k for k in kinds if k not in settled)
            if kinds:
                notes = [job.get("recommendations")]
                for form in job.get("completion_forms") or []:
                    if isinstance(form, dict):
                        notes.extend([form.get("recommendations"), form.get("additional_recommendations")])
                findings = list(dict.fromkeys(note.strip() for note in notes if isinstance(note, str)
                                              and recommendation_text(note.strip()) not in ("", "None")))
                rows.append({**{k:job[k] for k in keys if k in job}, "invoice_assigned_to":invoice_owner(job),
                             "followup_recommendations":findings, "review_documents":kinds, "pending_documents":tuple(k for k in pending_documents(job) if k in kinds)})
    return visible_jobs(request, rows)


def board_page(request, status, page, include_assignments=False):
    _, _, groups = current_snapshot(request)
    counts = {key: len(group) for key, group in groups.items()}
    rows, info = page_of(groups.get(status, []), page)
    data = dict(**info, counts=counts, jobs=visible_jobs(request, [card(row, board=True) for row in rows]))
    if include_assignments:
        data["assignments"] = [job for job in review_jobs(request, groups)
                               if job.get("quote_assigned_to") or job.get("invoice_assigned_to")]
    return data


@lru_cache(maxsize=2048)
def sort_date(value):
    from app.routers.data import _parse_sort_date
    stamp = _parse_sort_date(value)
    return -stamp.toordinal(), -stamp.hour, -stamp.minute, -stamp.second


def index_rows(rows, current):
    from app.routers.data import _job_key, _date_key
    entries, seen = [], set()
    for original in rows:
        origin = "CURRENT" if current else str(original.get("source") or original.get("_source") or "LEGACY").upper()
        row = dict(original, source=origin)
        identity = _job_key(row)
        if identity in seen:
            continue
        seen.add(identity)
        order = (not bool(identity[2]), *sort_date(_date_key(row)), identity[0].casefold(), str(row.get("id") or ""))
        fields = tuple(v.casefold() for v in identity[:7]) + tuple(str(row.get(key) or "").casefold() for key in ("sent_quote_number", "sent_estimate_number", "sent_estimate_no", "sent_quote_no"))
        normalized = " " + " ".join(history.tokens(history.ticket_text(row))) + " "
        entries.append((order, row, fields, normalized))
    return sorted(entries, key=lambda entry: entry[0])


def history_index(request):
    generation, current, _ = current_snapshot(request)
    state = request.app.state
    archive = state.legacy_store
    with _lock:
        key = generation, archive.generation
        cached = getattr(state, "job_history_index", None)
        if cached and cached[0] == key:
            return cached[1]
        # Field updates invalidate the current board; the imported archive is
        # independent and usually represents most of the historical tickets.
        legacy = getattr(state, "archived_job_index", None)
        if not legacy or legacy[0] != archive.generation:
            legacy = (archive.generation, index_rows(archive.records, current=False))
            state.archived_job_index = legacy
        index = list(merge(index_rows(current, current=True), legacy[1], key=lambda entry: entry[0]))
        state.job_history_index = (key, index)
        return index


def matches_reference(ref, query):
    label = "invoice" if ref["kind"] == "invoice" else "po"
    number = ref["number"]
    values = (ref["local"], number, f"QB {label} {number}", f"QuickBooks {label} {number}")
    return any(query in v.casefold() for v in values)


def issued_estimates(request):
    from pathlib import Path
    from app.services.pds_document_activity import _read
    root = getattr(request.app.state, "data_dir", None)
    if not root:
        return {}
    path = Path(root) / "moses_pds_document_delivery_actions.json"
    with _lock:
        try:
            info = path.stat()
        except FileNotFoundError:
            return {}
        revision = (info.st_ino, info.st_size, info.st_mtime_ns)
        cached = getattr(request.app.state, "issued_estimate_index", None)
        if cached and cached[0] == revision:
            return cached[1]
        by_job = defaultdict(set)
        for row in _read(path, "Document send history", []):
            snap = row.get("snapshot") or {}
            if (row.get("state") == "sent" and snap.get("workspace") in (None, "", "pds")
                    and snap.get("kind") == "estimate" and snap.get("job_id") and snap.get("number")):
                by_job[str(snap["job_id"])].add(str(snap["number"]))
        request.app.state.issued_estimate_index = revision, by_job
        return by_job


def history_page(request, query, page):
    from app.services import pds_desktop_references as refs
    index = history_index(request)
    query = query.strip().casefold()
    if query:
        terms = history.tokens(query)
        references = refs.job_reference_map(request)
        estimates = issued_estimates(request)
        matched = []
        for _, job, fields, words in index:
            linked = references.get(str(job.get("id")), []) if job["source"] == "CURRENT" else []
            if (any(query in s for s in fields) or (terms and all(" " + term + " " in words for term in terms)) or
                any(matches_reference(ref, query) for ref in linked) or
                (job["source"] == "CURRENT" and any(query in n.casefold() for n in estimates.get(str(job.get("id")), ())))):
                matched.append(job)
        rows, info = page_of(matched, page)
    else:
        entries, info = page_of(index, page)
        rows = [entry[1] for entry in entries]
    jobs = [card(row) for row in rows]
    if query:
        for job in jobs:
            if job.get("source") == "CURRENT" and job.get("id") in references:
                job["qb_documents"] = references[job["id"]]
    else:
        refs.annotate_jobs(request, jobs)
    from app.services.pds_paid_invoices import paid_records
    ids = {j['id'] for j in jobs if j.get('source') == 'CURRENT' and j.get('qb_documents')}
    if ids:
        paid = {(r['job_id'], r['local'], r['number']):r for r in paid_records(request, ids)}
        for j in jobs:
            if j.get('source') == 'CURRENT' and j.get('qb_documents'):
                j['qb_documents'] = [dict(ref, paid_as_of=p['as_of']) if ref['kind']=='invoice'
                    and (p:=paid.get((j['id'],ref['local'],ref['number']))) else ref for ref in j['qb_documents']]
    return dict(**info, jobs=visible_jobs(request, jobs))
