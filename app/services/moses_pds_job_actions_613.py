"""Reviewable PDS job changes with a durable, independently approved receipt.

Chat can prepare a proposal. Only the authenticated decision endpoint may apply
it. CalendarStore remains the only job writer; this module never sends customer
messages or updates accounting, customer identity, documents, or stock.
"""
from __future__ import annotations

from app.services.job_history import editor_fields
from contextlib import contextmanager
from copy import deepcopy
from datetime import date, datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
from threading import RLock
from types import SimpleNamespace
import uuid
from zoneinfo import ZoneInfo

from fastapi import HTTPException

from app.services.pds_catalog_guard import atomic_json


_LOCK = RLock()
LOCAL_TIMEZONE = "America/Los_Angeles"
FIELDS = frozenset(("scheduled_date", "scheduled_time", "timezone", "assigned_employee_ids",
                    "assigned_lead_id", "assignment_tentative", "append_job_note", "append_office_note", "status"))
_STATES = frozenset(("pending", "executing", "needs_review", "executed", "rejected", "stale"))


def _guard(request):
    if not getattr(request.state, "auth_user", None):
        raise HTTPException(401, "Sign in to use Moses")
    if request.session.get("active_platform") != "pds" or getattr(request.state, "auth_role", None) != "office_admin":
        raise HTTPException(403, "Active PDS office-admin access required")


def _actor(request):
    user = request.state.auth_user
    if not isinstance(user, dict) or not (user.get("id") or user.get("username")):
        raise HTTPException(401, "Signed-in employee identity unavailable")
    return str(user.get("id") or user.get("username"))[:160]


def _now():
    return datetime.now(timezone.utc).isoformat()


def _digest(value):
    try:
        raw = json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise HTTPException(503, "Saved job data requires review") from exc
    return hashlib.sha256(raw.encode()).hexdigest()


def _identifier(value, label="job ID"):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", value):
        raise HTTPException(422, "Exact saved " + label + " required")
    return value


def _store(request):
    store = getattr(request.app.state, "calendar_store", None)
    if store is None or not hasattr(store, "_lock") or not callable(getattr(store, "update_job", None)):
        raise HTTPException(503, "PDS calendar storage is unavailable")
    return store


def _read_document(path, key):
    path = Path(path)
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 64 * 1024 * 1024:
            raise ValueError("Invalid saved record file")
        document = json.loads(path.read_text(encoding="utf-8"))
        rows = document.get(key) if isinstance(document, dict) else None
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise ValueError("Invalid saved record format")
        return rows
    except (OSError, ValueError, UnicodeError) as exc:
        raise HTTPException(503, "Saved " + key + " records could not be verified") from exc


def _job(store, job_id):
    # CalendarStore.get_job() normalizes and rewrites older records on read.
    # Preparing or rejecting a proposal must not trigger that legacy migration.
    path = getattr(store, "path", None)
    if path is not None:
        rows = _read_document(path, "jobs")
    else:
        try:
            rows = store.list_jobs() if callable(getattr(store, "list_jobs", None)) else [store.get_job(job_id)]
        except (OSError, ValueError, TypeError) as exc:
            raise HTTPException(503, "PDS job could not be verified") from exc
    if not isinstance(rows, list):
        raise HTTPException(503, "PDS job records need review")
    found = [row for row in rows if isinstance(row, dict) and str(row.get("id") or "") == job_id]
    if len(found) != 1:
        raise HTTPException(409, "Select one exact saved PDS job")
    return deepcopy(found[0])


def _staff(request):
    from app.routers.pds_scheduling import _people
    employee_store = getattr(request.app.state, "employees_store", None)
    if employee_store is None:
        raise HTTPException(503, "PDS staff directory is unavailable")
    user_store = getattr(request.app.state, "users_store", None)
    try:
        employees = (_read_document(employee_store.path, "items") if getattr(employee_store, "path", None) is not None
                     else employee_store.list())
        users = ((_read_document(user_store.path, "items") if getattr(user_store, "path", None) is not None
                  else user_store.list_users()) if user_store is not None else [])
        if not isinstance(employees, list) or not isinstance(users, list):
            raise ValueError()
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        raise HTTPException(503, "PDS staff directory could not be verified") from exc
    # Reuse the scheduler's active-login, linkage and role rules with read-only
    # adapters. Passwords, pay rates and personal addresses never leave here.
    safe_keys = ("id", "name", "username", "email", "role", "login_user_id", "active", "status")
    def safe(rows):
        return [{key: row.get(key) for key in safe_keys if key in row} for row in rows if isinstance(row, dict)]
    proxy = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        employees_store=SimpleNamespace(list=lambda: safe(employees)),
        users_store=SimpleNamespace(list_users=lambda: safe(users)) if user_store is not None else None)))
    roster = _people(proxy)
    return [{key: row.get(key, "") for key in ("id", "name", "role", "login_user_id")} for row in roster]


def search_staff(request, query=""):
    _guard(request)
    if not isinstance(query, str) or len(query) > 120:
        raise HTTPException(422, "Invalid staff search")
    terms = query.strip().casefold().split()
    matches = [person for person in _staff(request) if all(term in person["name"].casefold() for term in terms)]
    matches.sort(key=lambda person: (person["name"].casefold(), person["id"]))
    return {"workspace": "pds", "read_only": True, "matching_count": len(matches),
            "matches": [{key: person[key] for key in ("id", "name", "role")} for person in matches[:30]],
            "truncated": len(matches) > 30}


def _text(value, label, maximum=2000, *, empty=False):
    if not isinstance(value, str) or len(value) > maximum or (not empty and not value.strip()):
        raise HTTPException(422, "Invalid " + label)
    return value.strip()


def _schedule(day, clock):
    if not isinstance(day, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        raise HTTPException(422, "Scheduled date must be YYYY-MM-DD")
    if not isinstance(clock, str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", clock):
        raise HTTPException(422, "Scheduled time must be 24-hour HH:MM in Pacific time")
    try:
        if date.fromisoformat(day).isoformat() != day:
            raise ValueError()
        local = datetime.fromisoformat(day + "T" + clock)
        zone = ZoneInfo(LOCAL_TIMEZONE)
        possibilities = [local.replace(tzinfo=zone, fold=fold) for fold in (0, 1)]
        valid = [moment for moment in possibilities if moment.astimezone(timezone.utc).astimezone(zone).replace(tzinfo=None) == local]
        if not valid or len({moment.utcoffset() for moment in valid}) > 1:
            raise ValueError("Ambiguous or nonexistent daylight-saving time")
    except (ValueError, OverflowError) as exc:
        raise HTTPException(422, "Choose a valid, unambiguous Pacific date and time") from exc
    return day, clock


def _prepare_changes(request, job, changes):
    if not isinstance(changes, dict) or not changes or set(changes) - FIELDS:
        raise HTTPException(422, "Unsupported or empty PDS job change")
    cleaned = deepcopy(changes)
    if "timezone" in changes and changes["timezone"] != LOCAL_TIMEZONE:
        raise HTTPException(422, "PDS calendar changes use America/Los_Angeles time")
    updates = {}
    selected_people = []
    if "scheduled_date" in changes or "scheduled_time" in changes:
        if "scheduled_date" not in changes or "scheduled_time" not in changes:
            raise HTTPException(422, "Provide both the exact date and time")
        if str(job.get("source") or "").upper().startswith("LEGACY"):
            raise HTTPException(409, "Historical jobs cannot be rescheduled here")
        day, clock = _schedule(changes["scheduled_date"], changes["scheduled_time"])
        updates.update(date=day, scheduled_date=day, scheduled_time=clock)
    elif "timezone" in changes:
        raise HTTPException(422, "A timezone alone is not a job change")
    assignment_fields = {"assigned_employee_ids", "assigned_lead_id", "assignment_tentative"}
    if assignment_fields.intersection(changes):
        if "assigned_employee_ids" not in changes and "assigned_lead_id" not in changes:
            raise HTTPException(422, "Select staff when changing assignment details")
        ids = changes.get("assigned_employee_ids", job.get("assigned_employee_ids") or [])
        lead = changes.get("assigned_lead_id", job.get("assigned_lead_id") or "")
        if not isinstance(ids, list) or len(ids) > 30 or any(not isinstance(value, str) for value in ids):
            raise HTTPException(422, "Use a list of exact staff IDs")
        for value in ids:
            _identifier(value, "staff ID")
        if len(set(ids)) != len(ids):
            raise HTTPException(422, "Choose each employee once")
        if lead:
            _identifier(lead, "lead staff ID")
            if lead in ids:
                raise HTTPException(422, "The assigned lead cannot be listed twice")
        elif not isinstance(lead, str):
            raise HTTPException(422, "Invalid lead staff ID")
        roster = _staff(request)
        for identifier in ids + ([lead] if lead else []):
            matching = [person for person in roster if person["id"] == identifier]
            if len(matching) != 1:
                raise HTTPException(409, "Choose one active saved staff profile for each assignment")
            selected_people.append(matching[0])
        tentative = changes.get("assignment_tentative", job.get("assignment_tentative", True))
        if not isinstance(tentative, bool):
            raise HTTPException(422, "Tentative assignment must be boolean")
        updates.update(assigned_employee_ids=list(ids), assigned_lead_id=lead, assignment_tentative=tentative)
    for command, field in (("append_job_note", "job_notes"), ("append_office_note", "office_notes")):
        if command in changes:
            note = _text(changes[command], "job note")
            original = str(job.get(field) or "").rstrip()
            result = original + ("\n" if original else "") + note
            if len(result) > 20000:
                raise HTTPException(422, "Existing notes are too long; review them in the job editor")
            updates[field] = result
            cleaned[command] = note
    if "status" in changes:
        from app.services.calendar_store import STATUSES
        value = changes["status"]
        if not isinstance(value, str) or value not in STATUSES or value in ("Additional Work", "Complete/Additional Work"):
            raise HTTPException(422, "Choose an existing PDS status")
        if os.getenv("DOORKS_MOSES_PDS_STATUS_ACTIONS_ENABLED", "").strip().lower() != "true":
            raise HTTPException(503, "PDS Moses status actions are disabled; scheduling and notes remain separate")
        updates["status"] = value
    updates = {key: value for key, value in updates.items() if job.get(key) != value}
    if not updates:
        raise HTTPException(409, "The job already has these values")
    side_effects = []
    approved_statuses = {"Dispatch", "Parts on Order", "Complete/Quote", "Complete", "Done"}
    final_status = updates.get("status", job.get("status"))
    if not job.get("approved") and final_status in approved_statuses and (job.get("estimate_number") or job.get("status") == "Quote Sent"):
        side_effects.append("The existing job workflow also marks the linked estimate approved for this status.")
    return cleaned, updates, selected_people, side_effects


def _path(request):
    return Path(request.app.state.data_dir) / "moses_pds" / "job_action_proposals_613.json"


@contextmanager
def _locked(request, store):
    path = _path(request)
    with _LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = path.with_suffix(".lock")
        if path.is_symlink() or lock_path.is_symlink():
            raise HTTPException(503, "Job proposal storage requires review")
        with lock_path.open("a+b") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                with store._lock:
                    yield path
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _rows(path):
    if not path.exists():
        return []
    try:
        if path.stat().st_size > 16 * 1024 * 1024:
            raise ValueError()
        data = json.loads(path.read_text(encoding="utf-8"))
        rows = data.get("items") if isinstance(data, dict) and data.get("schema") == 1 else None
        if not isinstance(rows, list):
            raise ValueError()
        identifiers = []
        for row in rows:
            if (not isinstance(row, dict) or not re.fullmatch(r"[a-f0-9]{32}", str(row.get("id") or ""))
                    or row.get("state") not in _STATES or not isinstance(row.get("version"), int)
                    or isinstance(row.get("version"), bool) or row["version"] < 1):
                raise ValueError()
            identifiers.append(row["id"])
        if len(set(identifiers)) != len(identifiers):
            raise ValueError()
        return rows
    except (OSError, ValueError, UnicodeError) as exc:
        raise HTTPException(503, "Job approval history needs review; no job was changed") from exc


def _save(path, rows):
    atomic_json(path, {"schema": 1, "items": rows})


def _recover(path, rows):
    changed = False
    for row in rows:
        if row["state"] == "executing":
            row.update(state="needs_review", recovered_at=_now(), version=row["version"] + 1)
            changed = True
    if changed:
        _save(path, rows)


def _public(row):
    return {key: deepcopy(row.get(key)) for key in (
        "id", "kind", "record_id", "job_number", "customer", "state", "version", "changes", "diff",
        "staff", "timezone", "side_effects", "requested_at", "requested_by", "decided_at", "receipt") if key in row}


def _find(rows, proposal_id):
    if not isinstance(proposal_id, str) or not re.fullmatch(r"[0-9a-f]{32}", proposal_id):
        raise HTTPException(422, "Invalid job proposal ID")
    row = next((row for row in rows if row["id"] == proposal_id), None)
    if row is None:
        raise HTTPException(404, "Job proposal not found")
    return row


def _publish(request, row):
    proposal = _public(row)
    if not isinstance(getattr(request.state, "moses_job_proposals", None), list):
        request.state.moses_job_proposals = []
    if not any(existing.get("id") == row["id"] for existing in request.state.moses_job_proposals):
        request.state.moses_job_proposals.append(proposal)
    return proposal


def propose(request, job_id, changes):
    _guard(request)
    actor = _actor(request)
    job_id = _identifier(job_id)
    store = _store(request)
    with _locked(request, store) as path:
        rows = _rows(path)
        _recover(path, rows)
        job = _job(store, job_id)
        cleaned, updates, people, side_effects = _prepare_changes(request, job, changes)
        source_hash = _digest(job)
        fingerprint = _digest({"actor": actor, "job_id": job_id, "job_hash": source_hash, "changes": updates, "staff": people})
        prior = next((row for row in rows if row.get("fingerprint") == fingerprint and row["state"] == "pending"), None)
        if prior:
            return {"proposal": _publish(request, prior), "approval_required": True, "executed": False, "duplicate": True}
        if any(row["state"] in ("executing", "needs_review") and row.get("record_id") == job_id for row in rows):
            raise HTTPException(409, "An earlier job action needs review before preparing another change")
        row = {"id": uuid.uuid4().hex, "kind": "pds_job_update", "record_id": job_id,
               "job_number": str(job.get("job_number") or "")[:80], "customer": str(job.get("customer") or "")[:250],
               "state": "pending", "version": 1, "requested_changes": cleaned, "changes": updates,
               "diff": [{"field": key, "before": deepcopy(job.get(key)), "after": deepcopy(value)} for key, value in updates.items()],
               "staff": [{key: person[key] for key in ("id", "name", "role")} for person in people],
               "staff_hash": _digest(people), "record_hash": source_hash, "fingerprint": fingerprint,
               "timezone": LOCAL_TIMEZONE, "side_effects": side_effects, "requested_at": _now(), "requested_by": actor}
        rows.append(row)
        _save(path, rows)
        return {"proposal": _publish(request, row), "approval_required": True, "executed": False, "duplicate": False}


def pending(request):
    _guard(request)
    store = _store(request)
    with _locked(request, store) as path:
        rows = _rows(path)
        _recover(path, rows)
        selected = [row for row in rows if row["state"] in ("pending", "needs_review", "stale")]
        return {"proposals": [_public(row) for row in selected[-50:]], "count": len(selected), "limited_to": 50}


def get_proposal(request, proposal_id):
    _guard(request)
    store = _store(request)
    with _locked(request, store) as path:
        rows = _rows(path)
        _recover(path, rows)
        row = _find(rows, proposal_id)
        return {"proposal": _public(row), "approval_required": row["state"] == "pending", "executed": row["state"] == "executed"}


def decide(request, proposal_id, version, approve):
    _guard(request)
    actor = _actor(request)
    if not isinstance(approve, bool) or not isinstance(version, int) or isinstance(version, bool) or version < 1:
        raise HTTPException(422, "Boolean decision and exact proposal version required")
    store = _store(request)
    with _locked(request, store) as path:
        rows = _rows(path)
        _recover(path, rows)
        row = _find(rows, proposal_id)
        expected_state = "executed" if approve else "rejected"
        if row["state"] == expected_state and isinstance(row.get("receipt"), dict):
            if version not in (row["version"], row["receipt"].get("decision_version")):
                raise HTTPException(409, "This proposal version is out of date")
            return {**deepcopy(row["receipt"]), "duplicate": True}
        if row["state"] != "pending":
            raise HTTPException(409, "This action was decided or needs manual review; it was not repeated")
        if row["version"] != version:
            raise HTTPException(409, "This proposal changed; refresh its review")
        if not approve:
            receipt = {"proposal_id": row["id"], "record_id": row["record_id"], "state": "rejected",
                       "executed": False, "decision_version": version, "version": version + 1,
                       "decided_by": actor, "decided_at": _now(), "notifications_sent": False, "duplicate": False}
            row.update(state="rejected", version=version + 1, decided_by=actor, decided_at=receipt["decided_at"], receipt=receipt)
            _save(path, rows)
            return deepcopy(receipt)
        current = _job(store, row["record_id"])
        if _digest(current) != row["record_hash"]:
            row.update(state="stale", version=version + 1)
            _save(path, rows)
            raise HTTPException(409, "The job changed after this proposal; review a new proposal")
        _, updates, people, _ = _prepare_changes(request, current, row["requested_changes"])
        if updates != row["changes"] or _digest(people) != row["staff_hash"]:
            row.update(state="stale", version=version + 1)
            _save(path, rows)
            raise HTTPException(409, "Assignment or job details changed; prepare a new proposal")
        row.update(state="executing", decided_by=actor, decided_at=_now())
        _save(path, rows)
        try:
            # Same authoritative writer used by calendar and scheduler routes.
            # A single call applies the reviewed patch; no notification handler
            # or customer dispatch email route is invoked.
            store.update_job(row["record_id"], {**deepcopy(updates), **editor_fields(request)})
            saved = _job(store, row["record_id"])
            if any(saved.get(key) != value for key, value in updates.items()):
                raise ValueError("Saved changes do not match the reviewed proposal")
        except Exception as exc:
            row.update(state="needs_review", version=version + 1)
            _save(path, rows)
            raise HTTPException(503, "Job update could not be confirmed; review the job before retrying") from exc
        receipt = {"proposal_id": row["id"], "record_id": row["record_id"], "job_number": row["job_number"],
                   "state": "executed", "executed": True, "decision_version": version, "version": version + 1,
                   "confirmed_changes": deepcopy(updates), "decided_by": actor, "decided_at": row["decided_at"],
                   "confirmed_at": _now(), "notifications_sent": False, "duplicate": False}
        row.update(state="executed", version=version + 1, receipt=receipt, saved_record_hash=_digest(saved))
        _save(path, rows)
        return deepcopy(receipt)
