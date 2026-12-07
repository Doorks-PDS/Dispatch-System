"""One-time correction of the December 7 desk ticket after abandoned folder previews."""
import json
import logging
import os
import re
from pathlib import Path

from app.services import pds_job_log as log
from app.services.file_transaction import file_transaction
from app.services.pds_visit_slot import primary_on_calendar

OLD = "1226-26"
NEW = "1226-24"
RECEIPT = "december_2026_desk_number_correction"
# Includes padded and older MM-YY-NN references without matching a longer job number.
NUMBER = re.compile(rb"(?<![0-9])12[-/ ]?26\s*(?:-|\xe2\x80[\x93\x94])\s*0*(?:24|26)(?![0-9])")
DOCUMENT_TYPES = {".json", ".jsonl", ".csv", ".db", ".sqlite", ".sqlite3", ".xml", ".eml", ".txt"}


def external_reference(store, ticket_id):
    """Look for a dependent record without exporting any customer or document content."""
    identity = ticket_id.encode()
    # Calendar attachments are stored under the ticket ID. They follow the same ticket.
    excluded = {"atlas_learning", "atlas_memory", "atlas_knowledge", "pds_technical_library",
                "backups", "backup", "__pycache__"}
    for folder, subdirs, files in os.walk(store.data_dir, onerror=raise_io_error):
        directory = Path(folder)
        subdirs[:] = [s for s in subdirs if s.lower() not in excluded]
        if any(NUMBER.search(os.fsencode(name)) for name in subdirs):
            return "job-number directory"
        for name in files:
            path = directory / name
            if path == store.path or name.endswith((".bak", ".lock")):
                continue
            if NUMBER.search(os.fsencode(name)) or identity in os.fsencode(name):
                return path.suffix or "file"
            if path.suffix.lower() not in DOCUMENT_TYPES and not name.endswith("-wal"):
                continue
            with path.open("rb") as handle:
                tail = b""
                while chunk := handle.read(512 * 1024):
                    block = tail + chunk
                    if NUMBER.search(block) or identity in block:
                        return path.name if path.suffix in DOCUMENT_TYPES else "database"
                    tail = block[-96:]
    return ""


def raise_io_error(error):
    raise error


def correct(store):
    with file_transaction(store.path):
        data = store._load()
        if data.get(RECEIPT):
            return "already applied"
        used = set(store._reserved_numbers(data))
        rows = data.get("job_log", {})
        matches = [j for j in data["jobs"] if log.reference(j.get("job_number")) == OLD]
        row = rows.get(OLD, {})
        if NEW in used:
            return "held: 1226-24 is already recorded"
        if len(matches) != 1:
            return "held: original dispatch count " + str(len(matches))
        job = matches[0]
        if row.get("source") != "dispatch" or row.get("job_id") != job["id"] or job.get("kind") != "dispatch":
            return "held: source is not a uniquely linked dispatch log entry"
        if "2026-12-07" not in (log.intake_date(job), row.get("logged_date")):
            return "held: dispatch was created and logged on another day"
        if row.get("csv_fields") or any(log.reference(r.get("job_number")) == OLD for k,r in rows.items() if k != OLD):
            return "held: another job log entry has this number"
        if any(log.reference(j.get("job_number")) == OLD for j in getattr(store.legacy_store, "records", [])):
            return "held: original number also appears in legacy records"
        abandoned = set(data.get("dispatch_reservations", {}).values())
        if not {NEW, "1226-25"} <= abandoned:
            return "held: missing original draft reservations"
        if any(job.get(k) for k in ("estimate_number","invoice_number","sent_quote_number","completion_forms",
                                    "followup_job_id","source_job_id","approved")) or (job.get("parts_order") or {}).get("po_number"):
            return "held: linked paperwork"
        # Inspect the rest of the calendar, including links from other jobs. Stable ID links remain valid.
        remaining = {k:v for k,v in data.items()
                     if k not in ("jobs","job_log","dispatch_reservations","released_dispatch_numbers")}
        remaining["jobs"] = [{k:v for k,v in j.items() if k != "job_number"} if j is job else j for j in data["jobs"]]
        remaining["job_log"] = {k:v for k,v in rows.items() if k != OLD}
        if NUMBER.search(json.dumps(remaining, ensure_ascii=False).encode()):
            return "held: another calendar reference"
        referenced = external_reference(store, job["id"])
        if referenced:
            return "held: related data in " + referenced
        # The office identified this December 7 dispatch by number and requested its visit.
        # Respect any later reschedule, cancellation or explicit move back to Open Work.
        if not job.get("calendar_queue_reopened") and job.get("status") in ("New","Dispatch","Scheduled"):
            if not job.get("date") and not job.get("status_history"):
                job.update(date="2026-12-07", date_display="12/07/26")
            if job.get("date"):
                job["calendar_queue_placed_date"] = job["date"]
        job["job_number"] = NEW
        row["job_number"] = NEW
        rows[NEW] = rows.pop(OLD)
        data.setdefault("released_dispatch_numbers", []).append(OLD)
        data[RECEIPT] = {"job_id":job["id"], "previous":OLD, "current":NEW}
        store._save(data)
        return "applied; calendar=" + str(primary_on_calendar(job))


def run(store):
    if os.getenv("RENDER_SERVICE_ID") != "srv-d72r92pr0fns73afaeo0":
        return
    try:
        result = correct(store)
    except (OSError, ValueError) as error:
        result = "held: could not verify records (" + type(error).__name__ + ")"
    logging.getLogger("uvicorn.error").info("PDS December desk correction: %s", result)
