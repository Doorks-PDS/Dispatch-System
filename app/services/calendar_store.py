from __future__ import annotations

import json
import logging
import csv
import hashlib
import tempfile
import uuid
import os
import re
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from app.services.storage import (
    bootstrap_data_file,
    bootstrap_data_dir,
    first_existing_data_path,
    get_writable_data_dir,
)


from app.services import pds_job_log as job_log, pds_visit_paperwork as paperwork
from app.services.file_transaction import transactional
from app.services import pds_document_routing as routing
from app.services.pds_visit_slot import awaits_crew, open_work_bucket, primary_visit, scheduled_visits


class FieldFormConflict(ValueError):
    pass


def _visit_hours(time_in: str, time_out: str) -> float:
    def minutes(value):
        if not re.fullmatch(r"(?:[01]?\d|2[0-3]):[0-5]\d", value, re.ASCII):
            raise ValueError("Time In and Time Out must be valid times.")
        hour, minute = map(int, value.split(":"))
        return hour * 60 + minute

    elapsed = (minutes(time_out) - minutes(time_in)) % (24 * 60)
    if not elapsed:
        raise ValueError("Time In and Time Out are the same. Check the times and AM/PM.")
    hours = round(elapsed / 30) / 2
    if hours <= 0:
        raise ValueError("Time In and Time Out must create a valid onsite time")
    return hours


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _read_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    finally:
        try:
            if os.path.exists(tmp_name):
                os.remove(tmp_name)
        except Exception:
            pass


def _write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    backup = path.with_suffix(path.suffix + ".bak")
    text = json.dumps(obj, indent=2, ensure_ascii=False)
    try:
        if path.exists():
            backup.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    except Exception:
        pass
    _atomic_write_text(path, text)


def _read_csv_rows(path: Path) -> List[Dict[str, Any]]:
    if not path.exists():
        return []
    try:
        with path.open("r", encoding="utf-8-sig", errors="ignore", newline="") as f:
            return list(csv.DictReader(f))
    except Exception:
        return []


def _csv_match_job_number(row: Dict[str, Any], job_number: str) -> bool:
    target = str(job_number or "").strip()
    if not target:
        return False
    candidates = [
        row.get("Job Number"),
        row.get("job_number"),
        row.get("Job #"),
        row.get("job #"),
    ]
    return any(str(v or "").strip() == target for v in candidates)


def _csv_pick_address(row: Dict[str, Any]) -> str:
    for key in ["Job Site Address", "Address", "Job Address", "address"]:
        value = str(row.get(key) or "").strip()
        if value:
            return value
    return ""


def _mmddyy(yyyy_mm_dd: str) -> str:
    try:
        y, m, d = yyyy_mm_dd.split("-")
        return f"{m}/{d}/{y[-2:]}"
    except Exception:
        return yyyy_mm_dd


STATUSES = [
    "Sales Lead",
    "Dispatch",
    "Scheduled",
    "Quote",
    "Quote Sent",
    "Parts on Order",
    "Complete/Quote",
    "Complete",
    "Done",
    "Cancelled",
    "Additional Work",
    "Complete/Additional Work",
]


def _normalize_status(status: Any, default: str = "Dispatch") -> str:
    s = str(status or "").strip()
    if not s:
        return default
    if s.lower() in {"cancelled", "canceled"}:
        return "Cancelled"
    aliases = {
        "Additional Work": "Dispatch",
        "Complete/Additional Work": "Dispatch",
    }
    s = aliases.get(s, s)
    return s if s in STATUSES else default


DOOR_TYPES = [
    "Automatic Door",
    "Man Door",
    "Storefront Door",
    "Herculite Door",
    "Roll Up",
    "Glass",
    "Roll/Swing Gate",
    "Other",
]


def _touch_job(job, editor):
    now = _now_iso()
    if editor and editor.get("last_modified_by"):
        job["last_modified_by"] = str(editor["last_modified_by"]).strip()
        job["last_modified_by_name"] = str(editor.get("last_modified_by_name") or "").strip()
    job["last_modified_at"] = now
    job["updated_at"] = now


@dataclass
class CalendarStore:
    project_root: Path | str

    def __post_init__(self) -> None:
        self.project_root = Path(self.project_root)
        self.data_dir = get_writable_data_dir(self.project_root)
        self.path = bootstrap_data_file(self.project_root, "calendar_jobs.json")
        self.legacy_path = bootstrap_data_file(self.project_root, "calendar", "jobs.json")
        self.billable_time_csv = first_existing_data_path(self.project_root, "billable_time.csv")
        self.tech_notes_csv = first_existing_data_path(self.project_root, "tech_notes.csv")
        self.upload_root = bootstrap_data_dir(self.project_root, "calendar", "uploads")
        self.backup_path = self.path.with_suffix(self.path.suffix + ".bak")
        self._lock = threading.RLock()
        self._ensure_schema()

    def _base_schema(self) -> Dict[str, Any]:
        return {
            "version": 3,
            "dispatch_counters": {},
            "sales_lead_counter": 100001,
            "jobs": [],
            "deleted_legacy_ids": [],
        }


    def _legacy_csv_address(self, job_number: str) -> str:
        target = str(job_number or "").strip()
        if not target:
            return ""

        for path in [self.tech_notes_csv, self.billable_time_csv]:
            for row in _read_csv_rows(path):
                if not isinstance(row, dict):
                    continue
                if _csv_match_job_number(row, target):
                    address = _csv_pick_address(row)
                    if address:
                        return address
        return ""

    def _normalize_legacy_job(self, legacy: Dict[str, Any]) -> Dict[str, Any]:
        status = _normalize_status(legacy.get("status"), "Dispatch")
        kind = "sales_lead" if status == "Sales Lead" else "dispatch"

        checked_in_at = legacy.get("checked_in_at")
        checked_out_at = legacy.get("checked_out_at")
        checked_in = bool(legacy.get("checked_in"))

        completion_forms: List[Dict[str, Any]] = []
        tech_name = str(legacy.get("tech_name") or "").strip()
        notes = str(legacy.get("tech_notes") or "").strip()
        parts_used = str(legacy.get("parts_used") or "").strip()
        addl = str(legacy.get("additional_recommendations") or "").strip()
        lead_recs = str(legacy.get("lead_recommendations") or "").strip()
        lead_parts = str(legacy.get("lead_parts_required") or "").strip()
        lead_time = str(legacy.get("lead_time_required") or "").strip()
        ready_to_quote = bool(legacy.get("ready_to_quote"))
        onsite_minutes = legacy.get("time_onsite_minutes")
        time_onsite_hours = None
        try:
            if onsite_minutes not in (None, ""):
                time_onsite_hours = max(0.0, round((float(onsite_minutes) / 60.0) * 2) / 2.0)
        except Exception:
            time_onsite_hours = None

        if any([tech_name, notes, parts_used, addl, lead_recs, lead_parts, lead_time, ready_to_quote, time_onsite_hours is not None]):
            completion_forms.append({
                "id": uuid.uuid4().hex,
                "date": str(legacy.get("date") or legacy.get("scheduled_date") or "").strip(),
                "created_at": str(legacy.get("updated_at") or legacy.get("created_at") or _now_iso()),
                "updated_at": str(legacy.get("updated_at") or legacy.get("created_at") or _now_iso()),
                "technician_name": tech_name,
                "door_type": "Other",
                "door_location": "",
                "tech_notes": notes,
                "parts_used": parts_used,
                "additional_recommendations": addl,
                "recommendations": lead_recs,
                "parts_required": lead_parts,
                "time_required": lead_time,
                "ready_to_quote": ready_to_quote,
                "time_onsite_hours": time_onsite_hours,
                "status_update": status,
                "attachments": legacy.get("completion_attachments") or [],
            })

        csv_address = self._legacy_csv_address(str(legacy.get("job_number") or legacy.get("lead_number") or "").strip())

        return {
            "id": str(legacy.get("id") or uuid.uuid4().hex),
            "kind": kind,
            "job_number": str(legacy.get("job_number") or legacy.get("lead_number") or "").strip(),
            "date": str(legacy.get("date") or legacy.get("scheduled_date") or "").strip(),
            "date_display": _mmddyy(str(legacy.get("date") or legacy.get("scheduled_date") or "").strip()),
            "status": status,
            "status_history": [],
            "customer": str(legacy.get("customer") or legacy.get("customer_name") or "").strip(),
            "contact": str(legacy.get("contact") or legacy.get("contact_name") or "").strip(),
            "phone": str(legacy.get("phone") or legacy.get("phone_number") or legacy.get("contact_phone") or "").strip(),
            **({"cell_phone": str(legacy.get("cell_phone") or legacy.get("mobile")).strip()}
               if legacy.get("cell_phone") or legacy.get("mobile") else {}),
            "email": str(legacy.get("email") or "").strip(),
            "address": str(legacy.get("address") or csv_address or "").strip(),
            "estimate_number": str(legacy.get("estimate_number") or legacy.get("estimate_no") or "").strip(),
            "invoice_number": str(legacy.get("invoice_number") or legacy.get("invoice_no") or "").strip(),
            "po_number": str(legacy.get("po_number") or legacy.get("po_no") or "").strip(),
            "job_notes": str(legacy.get("job_notes") or "").strip(),
            "office_notes": str(legacy.get("office_notes") or "").strip(),
            "attachments": legacy.get("job_attachments") or [],
            "completion_forms": completion_forms,
            "check_in": {
                "active": checked_in,
                "started_at": str(checked_in_at or "") or None,
                "stopped_at": None if checked_in else (str(checked_out_at or "") or None),
            },
            "created_at": str(legacy.get("created_at") or _now_iso()),
            "updated_at": str(legacy.get("updated_at") or legacy.get("created_at") or _now_iso()),
        }

    def _merge_legacy_jobs(self, cur: Dict[str, Any]) -> Dict[str, Any]:
        legacy_jobs = _read_json(self.legacy_path, [])
        if not isinstance(legacy_jobs, list) or not legacy_jobs:
            return cur

        jobs = cur.get("jobs", [])
        if not isinstance(jobs, list):
            jobs = []
            cur["jobs"] = jobs

        existing_ids = {str(j.get("id")) for j in jobs if isinstance(j, dict)}
        deleted_legacy_ids = {str(x) for x in (cur.get("deleted_legacy_ids") or [])}
        added = 0
        for old in legacy_jobs:
            if not isinstance(old, dict):
                continue
            old_id = str(old.get("id") or "")
            if old_id and (old_id in existing_ids or old_id in deleted_legacy_ids):
                continue
            jobs.append(self._normalize_legacy_job(old))
            if old_id:
                existing_ids.add(old_id)
            added += 1

        if added:
            cur["jobs"] = jobs
        return cur

    @transactional
    def _ensure_schema(self) -> None:
        signature = self.listing_revision()
        if getattr(self, "_schema_revision", None) == signature:
            return
        base = self._base_schema()
        cur = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {}
        if not isinstance(cur, dict):
            raise ValueError("calendar_jobs.json invalid")
        changed = any(key not in cur for key in base)
        for key, value in base.items():
            cur.setdefault(key, value)
        original_count = len(cur["jobs"]) if isinstance(cur["jobs"], list) else -1
        cur = self._merge_legacy_jobs(cur)
        jobs = cur.get("jobs", [])
        if isinstance(jobs, list):
            changed |= len(jobs) != original_count
            for job in jobs:
                if not isinstance(job, dict):
                    continue
                kind = str(job.get("kind") or "dispatch").strip().lower()
                default_status = "Sales Lead" if kind == "sales_lead" else "Dispatch"
                normalized = _normalize_status(job.get("status"), default_status)
                if str(job.get("status") or "") != normalized:
                    job["status"] = normalized
                    changed = True
                forms = job.get("completion_forms") or []
                groups = [job, *(f for f in forms if isinstance(f, dict))]
                for group in groups:
                    for file in group.get("attachments") or []:
                        if isinstance(file, dict) and not file.get("attachment_id"):
                            file["attachment_id"] = uuid.uuid4().hex
                            changed = True
                if isinstance(forms, list):
                    for form in forms:
                        if not isinstance(form, dict):
                            continue
                        current_form_status = form.get("status_update")
                        if current_form_status not in (None, ""):
                            normalized_form_status = _normalize_status(current_form_status, normalized)
                            if current_form_status != normalized_form_status:
                                form["status_update"] = normalized_form_status
                                changed = True
            if changed:
                cur["jobs"] = jobs

        needs_log = not cur.get("job_log_compiled") or len(jobs) != original_count
        if needs_log:
            included = job_log.compile_current(cur)
            cur["job_log_compiled"] = True
        if changed or needs_log:
            _write_json(self.path, cur)
        if needs_log:
            month = job_log.office_day()[:7]
            rows = job_log.entries(cur, month)
            periods = {r["month"] for r in cur["job_log"].values() if r.get("month")}
            logging.getLogger("uvicorn.error").info(
                "PDS Job Log compiled %d current tickets across %d months; %s has %d entries, highest %s.",
                included, len(periods), month, len(rows), rows[0]["job_number"] if rows else "none")
        self._schema_revision = self.listing_revision()

    def listing_revision(self):
        def revision(path):
            try:
                stat = path.stat()
                return stat.st_ino, stat.st_size, stat.st_mtime_ns
            except FileNotFoundError:
                return None
        return revision(self.path), revision(self.legacy_path)

    def _load(self) -> Dict[str, Any]:
        self._ensure_schema()
        data = _read_json(self.path, {})
        if not isinstance(data, dict):
            raise ValueError("calendar_jobs.json invalid")
        data.setdefault("dispatch_counters", {})
        data.setdefault("sales_lead_counter", 100001)
        data.setdefault("jobs", [])
        data.setdefault("deleted_legacy_ids", [])
        return data

    def _save(self, data: Dict[str, Any]) -> None:
        _write_json(self.path, data)

    def _append_status_history(self, job: Dict[str, Any], old_status: str, new_status: str) -> None:
        if not old_status or not new_status or old_status == new_status:
            return
        job.setdefault("status_history", [])
        job["status_history"].append({
            "from": old_status,
            "to": new_status,
            "changed_at": _now_iso(),
        })

    def _backfill_approved(self, job: Dict[str, Any]) -> None:
        approved_statuses = {"Dispatch", "Parts on Order", "Complete/Quote", "Complete", "Done"}
        history = job.get("status_history") if isinstance(job.get("status_history"), list) else []
        approved_from_history = any(
            str(item.get("from") or "") == "Quote Sent" and str(item.get("to") or "") in approved_statuses
            for item in history
            if isinstance(item, dict)
        )
        approved_now = str(job.get("status") or "") in approved_statuses and str(job.get("estimate_number") or "").strip()
        if approved_from_history or approved_now:
            job["approved"] = True
            if not job.get("approved_at"):
                job["approved_at"] = _now_iso()

    def _reserved_numbers(self, data, exclude_id=""):
        for job in data.get("jobs", []):
            if isinstance(job, dict) and (not exclude_id or job.get("id") != exclude_id):
                value = str(job.get("job_number") or "").strip()
                yield job_log.reference(value) or value
        for row in data.get("job_log", {}).values():
            if not exclude_id or row.get("job_id") != exclude_id:
                yield job_log.reference(row["job_number"]) or row["job_number"]
        legacy = getattr(self, "legacy_store", None)
        if legacy:
            for job in legacy.records:
                value = str(job.get("job_number") or "").strip()
                yield job_log.reference(value) or value

    def _next_dispatch_job_number(self, data: Dict[str, Any], date_yyyy_mm_dd: str, *, commit=True) -> str:
        try:
            y, m, _ = date_yyyy_mm_dd.split("-")
            mmyy = f"{m}{y[-2:]}"
        except Exception:
            now = datetime.now()
            mmyy = f"{now.month:02d}{now.year % 100:02d}"

        counters = data.get("dispatch_counters", {})
        if not isinstance(counters, dict):
            counters = {}
            if commit:
                data["dispatch_counters"] = counters

        prefix = mmyy + "-"
        used = set(self._reserved_numbers(data))
        highest = max((int(num[len(prefix):]) for num in used
                       if num.startswith(prefix) and num[len(prefix):].isascii() and num[len(prefix):].isdigit()), default=0)
        after_last = max(int(counters.get(mmyy, 1)), highest + 1)
        # Only recover gaps with proof of an abandoned preview.
        released = set(data.get("dispatch_reservations", {}).values())
        candidates = (int(num[len(prefix):]) for num in released - used
                      if job_log.reference(num) == num and num.startswith(prefix))
        nxt = min(after_last, min(candidates, default=after_last))
        if commit:
            counters[mmyy] = max(after_last, nxt + 1)
        return f"{mmyy}-{nxt}"

    def _next_sales_lead_number(self, data: Dict[str, Any]) -> str:
        n = int(data.get("sales_lead_counter", 100001))
        jobs = data.get("jobs", [])
        used: set[int] = set()
        if isinstance(jobs, list):
            for job in jobs:
                if not isinstance(job, dict):
                    continue
                num = str(job.get("job_number") or "").strip()
                if num.isdigit():
                    try:
                        used.add(int(num))
                    except Exception:
                        pass
        while n in used:
            n += 1
        data["sales_lead_counter"] = n + 1
        return str(n)

    def report_jobs(self):
        return _read_json(self.path, {"jobs": []})["jobs"]

    @transactional
    def list_jobs(self) -> List[Dict[str, Any]]:
        data = self._load()
        jobs = data.get("jobs", [])
        if not isinstance(jobs, list):
            return []

        changed = False
        for j in jobs:
            if isinstance(j, dict):
                before = bool(j.get("approved"))
                before_at = str(j.get("approved_at") or "")
                self._backfill_approved(j)
                if bool(j.get("approved")) != before or str(j.get("approved_at") or "") != before_at:
                    changed = True

        if changed:
            data["jobs"] = jobs
            self._save(data)

        def key(j: Dict[str, Any]) -> Tuple[str, str]:
            return (str(j.get("date", "")), str(j.get("created_at", "")))

        return sorted(jobs, key=key)

    def all(self) -> List[Dict[str, Any]]:
        return self.list_jobs()

    @transactional
    def get_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        for j in self.list_jobs():
            if str(j.get("id")) == job_id:
                return j
        return None

    @transactional
    def get_by_job_number(self, job_number: str) -> Optional[Dict[str, Any]]:
        job_number = str(job_number or "").strip()
        if not job_number:
            return None
        for j in self.list_jobs():
            if str(j.get("job_number", "")).strip() == job_number:
                return j
        return None


    def _job_number_exists(self, data: Dict[str, Any], job_number: str, exclude_id: str = "") -> bool:
        target = str(job_number or "").strip()
        if not target:
            return False
        canonical = job_log.reference(target) or target
        return canonical in self._reserved_numbers(data, exclude_id)

    @transactional
    def monthly_job_log(self, month, search, offset, limit):
        data = self._load()
        rows = job_log.entries(data, month)
        query = search.casefold().strip()
        fields = ("job_number", "customer", "description", "caller_name", "contact", "address", "entered_by")
        filtered = [row for row in rows if not query or
                    any(query in str(item.get(k) or "").casefold() for item in (row, *row.get("other_records", [])) for k in fields)]
        return {"month": month, "total": len(rows), "matched": len(filtered), "rows": filtered[offset:offset + limit],
                "next_number": self._next_dispatch_job_number(data, month + "-01", commit=False),
                "setup": data.get("job_log_setup")}

    @transactional
    def edit_log_history(self, key, fields):
        data=self._load()
        row=data.get("job_log", {}).get(key)
        if not row:
            raise KeyError(key)
        if row.get("job_id") and any(job.get("id")==row["job_id"] for job in data["jobs"]):
            raise ValueError("Edit the linked dispatch ticket.")
        row.update(fields)
        for name in ("customer_id","caller_contact_id","contact_id"):
            row.pop(name,None)
        self._save(data)

    @transactional
    def seed_job_log(self, parsed, month, fingerprint, actor, commit):
        data = self._load()
        log = data.setdefault("job_log", {})
        setup = data.get("job_log_setup")
        if setup and setup["fingerprint"] != fingerprint:
            raise ValueError("The one-time CSV setup has already been completed.")
        rows = [row for row in parsed["rows"] if row["job_number"] not in log]
        duplicates = len(parsed["rows"]) - len(rows) + parsed["repeats"]
        result = {"headers": parsed["headers"], "mapping": parsed["mapping"], "errors": parsed["errors"],
                  "add": len(rows), "duplicates": duplicates, "sample": rows[:5]}
        if commit and not setup:
            if "job_number" not in parsed["mapping"] or not parsed["rows"] or parsed["errors"]:
                raise ValueError("Resolve the preview before completing setup.")
            for row in rows:
                log[row["job_number"]] = row
            setup = {"month": month, "fingerprint": fingerprint, "entered_by": actor,
                     "date": job_log.office_day(), "added": len(rows), "duplicates": duplicates}
            data["job_log_setup"] = setup
            self._save(data)
        return {**result, "setup": setup}

    @transactional
    def preview_intake_number(self, desk_key=""):
        data = self._load()
        if desk_key:
            saved = next((j for j in data["jobs"] if j.get("desk_intake_key") == desk_key), None)
            if saved:
                return saved["job_number"]
        return self._next_dispatch_job_number(data, job_log.office_day(), commit=False)

    @transactional
    def preview_next_job_number(self, kind: str, date_yyyy_mm_dd: str) -> str:
        data = self._load()
        normalized_kind = str(kind or "dispatch").strip().lower()
        if normalized_kind == "sales_lead":
            return self._next_sales_lead_number(data)
        return self._next_dispatch_job_number(data, date_yyyy_mm_dd, commit=False)

    @transactional
    def create_job(self, payload: Dict[str, Any], *, intake_id: str = '', intake_digest: str = '',
                   desk_key: str = '', desk_digest: str = '') -> Dict[str, Any]:
        with self._lock:
            data = self._load()
        jobs = data["jobs"]

        kind = str(payload.get("kind") or "dispatch").strip().lower()
        date = str(payload.get("date") or "").strip()
        if not date and not ((desk_key or (intake_id and payload.get("pds_register"))) and kind in {"dispatch","sales_lead"} and
                             (payload.get("status") or "Dispatch") in {"Dispatch","Sales Lead","Parts on Order"}):
            raise ValueError("Missing date")

        default_status = "Sales Lead" if kind == "sales_lead" else "Dispatch"
        status = _normalize_status(payload.get("status"), default_status)

        if intake_id:
            previous = next((job for job in jobs if job.get("reception_intake_id") == intake_id), None)
            if previous:
                return previous
        if desk_key:
            previous = next((job for job in jobs if job.get("desk_intake_key") == desk_key), None)
            if previous:
                if previous.get("desk_intake_digest") != desk_digest:
                    raise ValueError("This intake was already saved with different details. Open its ticket to edit.")
                return previous
        job_id = uuid.uuid4().hex

        manual_job_number = str(payload.get("job_number") or "").strip()
        if payload.get("pds_register") and manual_job_number:
            # Older open forms echo their preview. The transaction always assigns the actual number.
            if not (desk_key and kind == "dispatch" and job_log.reference(manual_job_number) == manual_job_number):
                raise ValueError("Doorks assigns the job number automatically.")
            manual_job_number = ""
        if manual_job_number:
            if self._job_number_exists(data, manual_job_number):
                raise ValueError(f"Job number already exists: {manual_job_number}")
            job_number = manual_job_number
        elif kind == "sales_lead":
            job_number = self._next_sales_lead_number(data)
        else:
            job_number = self._next_dispatch_job_number(data, job_log.office_day() if payload.get("pds_register") else date)

        if directory := payload.get("_intake_directory"):
            directory.register_ticket_people(payload)
        created_at = _now_iso()
        created_by = str(payload.get("created_by") or "").strip()
        last_modified_by = str(payload.get("last_modified_by") or created_by).strip()

        job = {
            "id": job_id,
            "kind": "sales_lead" if kind == "sales_lead" else "dispatch",
            "job_number": job_number,
            "date": date,
            "date_display": _mmddyy(date),
            "status": status,
            "status_history": [],
            "customer": str(payload.get("customer") or "").strip(),
            "customer_id": str(payload.get("customer_id") or "").strip(),
            **{key: str(payload[key]).strip() for key in ("contact_id", "address_id") if payload.get(key)},
            "contact": str(payload.get("contact") or "").strip(),
            "phone": str(payload.get("phone") or "").strip(),
            **({"cell_phone": str(payload["cell_phone"]).strip()} if payload.get("cell_phone") else {}),
            "email": str(payload.get("email") or "").strip(),
            **({"invoice_email": str(payload["invoice_email"]).strip()} if payload.get("invoice_email") else {}),
            "address": str(payload.get("address") or "").strip(),
            "estimate_number": str(payload.get("estimate_number") or "").strip(),
            "invoice_number": str(payload.get("invoice_number") or "").strip(),
            "po_number": str(payload.get("po_number") or "").strip(),
            "invoice_assigned_to": str(payload.get("invoice_assigned_to") or "").strip(),
            "quote_assigned_to": str(payload.get("quote_assigned_to") or "").strip(),
            "sent_quote_number": str(payload.get("sent_quote_number") or "").strip(),
            "followup_job_id": str(payload.get("followup_job_id") or "").strip(),
            "followup_job_number": str(payload.get("followup_job_number") or "").strip(),
            "source_job_id": str(payload.get("source_job_id") or "").strip(),
            "source_job_number": str(payload.get("source_job_number") or "").strip(),
            "job_notes": str(payload.get("job_notes") or "").strip(),
            **({"description": str(payload["description"] or "").strip()} if "description" in payload else {}),
            "office_notes": str(payload.get("office_notes") or "").strip(),
            "created_by": created_by,
            "created_by_name": str(payload.get("created_by_name") or "").strip(),
            "last_modified_by": last_modified_by,
            "last_modified_by_name": str(payload.get("last_modified_by_name") or "").strip(),
            "last_modified_at": created_at,
            "attachments": [],
            "completion_forms": [],
            "parts_order": {
                "supplier": "",
                "po_number": "",
                "order_date": "",
                "expected_arrival_date": "",
                "notes": "",
            },
            "approved": False,
            "approved_at": None,
            "check_in": {
                "active": False,
                "started_at": None,
                "stopped_at": None,
            },
            "created_at": created_at,
            "updated_at": created_at,
        }

        if desk_key:
            job.update(desk_intake_key=desk_key, desk_intake_digest=desk_digest)
        if payload.get("supplier_po_reference"):
            job["parts_order"]["po_number"] = payload["supplier_po_reference"]
        if payload.get("initial_visit") is not None:
            visit = {**payload["initial_visit"], "date": date}
            job.update(self._visit_updates(job, "primary", visit, primary_visit(job)))
        if intake_id:
            job["reception_intake_id"] = intake_id
            if intake_digest:
                job["reception_intake_digest"] = intake_digest
        if payload.get("intake_calendar_date") and date:
            job["intake_calendar_date"] = date
        if payload.get("pds_register"):
            job["pds_register"] = True
            for key in ("caller_name", "caller_contact_id"):
                if payload.get(key):
                    job[key] = str(payload[key]).strip()
            if not job.get("caller_name") and job.get("contact"):
                job.update(caller_name=job["contact"], caller_contact_id=job.get("contact_id") or "")
            if kind == "dispatch":
                job_log.record(data, job)
        routing.route_job(self, data, job)
        jobs.append(job)
        self._save(data)
        return job


    def _normalize_completion_forms_for_rollup(self, forms: Any) -> List[Dict[str, Any]]:
        if not isinstance(forms, list):
            return []
        normalized = []
        for raw in forms:
            if not isinstance(raw, dict):
                continue
            f = dict(raw)
            door_type = str(f.get("door_type") or "").strip()
            try:
                base_hours = float(f.get("time_onsite_hours") or 0)
            except Exception:
                base_hours = 0.0
            base_hours = max(0.0, round(base_hours * 2) / 2.0)
            if "time_onsite_hours" in f:
                f["time_onsite_hours"] = base_hours
            if door_type.lower() == "roll up":
                includes_lunch = bool(f.get("rollup_includes_lunch", False))
                f["rollup_includes_lunch"] = includes_lunch
                f["rollup_adjusted_hours"] = max(0.0, round((base_hours - (0.5 if includes_lunch else 0.0)) * 2) / 2.0)
            else:
                f["rollup_adjusted_hours"] = base_hours if "time_onsite_hours" in f else f.get("rollup_adjusted_hours")
            normalized.append(f)
        return normalized

    @transactional
    def save_reminder_notes(self, plan, editor):
        """Commit the reviewed dispatch notes together, including multi-day tickets."""
        data = self._load()
        jobs = {str(j["id"]): j for j in data["jobs"]}
        changed = False
        for row in plan:
            job = jobs.get(row["job"])
            if (not job or job.get("customer") != row["customer"] or
                    str(job.get("status", "")).lower() in {"cancelled", "canceled"} or
                    row["visit"] == "primary" and job.get("assignment_tentative") is True):
                raise ValueError("The dispatch changed. Review the notes again.")
            primary = row["visit"] == "primary"
            visit = primary_visit(job) if primary else next(
                (v for v in job.get("schedule_visits", []) if v["id"] == row["visit"]), None)
            expected = row["expected"]
            desired = {**expected, "technician_notes": row["notes"]}
            if visit == desired:
                continue
            if not visit or visit != expected or not set(row["notes"]) <= set(visit["employee_ids"]):
                raise ValueError("The crew, visit or instructions changed. Review the notes again.")
            (job if primary else visit)["technician_notes"] = dict(row["notes"])
            _touch_job(job, editor)
            changed = True
        if changed:
            self._save(data)

    @transactional
    def reopen_parts_ticket(self, job_id, actor):
        from app.services.pds_visit_slot import parts_on_order
        data = self._load()
        job = next((j for j in data['jobs'] if j['id'] == job_id), None)
        if not job or not parts_on_order(job):
            raise ValueError("Ticket is no longer waiting on parts")
        status = "Sales Lead" if job.get("kind") == "sales_lead" else "Dispatch"
        was_open = bool(open_work_bucket(job))
        self._apply_job_update(data, job_id, {**actor, "status": status})
        job["calendar_queue_reopened"] = True
        if not was_open:
            job["open_work_since"] = _now_iso()
        self._save(data)
        return {"status": status}

    @transactional
    def move_to_open_work(self, job_id, previous, status, updated_at, actor):
        data = self._load()
        job = next((row for row in data["jobs"] if row["id"] == job_id), None)
        if not job:
            raise KeyError(job_id)
        next_status = "Parts on Order" if status == "Parts on Order" else "Sales Lead" if job.get("kind") == "sales_lead" else "Dispatch"
        if not job.get("date") and job.get("calendar_queue_reopened") and job.get("status") == next_status:
            return job
        if (not previous or job.get("date") != previous or job.get("status") != status
                or (updated_at and updated_at != job.get("updated_at"))
                or str(job.get("source") or "").upper().startswith("LEGACY")
                or status not in {"Scheduled","Parts on Order","Dispatch","Sales Lead","New"}):
            raise ValueError("The visit changed. Reopen the ticket to review its schedule.")
        self._apply_job_update(data, job_id, {**actor, "date":"", "scheduled_date":"", "status":next_status,
            "published_visit_time":"", "published_stop_order":"", "scheduled_time":"", "stop_order":""})
        job.pop("calendar_queue_placed_date", None)
        job["calendar_queue_reopened"] = True
        job["open_work_since"] = _now_iso()
        self._save(data)
        return job

    @transactional
    def place_queue_ticket(self, job_id, previous, day, actor, kind, expected_ticket=None, expected_status=None):
        data = self._load()
        job = next((j for j in data["jobs"] if j["id"] == job_id), None)
        if job is None:
            raise KeyError(job_id)
        if job.get("kind", "dispatch") != kind:
            raise ValueError("The ticket type changed. Refresh the queue.")
        identity = (job.get("customer") or "Unnamed customer", job.get("address") or "", job.get("job_number") or "")
        if expected_ticket is not None and tuple(expected_ticket) != identity:
            raise ValueError("The customer, site or job number changed. Review the ticket again.")
        if job.get("calendar_queue_placed_date") == day and job.get("date") == day:
            return job
        bucket = open_work_bucket(job)
        if ((expected_status is not None and job.get("status") != expected_status)
                or not bucket or (bucket == "parts_on_order" and expected_status != "Parts on Order")
                or job.get("date") != previous):
            raise ValueError("The ticket's schedule or status changed. Refresh the queue.")
        self._apply_job_update(data, job_id, {**actor, "date": day, "scheduled_date": day})
        job["calendar_queue_placed_date"] = day
        self._save(data)
        return job

    @transactional
    def save_visit(self, job_id, visit_id, fields, expected, actor, *, intake_identity=None):
        """Compare and write a single visit while holding the ticket store lock."""
        job = self.get_job(job_id)
        if not job:
            raise KeyError("Job not found")
        if intake_identity is not None and (not awaits_crew(job) or
                [job.get("job_number"), job.get("customer")] != intake_identity):
            raise ValueError("That ticket changed or left Ready to schedule. Review the assignment again.")
        updates = self._visit_updates(job, visit_id, fields, expected)
        if not updates:
            return job
        editor = actor if isinstance(actor, dict) else {"last_modified_by": actor}
        return self.update_job(job_id, {**updates, **editor})

    @staticmethod
    def _visit_updates(job, visit_id, fields, expected):
        extras = list(job.get("schedule_visits", []))
        primary = primary_visit(job)
        existing = next((v for v in [primary, *extras] if v["id"] == visit_id), None)
        requested = {**(existing or {"employee_ids": [], "time": "", "order": ""}),
                     **fields, "id": visit_id}
        if existing and requested["date"] != existing["date"]:
            # A move carries the crew and stop, but only explicitly entered new-day notes.
            requested["crew_note"] = fields.get("crew_note", "")
            requested["technician_notes"] = fields.get("technician_notes", {})
        if "technician_notes" in requested:
            requested["technician_notes"] = {k: v for k, v in requested["technician_notes"].items()
                                             if k in requested["employee_ids"] and v}
        # Missing notes on older tickets are equivalent to empty fields.
        for key in ("crew_note", "technician_notes"):
            if not requested.get(key):
                requested.pop(key, None)
        if existing and expected is None and existing != requested:
            raise ValueError("This visit was already saved. Reopen the ticket.")
        if expected is not None and (not existing or (existing != requested and any(
                existing.get(k, {} if k == "technician_notes" else "") != v for k, v in expected.items()))):
            raise ValueError("This visit changed. Reopen the ticket to see its current schedule.")
        if any(v["id"] != visit_id and v["date"] == requested["date"] for v in [primary, *extras]):
            raise ValueError("This ticket already has a visit on that date. Select that visit to edit it.")

        editing_notes = (existing and fields.keys() <= {"date", "crew_note", "technician_notes"}
                         and bool(fields.keys() & {"crew_note", "technician_notes"})
                         and requested["date"] == existing["date"])
        moving_date = existing is not None and fields.keys() == {"date"}
        if moving_date and str(job.get("status", "")).lower() in {"canceled", "cancelled"}:
            raise ValueError("This ticket was canceled. Reopen the schedule.")
        if visit_id == "primary" and moving_date:
            # Preserve crew roles, tentative status and any separate unpublished plan.
            updates = {"date": requested["date"], "assigned_employee_ids": job.get("assigned_employee_ids", []),
                       "published_visit_time": primary["time"],
                       "published_stop_order": primary["order"]}
            if not job.get("scheduled_date") or job["scheduled_date"] == existing["date"]:
                updates["scheduled_date"] = requested["date"]
        elif visit_id == "primary" and editing_notes:
            updates = {"crew_note": requested.get("crew_note", ""),
                       "technician_notes": requested.get("technician_notes", {})}
        elif visit_id == "primary":
            ids = requested["employee_ids"]
            updates = {
                "date": requested["date"], "scheduled_date": requested["date"],
                "assigned_employee_ids": ids, "assigned_technician_ids": [], "assigned_lead_id": "",
                "planned_employee_ids": ids, "planned_employee_id": next(iter(ids), ""),
                "assignment_tentative": False, "scheduled_time": requested["time"],
                "published_visit_time": requested["time"], "stop_order": requested["order"],
                "published_stop_order": requested["order"],
                "crew_note": requested.get("crew_note", ""),
                "technician_notes": requested.get("technician_notes", {}),
            }
        else:
            if existing == requested:
                return {}
            if existing:
                extras[extras.index(existing)] = requested
            else:
                extras.append(requested)
            updates = {"schedule_visits": extras}
        if visit_id == "primary" and not editing_notes and open_work_bucket(job):
            updates["_place_visit"] = requested["date"]
        if not (moving_date or editing_notes) and requested["employee_ids"] and (
                job.get("status") in {"Dispatch", "New", "Sales Lead"} or visit_id == "primary" and (open_work_bucket(job) or job.get("status") == "Parts on Order" and job.get("calendar_queue_placed_date"))):
            updates["status"] = "Scheduled"
        if all(job.get(key) == value for key, value in updates.items()):
            return {}
        return updates

    @transactional
    def attach_signoff(self,job_id,filename):
        data=self._load()
        job=next((j for j in data['jobs'] if j['id']==job_id),None)
        if job is None:raise KeyError(job_id)
        docs=job.setdefault('documents',{})
        files=docs.setdefault('signoffs',[])
        if filename not in files:
            files.append(filename)
            job['signoff_file']=filename
            self._save(data)

    @transactional
    def assign_invoice_preparer(self, job_id, job_number, name):
        """Attribute an unassigned invoice to its preparer without changing an existing owner."""
        if not job_id or not name or not str(name).strip():
            return
        data = self._load()
        job = next((row for row in data["jobs"] if row.get("id") == job_id), None)
        if not job or (job_number and job.get("job_number") != job_number):
            return
        owner = job.get("invoice_assigned_to", job.get("invoice_assignee", job.get("office_assigned_to")))
        if not str(owner or "").strip():
            job["invoice_assigned_to"] = str(name).strip()[:240]
            self._save(data)

    @transactional
    def deposit_event(self, job_id, job_number, invoice, paid=False):
        data = self._load()
        job = next((j for j in data['jobs'] if j['id'] == job_id), None)
        if not job or (job_number and job.get('job_number') != job_number):
            raise ValueError('Deposit job identity changed.')
        events = job.setdefault('materials_deposit_events', {})
        event = 'paid' if paid else 'sent'
        current = job.get('status', '')
        if events.get(invoice) in ('paid', event):
            return current
        events[invoice] = event
        if current in ('Dispatch', 'Sales Lead', 'Quote', 'Quote Sent', 'Approved', 'New', 'Quote Ready'):
            target = 'Parts on Order' if paid else 'Quote Sent'
            if current != target:
                self._apply_job_update(data, job_id, {'status': target})
        self._save(data)
        return job.get('status')

    @transactional
    def choose_document_followup(self, job_id, number, cycle, proposal_id, kind, editor):
        from app.services.pds_quote_followup import combined_cycle
        data = self._load()
        job = next((j for j in data["jobs"] if j.get("id") == job_id), None)
        if not job or job.get("job_number") != number:
            raise ValueError("Job changed.")
        history = job.get("status_history") or []
        if history and history[-1].get("document_email_id") == proposal_id:
            return job["status"]
        if not cycle or combined_cycle(job) != cycle:
            raise ValueError("The job status has changed.")
        target = {"invoice":"Quote", "estimate":"Complete"}[kind]
        self._apply_job_update(data, job_id, {"status":target, **editor})
        job["status_history"][-1]["document_email_id"] = proposal_id
        self._save(data)
        return target

    @transactional
    def link_work_order(self, job_id, case, actor):
        from fastapi import HTTPException
        data=self._load()
        previous=next((job for job in data['jobs'] if case['id'] in job.get('work_order_cases',[]) or job.get('reception_intake_id')=='center-'+case['id']),None)
        if previous and previous['id']!=job_id:raise HTTPException(409,'The work order is already linked to another job.')
        job=next((j for j in data['jobs'] if j['id']==job_id and (j.get('platform') or 'pds')=='pds' and j.get('job_number')),None)
        if not job:raise HTTPException(404,'Selected PDS job unavailable.')
        if not previous:
            job.setdefault('work_order_cases',[]).append(case['id'])
            lines=[job.get('office_notes',''), 'Customer work order '+(case.get('work_order_reference') or case['subject']),case.get('note','')]
            if case.get('kind')=='Work order correspondence':
                update=str(case.get('scope') or '').strip()
                if update and update not in (job.get('office_notes') or ''):
                    lines.append('Work order update: '+update)
            job['office_notes']='\n'.join(filter(None,lines))
            _touch_job(job,{'last_modified_by':actor['id'],'last_modified_by_name':actor.get('name') or actor['id']})
            self._save(data)
        return job

    @transactional
    def apply_customer_po(self, case, target_id, number, actor, files, directory=None):
        from fastapi import HTTPException
        data=self._load()
        case_id=case['id']
        previous=next((j for j in data['jobs'] if case_id in j.get('customer_po_cases',[])
                       or j.get('reception_intake_id')=='center-'+case_id),None)
        if previous and target_id and previous['id']!=target_id:
            raise HTTPException(409,'This PO was already applied to a different job.')
        job=previous or next((j for j in data['jobs'] if j['id']==target_id),None)
        if target_id and (not job or not job.get('job_number') or (job.get('platform') or 'pds')!='pds'):
            raise HTTPException(404,'Selected PDS job unavailable.')
        if not job:
            job=self.create_job(dict(kind='dispatch',status='Dispatch',pds_register=True,
                site_contact_email="",_intake_directory=directory,customer=case['customer'],address=case['address'],description=case['scope'],job_notes=case['scope'],
                office_notes=case.get('note',''),contact=case.get('site_contact',''),phone=case.get('phone',''),
                email=case['contact'],po_number=number,created_by=actor['id'],created_by_name=actor.get('name','')),
                intake_id='center-'+case_id,intake_digest=case_id)
            data=self._load()
            job=next(j for j in data['jobs'] if j['id']==job['id'])
        existing=str(job.get('po_number') or '').strip()
        if existing and existing.casefold()!=number.casefold():
            raise HTTPException(409,'This job already has PO '+existing+'. Review the ticket before changing it.')
        job['po_number']=existing or number
        job['customer_po_confirmed']=job['po_number']
        linked=job.setdefault('customer_po_cases',[])
        if case_id not in linked:linked.append(case_id)
        editor={'last_modified_by':actor['id'],'last_modified_by_name':actor.get('name','')}
        _touch_job(job,editor)
        self._save(data)
        names={a.get('filename') for a in job.get('attachments',[])}
        missing=[f for f in files if f[0] not in names]
        if missing:self.add_job_attachments(job['id'],missing,editor=editor)
        return job

    @transactional
    def approve_week(self, build, approval, editor):
        from fastapi import HTTPException
        data = self._load()
        plan = build(data["jobs"])
        if plan["revision"] != approval.revision:
            raise HTTPException(409, "The board or staffing changed. Generate a fresh proposal.")
        from app.services.pds_week_planner import fits, occupied
        originals = {row["job"]: row for row in plan["rows"]}
        people = {p["id"]:p for p in plan["staff"]}
        from app.services import pds_week_history
        from copy import deepcopy
        jobs={j["id"]:j for j in data["jobs"]}
        batch=dict(id=uuid.uuid4().hex,created_at=_now_iso(),actor=editor.get("last_modified_by_name",""),visits=[])
        seen = set()
        for choice in approval.rows:
            day = choice.day.isoformat()
            row = originals.get(choice.job)
            if (not row or choice.job in seen or day not in plan["days"] or day in row.get("other_dates", [])
                    or len(set(choice.staff)) != len(choice.staff) or len(choice.staff)<row.get("minimum_staff",len(row["staff"]))
                    or any(uid not in people for uid in choice.staff)):
                raise HTTPException(422, "Review the selected jobs, days and crew sizes.")
            lead=people[choice.staff[0]]
            if lead.get("needs_partner") or (len(choice.staff)>1 and not lead.get("can_lead",True)):
                raise HTTPException(422, "Choose an eligible lead as the first crew member.")
            if any(people[uid].get("needs_partner") for uid in choice.staff[1:]) and not lead.get("mentor"):
                raise HTTPException(422,"Choose a lead or a technician marked as able to lead for this partner.")
            seen.add(choice.job)
            for uid in choice.staff:
                capacity = plan["reserved"][day][uid]
                if uid in plan["away"][day] or not fits(capacity,row["hours"],plan["rules"]):
                    raise HTTPException(409, "A crew member is unavailable or over capacity on that day.")
                capacity[0] += occupied(row["hours"],plan["rules"])
                capacity[1] += 1
            order=max(plan["booked_order"][day][uid] for uid in choice.staff)+1
            for uid in choice.staff:plan["booked_order"][day][uid]=order
            before=deepcopy(jobs[choice.job])
            saved = self._apply_job_update(data,choice.job,dict(date=day,scheduled_date=day,stop_order=str(order),published_stop_order=str(order),
                scheduled_time="",published_visit_time="",status="Scheduled",planned_employee_ids=choice.staff,
                planned_employee_id=choice.staff[0],assigned_employee_ids=choice.staff,
                assigned_lead_id="",assigned_technician_ids=[],assignment_tentative=False,**editor))
            batch["visits"].append(pds_week_history.remember(before,saved,{**row,"day":day}))
            saved.setdefault("week_planner_history",[]).append(dict(proposed=row,approved=choice.model_dump(mode="json"),**editor))
        data.setdefault("approved_weeks",[]).append(batch)
        self._save(data)
        return {"scheduled":len(seen)}

    @transactional
    def undo_week(self,ident,editor,today):
        from app.services import pds_week_history
        return pds_week_history.undo(self,self._load(),ident,editor,today)

    def week_approvals(self):
        from app.services import pds_week_history
        return pds_week_history.batches(self._load())

    @transactional
    def update_job(self, job_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            data = self._load()
        updated = self._apply_job_update(data, job_id, payload)
        self._save(data)
        return updated

    def _apply_job_update(self, data, job_id, payload):
        jobs = data["jobs"]

        idx = None
        for i, j in enumerate(jobs):
            if str(j.get("id")) == job_id:
                idx = i
                break
        if idx is None:
            raise KeyError("Job not found")

        j = jobs[idx]
        if payload.get("_field_edit"):
            from app.services.pds_job_visibility import field_update
            payload = field_update(j, payload)
        was_open = bool(open_work_bucket(j))
        schedule_keys = {"date", "kind", "schedule_visits", "assigned_employee_ids", "assigned_lead_id", "assigned_technician_ids"}
        previous_visits = list(paperwork.assigned_visits(j)) if schedule_keys.intersection(payload) and not str(j.get("source", "")).upper().startswith("LEGACY") else []
        old_number = j.get("job_number")
        def remember_notes(visit):
            if visit.get("date") and (visit.get("crew_note") or visit.get("technician_notes")):
                j.setdefault("visit_note_history", []).append({k:visit.get(k) for k in ("id","date","crew_note","technician_notes")})
        if "schedule_visits" in payload:
            new_days={v["id"]:v["date"] for v in payload["schedule_visits"]}
            for v in j.get("schedule_visits",[]):
                if v["id"] in new_days and new_days[v["id"]]!=v["date"]:remember_notes(v)
        if "date" in payload and payload["date"]!=j.get("date"):
            remember_notes(primary_visit(j))
            payload={"crew_note":"","technician_notes":{},**payload}
        for kind, field in routing.FIELDS.items():
            if field in payload and (str(payload[field] or "").strip() != routing.owner(j,kind) or payload.get("_manual_document_owner") == kind):
                j.setdefault("document_routing", {})[kind] = {"source":"manual"}
        old_status = str(j.get("status") or "")
        old_kind = str(j.get("kind") or "dispatch")
        if "date" in payload and payload["date"] != j.get("date"):
            if any(visit["date"] == payload["date"] for visit in j.get("schedule_visits", [])):
                raise ValueError("This ticket already has a visit on that date")
            # A calendar-only move carries the published slot and crew to the new day.
            # Older records can also have a separate, unpublished planning date.
            if "published_visit_time" not in payload:
                visit = primary_visit(j)
                payload = {**payload, "scheduled_date": payload["date"],
                           "scheduled_time": visit["time"], "stop_order": visit["order"],
                           "planned_employee_ids": payload.get("planned_employee_ids", visit["employee_ids"]),
                           "planned_employee_id": payload.get("planned_employee_id", next(iter(visit["employee_ids"]), "")),
                           "published_visit_time": visit["time"], "published_stop_order": visit["order"]}


        if payload.get("_pds_update"):
            j["pds_register"] = True
        if j.get("pds_register"):
            if "job_number" in payload and str(payload["job_number"] or "").strip() != str(old_number or ""):
                raise ValueError("The assigned job number cannot be changed.")
            if old_kind == "dispatch" and payload.get("kind", "dispatch") != "dispatch":
                raise ValueError("An issued dispatch must keep its job number.")
            if old_kind == "sales_lead" and payload.get("kind") == "dispatch":
                payload = {**payload, "job_number": self._next_dispatch_job_number(data, job_log.office_day())}
        if str(payload.get("kind") or "").strip() == "dispatch" and str(j.get("kind") or "") == "sales_lead":
            incoming_job_number = str(payload.get("job_number") or "").strip()
            if not incoming_job_number:
                raise ValueError("Job # is required when converting a sales lead to dispatch")
            payload["job_number"] = incoming_job_number

        identity_changed = (j.get("customer_id") and "customer_id" in payload and payload["customer_id"] != j["customer_id"]) or ("customer" in payload and payload["customer"] != j.get("customer"))
        if identity_changed or ("contact" in payload and payload["contact"] != j.get("contact")):
            j.pop("cell_phone", None)
        for field in ("contact","address"):
            if identity_changed or (field in payload and payload[field] != j.get(field)):
                j.pop(field + "_id", None)
        if identity_changed:
            j.pop("caller_contact_id", None)
        if identity_changed and payload.get("invoice_email") in (None, j.get("invoice_email")):
            j.pop("invoice_email", None)
            if "invoice_email" in payload:
                payload = {**payload, "invoice_email": ""}
        if "customer" in payload and payload["customer"] != j.get("customer") and "customer_id" not in payload:
            j.pop("customer_id",None)
        if "caller_name" in payload:
            if payload["caller_name"] != j.get("caller_name"):
                j.pop("caller_contact_id", None)
            j["caller_name"] = str(payload["caller_name"] or "").strip()
        elif identity_changed or (j.get("caller_name")==j.get("contact") and "contact" in payload):
            j["caller_name"] = str(payload.get("contact") or "").strip()
            j.pop("caller_contact_id", None)
        for k in [
            "date", "status", "customer", "customer_id", "contact", "phone", "cell_phone", "email", "invoice_email", "address",
            "estimate_number", "invoice_number", "po_number", "customer_po_confirmed", "quote_assigned_to", "invoice_assigned_to", "sent_quote_number",
            "invoice_quote_followup", "invoice_quote_followup_at", "quoted_recommendation_key", "cq_estimate_sent", "cq_invoice_sent",
            "followup_job_id", "followup_job_number", "source_job_id", "source_job_number", "approved", "approved_at",
            "job_notes", "description", "office_notes", "job_number", "kind", "completion_forms", "parts_order",
            "assigned_lead_id", "assigned_employee_ids", "assigned_technician_ids", "assignment_tentative",
            "planned_employee_id", "planned_employee_ids", "scheduled_date", "scheduled_time", "published_visit_time", "stop_order", "published_stop_order", "schedule_visits", "crew_note", "technician_notes"
        ]:
            if k in payload:
                if k == "completion_forms":
                    if isinstance(payload.get(k), list):
                        j[k] = self._normalize_completion_forms_for_rollup(payload.get(k))
                elif k == "invoice_assigned_to":
                    j[k] = str(payload[k] or "").strip()
                    j.pop("invoice_assignee",None)
                    j.pop("office_assigned_to",None)
                elif k == "technician_notes":
                    j[k] = dict(payload[k])
                elif k == "schedule_visits":
                    j[k] = list(payload[k])
                elif k == "parts_order":
                    if isinstance(payload.get(k), dict):
                        cur_po = j.get("parts_order") if isinstance(j.get("parts_order"), dict) else {}
                        merged = {
                            "supplier": str(payload.get(k, {}).get("supplier") or cur_po.get("supplier") or "").strip(),
                            "po_number": str(payload.get(k, {}).get("po_number") or cur_po.get("po_number") or "").strip(),
                            "order_date": str(payload.get(k, {}).get("order_date") or cur_po.get("order_date") or "").strip(),
                            "expected_arrival_date": str(payload.get(k, {}).get("expected_arrival_date") or cur_po.get("expected_arrival_date") or "").strip(),
                            "notes": str(payload.get(k, {}).get("notes") or cur_po.get("notes") or "").strip(),
                        }
                        j[k] = merged
                else:
                    if k == "job_number":
                        candidate = str(payload.get(k) or "").strip()
                        if candidate and candidate != str(j.get('job_number') or '') and self._job_number_exists(data, candidate, exclude_id=job_id):
                            raise ValueError(f"Job number already exists: {candidate}")
                        j[k] = candidate
                    elif k == "approved":
                        j[k] = bool(payload.get(k))
                    elif k == "approved_at":
                        j[k] = str(payload.get(k) or "").strip()
                    elif k in ("assigned_employee_ids", "assigned_technician_ids", "planned_employee_ids"):
                        if not isinstance(payload[k], list):
                            raise ValueError("Assigned employees must be a list")
                        j[k] = list(payload[k])
                    elif k == "assignment_tentative":
                        j[k] = bool(payload[k])
                    else:
                        j[k] = str(payload.get(k) or "").strip()

        if j.get("technician_notes") and {"assigned_employee_ids", "assigned_technician_ids", "assigned_lead_id"}.intersection(payload):
            assigned = primary_visit(j)["employee_ids"]
            j["technician_notes"] = {k: v for k, v in j["technician_notes"].items() if k in assigned}
        if "date" in payload:
            j["date_display"] = _mmddyy(str(j.get("date", "")))

        if "kind" in payload:
            new_kind = str(j.get("kind") or "dispatch").strip().lower()
            if new_kind not in {"dispatch", "sales_lead"}:
                new_kind = "dispatch"
            j["kind"] = new_kind

            if old_kind == "sales_lead" and new_kind == "dispatch":
                if not str(payload.get("job_number") or "").strip():
                    j["job_number"] = self._next_dispatch_job_number(data, str(j.get("date") or ""))
                if j.get("status") == "Sales Lead":
                    j["status"] = "Dispatch"

        if "status" in payload:
            default_status = "Sales Lead" if str(j.get("kind") or "dispatch") == "sales_lead" else "Dispatch"
            j["status"] = _normalize_status(j.get("status"), default_status)

        new_status = str(j.get("status") or "")
        if new_status != old_status or any(k in payload for k in ("scheduled_date","assigned_employee_ids","stop_order","scheduled_time")):
            j.pop("calendar_queue_reopened", None)
        if j.get("date") and (payload.get("_place_visit") or j.get("calendar_queue_placed_date") and "date" in payload):
            j["calendar_queue_placed_date"] = j["date"]
        if j.get("date") and j.get("intake_calendar_date") == j["date"] and not j.get("calendar_queue_reopened"):
            j["calendar_queue_placed_date"] = j["date"]
        if payload.get("_pds_update") and payload.get("calendar_date_selected"):
            if j.get("date"):
                j["calendar_queue_placed_date"] = j["date"]
                j.pop("calendar_queue_reopened", None)
            else:
                j.pop("calendar_queue_placed_date", None)
                j.pop("intake_calendar_date", None)
        if old_status == "Quote Sent" and new_status in {"Dispatch", "Parts on Order", "Complete/Quote", "Complete", "Done"}:
            j["approved"] = True
            j["approved_at"] = _now_iso()
        if previous_visits:
            paperwork.retain_past_assignments(j, previous_visits)
        self._append_status_history(j, old_status, new_status)
        self._backfill_approved(j)
        if not was_open and open_work_bucket(j):
            j["open_work_since"] = _now_iso()
        elif not open_work_bucket(j):
            j.pop("open_work_since", None)

        if payload.get("_pds_directory") and {"customer","customer_id","contact","caller_name"}.intersection(payload):
            job_log.directory_links(payload["_pds_directory"], j)
        _touch_job(j, payload)
        # Keep legacy tickets consistent with job_log.compile_current: missing
        # kinds mean dispatch, and unnumbered tickets have no register entry.
        current_kind = j.get("kind") or "dispatch"
        if j.get("pds_register") and current_kind == "dispatch" and j.get("job_number"):
            if old_kind != current_kind or old_number != j["job_number"]:
                job_log.record(data, j)
            else:
                log = data.get("job_log", {})
                entry = log.get(job_log.entry_key(log, j))
                if entry and entry.get("job_id") == j["id"]:
                    if entry.get("csv_fields"):
                        changed = {"customer", "address", "contact", "caller_name"} if identity_changed else set()
                        changed.update(k for k in ("customer", "address", "contact", "caller_name") if k in payload)
                        if "job_notes" in payload or "description" in payload:
                            changed.add("description")
                        for key in changed:
                            entry["csv_fields"].pop(key, None)
                    entry.update(job_log.live_snapshot(entry, j))
        routing.route_job(self, data, j)
        jobs[idx] = j
        return j

    @transactional
    def reorder_crew_route(self, day, origin, destination, after, approval, editor):
        """Preview or apply a route reorder against the same locked calendar snapshot."""
        from app.services.moses_dispatch_board import conflicts, occurrences
        from app.services.pds_visit_slot import visit_slot
        data=self._load()
        pool={(j["id"],v["id"]):(j,v) for j,v in occurrences(data["jobs"]) if v["date"]==day
              and not (v["id"]=="primary" and (open_work_bucket(j) or j.get("assignment_tentative")))}
        source,target=pool.get(origin),pool.get(destination)
        if not source or not target or origin==destination:
            raise ValueError("These stops changed. Refresh the schedule.")
        crew=set(source[1]["employee_ids"])
        if not crew or set(target[1]["employee_ids"])!=crew:
            raise ValueError("Choose two stops on the same day with the same assigned crew.")
        lane=[key for key,(_,v) in pool.items() if set(v["employee_ids"])==crew]
        if len(lane)>99:
            raise ValueError("This route exceeds the supported 99 stop positions.")
        def sort_key(key):
            job,visit=pool[key]
            slot=visit_slot({"published_stop_order":visit["order"],"published_visit_time":visit["time"]})
            return (slot["visit_sort"],str(job.get("customer","")).casefold(),job.get("job_number",""),key)
        lane.sort(key=sort_key)
        lane.remove(origin)
        lane.insert(lane.index(destination)+int(after),origin)
        plan=[]
        for n,key in enumerate(lane,1):
            job,visit=pool[key]
            plan.append(dict(job=key[0],visit=key[1],number=job.get("job_number") or job["id"],
                             customer=job.get("customer",""),expected=visit,fields={**visit,"order":str(n)}))
        overlaps=conflicts(data["jobs"],day,plan)
        digest=hashlib.sha256(json.dumps([plan,overlaps],sort_keys=True).encode()).hexdigest()
        result=dict(digest=digest,stops=[{"number":r["number"],"customer":r["customer"],"order":r["fields"]["order"]} for r in plan],
                    overlaps=[f"#{a} and #{b}" for _,a,b in overlaps])
        if not approval:
            return result
        if approval!=digest:
            raise ValueError("This route changed after preview. Refresh and review it again.")
        for row in plan:
            job,visit=pool[(row["job"],row["visit"])]
            order=row["fields"]["order"]
            if visit["order"]==order:
                continue
            if visit["id"]=="primary":
                updates={"published_stop_order":order}
                if not job.get("scheduled_date") or job["scheduled_date"]==day:
                    updates["stop_order"]=order
            else:
                updates={"schedule_visits":[{**v,"order":order} if v["id"]==visit["id"] else v for v in job["schedule_visits"]]}
            self._apply_job_update(data,job["id"],{**updates,**editor})
        self._save(data)
        return {**result,"saved":True}

    @transactional
    def save_dispatch_board(self, plan, day, reviewed_conflicts, operation, editor):
        """Apply a reviewed set of visits to one calendar snapshot and save it once."""
        from app.services.moses_dispatch_board import conflicts, job_signature
        data = self._load()
        jobs = {job["id"]: job for job in data["jobs"]}
        receipts = data.setdefault("board_operations", [])
        if operation in receipts:
            return
        if conflicts(data["jobs"], day, plan) != reviewed_conflicts:
            raise ValueError("The other jobs on this route changed. Review the board again.")
        for row in plan:
            job = jobs.get(row["job"])
            if not job or job_signature(job) != row["signature"]:
                raise ValueError("A ticket or crew changed after review. Review the board again.")
            visit = next((v for v in [primary_visit(job), *job.get("schedule_visits", [])]
                          if v["id"] == row["visit"]), None)
            if not visit or visit != row["expected"]:
                raise ValueError("A visit changed after review. Review the board again.")
            updates = self._visit_updates(job, visit["id"], row["fields"], row["expected"])
            if row.get("from_open_work") and visit["id"] == "primary":
                updates["status"] = "Scheduled"
            if updates:
                self._apply_job_update(data, job["id"], {**updates, **editor})
                if row.get("from_open_work") and visit["id"] == "primary":
                    job["calendar_queue_placed_date"] = day
        data["board_operations"] = [*receipts[-255:], operation]
        self._save(data)

    @transactional
    def delete_job(self, job_id: str, *, pds=False) -> None:
        with self._lock:
            data = self._load()
        jobs = data["jobs"]
        removed: Optional[Dict[str, Any]] = None
        kept = []
        for j in jobs:
            if str(j.get("id")) == job_id and removed is None:
                if ((j.get("pds_register") or (pds and j.get("job_number") and (j.get("platform") or "pds")=="pds"))
                    and (j.get("kind") or "dispatch")=="dispatch") or any(
                    row.get("job_id")==job_id for row in data.get("job_log",{}).values()
                ):
                    raise ValueError("A Job Log ticket is permanent. Cancel or edit the dispatch to keep its number.")
                removed = j
                continue
            kept.append(j)
        data["jobs"] = kept

        if isinstance(removed, dict):
            deleted_legacy_ids = data.get("deleted_legacy_ids", [])
            if not isinstance(deleted_legacy_ids, list):
                deleted_legacy_ids = []
            removed_id = str(removed.get("id") or "")
            if removed_id and removed_id not in deleted_legacy_ids:
                legacy_jobs = _read_json(self.legacy_path, [])
                if isinstance(legacy_jobs, list) and any(str(x.get("id") or "") == removed_id for x in legacy_jobs if isinstance(x, dict)):
                    deleted_legacy_ids.append(removed_id)
            data["deleted_legacy_ids"] = deleted_legacy_ids

        self._save(data)

    @transactional
    def start_check_in(self, job_id: str, *, editor=None) -> Dict[str, Any]:
        with self._lock:
            data = self._load()
        jobs = data["jobs"]

        for i, j in enumerate(jobs):
            if str(j.get("id")) == job_id:
                j.setdefault("check_in", {})
                j["check_in"]["active"] = True
                j["check_in"]["started_at"] = _now_iso()
                j["check_in"]["stopped_at"] = None
                _touch_job(j, editor)
                jobs[i] = j
                self._save(data)
                return j
        raise KeyError("Job not found")

    @transactional
    def stop_check_in(self, job_id: str, *, editor=None) -> Dict[str, Any]:
        with self._lock:
            data = self._load()
        jobs = data["jobs"]

        for i, j in enumerate(jobs):
            if str(j.get("id")) == job_id:
                j.setdefault("check_in", {})
                j["check_in"]["active"] = False
                j["check_in"]["stopped_at"] = _now_iso()
                _touch_job(j, editor)
                jobs[i] = j
                self._save(data)
                return j
        raise KeyError("Job not found")

    @transactional
    def add_completion_form(self, job_id: str, payload: Dict[str, Any], *, command_id="", editor=None, assisting=False) -> Dict[str, Any]:
        with self._lock:
            data = self._load()
        jobs = data["jobs"]

        for i, j in enumerate(jobs):
            if str(j.get("id")) != job_id:
                continue

            signature = ""
            if command_id.startswith("field-"):
                signature = hashlib.sha256(json.dumps({k:v for k,v in payload.items() if k != "technician_id"}, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
            if command_id:
                prior = next((f for f in j.get("completion_forms", []) if f.get("moses_command") == command_id), None)
                if prior:
                    if signature:
                        if prior.get("field_request_hash"):
                            changed = prior["field_request_hash"] != signature
                        else:
                            # Earlier mobile forms have no hash. Their saved text
                            # and times still identify a retry with edited notes.
                            fields = ("time_in", "time_out", "technician_name", "tech_notes", "parts_used",
                                      "recommendations", "parts_required", "door_location", "additional_recommendations")
                            changed = any(str(payload[k] or "").strip() != str(prior.get(k) or "").strip()
                                          for k in fields if k in payload)
                        if changed:
                            raise FieldFormConflict("The original form was already saved. Open it on the ticket to apply these changes.")
                    return prior
            form_id = uuid.uuid4().hex
            form_date = str(payload.get("date") or payload.get("form_date") or "").strip()
            if not form_date:
                raise ValueError("Date is required")
            technician_name = str(payload.get("technician_name") or "").strip()
            if not technician_name:
                raise ValueError("Technician is required")
            door_type = str(payload.get("door_type") or "").strip()
            if not door_type:
                raise ValueError("Door type is required")
            if door_type and door_type not in DOOR_TYPES:
                door_type = "Other"

            time_in = str(payload.get("time_in") or "").strip()
            time_out = str(payload.get("time_out") or "").strip()
            if not time_in:
                raise ValueError("Time In is required")
            if not time_out:
                raise ValueError("Time Out is required")

            def round_half(x: float) -> float:
                return round(x * 2) / 2.0

            calculated_time_hours = _visit_hours(time_in, time_out)

            kind = paperwork.form_kind(j)
            requested_kind = payload.get("form_kind") or kind
            if requested_kind != kind and not any(v["date"] == form_date and v["form_kind"] == requested_kind for v in j.get("paperwork_visits", [])):
                raise ValueError("The ticket changed. Reopen the form for this visit.")
            time_hours = calculated_time_hours if requested_kind == "completion" else payload.get("time_onsite_hours")
            try:
                time_hours_f = float(time_hours) if time_hours is not None and str(time_hours).strip() != "" else None
            except Exception:
                time_hours_f = None
            if time_hours_f is not None:
                time_hours_f = max(0.0, round_half(time_hours_f))
            if requested_kind == "completion" and time_hours_f is None:
                raise ValueError("Time onsite is required")
            rollup_includes_lunch = bool(payload.get("rollup_includes_lunch", False))
            rollup_adjusted_hours = time_hours_f
            if str(door_type or "").strip().lower() == "roll up" and rollup_includes_lunch and rollup_adjusted_hours is not None:
                rollup_adjusted_hours = max(0.0, round_half(float(rollup_adjusted_hours) - 0.5))

            has_recommendation = requested_kind == "recommendation" and j.get("kind") == "sales_lead"
            ready_to_quote = has_recommendation or bool(payload.get("ready_to_quote", False))
            old_status = str(j.get("status") or "")
            status_update = _normalize_status(payload.get("status_update"), old_status or "Dispatch")
            if has_recommendation and old_status in {"New","Sales Lead","Dispatch","Scheduled","In Progress"}:
                j["status"] = "Quote"
            elif not has_recommendation and requested_kind == kind and status_update in STATUSES:
                j["status"] = status_update

            if old_status == "Quote Sent" and str(j.get("status") or "") in {"Dispatch", "Parts on Order", "Complete/Quote", "Complete", "Done"}:
                j["approved"] = True
                j["approved_at"] = _now_iso()
            self._append_status_history(j, old_status, str(j.get("status") or ""))
            self._backfill_approved(j)

            form = {
                "form_kind": requested_kind,
                "door_record_mode": payload.get("door_record_mode") or "auto",
                "id": form_id,
                "date": form_date,
                "created_at": _now_iso(),
                "updated_at": _now_iso(),
                "technician_name": technician_name,
                "door_type": door_type,
                "door_location": str(payload.get("door_location") or "").strip(),
                "time_in": time_in,
                "time_out": time_out,
                "tech_notes": str(payload.get("tech_notes") or "").strip(),
                "parts_used": str(payload.get("parts_used") or "").strip(),
                "additional_recommendations": str(payload.get("additional_recommendations") or "").strip(),
                "recommendations": str(payload.get("recommendations") or "").strip(),
                "parts_required": str(payload.get("parts_required") or "").strip(),
                "time_required": str(payload.get("time_required") or "").strip(),
                "ready_to_quote": ready_to_quote,
                "time_onsite_hours": time_hours_f,
                "rollup_includes_lunch": rollup_includes_lunch,
                "rollup_adjusted_hours": rollup_adjusted_hours,
                "status_update": j.get("status"),
                "attachments": [],
            }

            if payload.get("technician_id"):
                form["technician_id"] = payload["technician_id"]
            if assisting:
                form["assisted_on_site"] = True
                form["attested_by_user_id"] = (editor or {}).get("last_modified_by", "")
            j.setdefault("completion_forms", [])
            if command_id:
                form["moses_command"] = command_id
            if signature:
                form["field_request_hash"] = signature
            j["completion_forms"].append(form)
            routing.route_job(self, data, j)

            _touch_job(j, editor)
            jobs[i] = j
            self._save(data)
            return form

        raise KeyError("Job not found")

    @transactional
    def update_completion_form(self, job_id: str, form_id: str, payload: Dict[str, Any], *, editor=None) -> Dict[str, Any]:
        with self._lock:
            data = self._load()
        jobs = data["jobs"]

        for i, j in enumerate(jobs):
            if str(j.get("id")) != job_id:
                continue

            forms = j.get("completion_forms", [])
            if not isinstance(forms, list):
                forms = []
                j["completion_forms"] = forms

            for fi, f in enumerate(forms):
                if str(f.get("id")) != form_id:
                    continue

                if payload.get("_field_edit"):
                    from app.services.pds_job_visibility import field_update
                    payload = field_update(f, payload)
                if "technician_name" in payload and payload["technician_name"] != f.get("technician_name"):
                    f.pop("technician_id", None)
                    f.pop("employee_id", None)
                if payload.get("technician_id"):
                    f["technician_id"] = payload["technician_id"]
                previously_timed = bool(f.get("time_in") and f.get("time_out"))
                if "date" in payload or "form_date" in payload:
                    day = str(payload.get("date", payload.get("form_date")) or "").strip()
                    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
                        raise ValueError("Enter a valid work date.")
                    datetime.strptime(day, "%Y-%m-%d")
                    payload = {**payload, "date": day}
                    if "form_date" in f:
                        f["form_date"] = day

                for k in [
                    "date",
                    "technician_name",
                    "door_type",
                    "door_location",
                    "time_in",
                    "time_out",
                    "tech_notes",
                    "parts_used",
                    "additional_recommendations",
                    "recommendations",
                    "parts_required",
                    "time_required",
                ]:
                    if k in payload:
                        f[k] = str(payload.get(k) or "").strip()

                if isinstance(payload.get("parts_order"), dict):
                    f["parts_order"] = payload["parts_order"]
                if "ready_to_quote" in payload:
                    f["ready_to_quote"] = bool(payload.get("ready_to_quote", False))

                has_times = bool(f.get("time_in") and f.get("time_out"))
                editing_time = "time_in" in payload or "time_out" in payload
                if editing_time and not has_times and (previously_timed or f.get("time_in") or f.get("time_out")):
                    raise ValueError("Enter both Time In and Time Out.")
                if editing_time and has_times:
                    hours = _visit_hours(f["time_in"], f["time_out"])
                    if j.get("kind") != "sales_lead":
                        f["time_onsite_hours"] = hours
                if "time_onsite_hours" in payload and (not has_times or j.get("kind") == "sales_lead"):
                    try:
                        x = float(payload.get("time_onsite_hours"))
                        f["time_onsite_hours"] = max(0.0, round(x * 2) / 2.0)
                    except Exception:
                        pass
                if "rollup_includes_lunch" in payload:
                    f["rollup_includes_lunch"] = bool(payload.get("rollup_includes_lunch", False))
                if str(f.get("door_type") or "").strip().lower() == "roll up":
                    try:
                        base_hours = float(f.get("time_onsite_hours") or 0)
                        f["rollup_adjusted_hours"] = max(0.0, round((base_hours - (0.5 if bool(f.get("rollup_includes_lunch")) else 0.0)) * 2) / 2.0)
                    except Exception:
                        pass

                old_status = str(j.get("status") or "")

                recommendation = j.get("kind")=="sales_lead" and f.get("form_kind","recommendation")=="recommendation"
                if recommendation:
                    f["ready_to_quote"] = True
                    if old_status in {"New","Sales Lead","Dispatch","Scheduled","In Progress"}:
                        j["status"]="Quote"
                        f["status_update"]="Quote"
                elif "status_update" in payload:
                    st = _normalize_status(payload.get("status_update"), str(j.get("status") or "Dispatch"))
                    if st in STATUSES and payload.get("status_update"):
                        j["status"] = st
                        f["status_update"] = st

                if old_status == "Quote Sent" and str(j.get("status") or "") in {"Dispatch", "Parts on Order"}:
                    j["approved"] = True
                    j["approved_at"] = _now_iso()
                self._append_status_history(j, old_status, str(j.get("status") or ""))

                f["updated_at"] = _now_iso()
                forms[fi] = f

                _touch_job(j, editor)
                routing.route_job(self, data, j)
                jobs[i] = j
                self._save(data)
                return f

        raise KeyError("Completion form not found")

    @transactional
    def add_job_attachments(self, job_id: str, files: List[Tuple[str, bytes]], *, editor=None) -> List[Dict[str, Any]]:
        with self._lock:
            data = self._load()
        jobs = data["jobs"]

        for i, j in enumerate(jobs):
            if str(j.get("id")) != job_id:
                continue

            saved_meta: List[Dict[str, Any]] = []
            job_dir = self.upload_root / job_id / "job"
            job_dir.mkdir(parents=True, exist_ok=True)

            j.setdefault("attachments", [])
            for (filename, content) in files:
                safe = filename.replace("/", "_").replace("\\", "_")
                if not safe or safe in {".", ".."}:
                    raise ValueError("Choose a file with a filename.")
                dest = job_dir / safe
                suffix = 1
                while dest.exists() or any(f.get("filename") == dest.name for f in j["attachments"]):
                    suffix += 1
                    dest = job_dir / f"{Path(safe).stem}-{suffix}{Path(safe).suffix}"
                dest.write_bytes(content)
                meta = {"attachment_id": uuid.uuid4().hex, "filename": dest.name, "path": str(dest), "bytes": len(content), "created_at": _now_iso()}
                j["attachments"].append(meta)
                saved_meta.append(meta)

            _touch_job(j, editor)
            jobs[i] = j
            self._save(data)
            return saved_meta

        raise KeyError("Job not found")

    @transactional
    def remove_attachment(self, job_id, attachment_id, form_id=None, *, editor=None, can_edit):
        data = self._load()
        job = next((j for j in data["jobs"] if str(j["id"]) == job_id), None)
        if not job or not can_edit(job):
            raise KeyError("Attachment not found")
        owner = job if form_id is None else next((f for f in job.get("completion_forms", [])
                                                   if f.get("id") == form_id), None)
        files = (owner or {}).get("attachments") or []
        file = next((f for f in files if f.get("attachment_id") == attachment_id), None)
        if file is None:
            raise KeyError("Attachment not found")
        files.remove(file)
        _touch_job(job, editor)
        if owner is not job:
            owner["updated_at"] = job["updated_at"]
        self._save(data)
        # Old camera uploads sometimes share a filename and therefore the same file.
        name = file.get("filename")
        directory = self.upload_root / job_id
        directory = directory / "job" if form_id is None else directory / "completion" / form_id
        if (name and Path(name).name == name and name not in {".", ".."}
                and directory.resolve().is_relative_to(self.upload_root.resolve())
                and not any(f.get("filename") == name for f in files)):
            (directory / name).unlink(missing_ok=True)

    @transactional
    def add_completion_attachments(self, job_id: str, form_id: str, files: List[Tuple[str, bytes]], *, upload_key="", editor=None) -> List[Dict[str, Any]]:
        with self._lock:
            data = self._load()
        jobs = data["jobs"]

        for i, j in enumerate(jobs):
            if str(j.get("id")) != job_id:
                continue

            forms = j.get("completion_forms", [])
            if not isinstance(forms, list):
                raise KeyError("Completion form not found")

            for fi, f in enumerate(forms):
                if str(f.get("id")) != form_id:
                    continue

                saved_meta: List[Dict[str, Any]] = []
                form_dir = self.upload_root / job_id / "completion" / form_id
                form_dir.mkdir(parents=True, exist_ok=True)

                attachments = f.setdefault("attachments", [])
                added = False
                for filename, content in files:
                    name = Path(filename.replace("\\", "/")).name
                    if not name or name in {".", ".."}:
                        raise ValueError("Choose a file with a filename.")
                    digest = hashlib.sha256(content).hexdigest()
                    prior = next((a for a in attachments if upload_key and a.get("upload_key") == upload_key), None)
                    if prior:
                        if prior.get("sha256") != digest:
                            raise ValueError("The photo request was already used for a different file.")
                        saved_meta.append(prior)
                        continue
                    dest = form_dir / name
                    # Previously saved photos can have the same camera filename.
                    index = 1
                    while dest.exists():
                        prior = next((a for a in attachments if a.get("filename") == dest.name), None)
                        if prior and dest.stat().st_size == len(content):
                            fingerprint = prior.get("sha256") or hashlib.sha256(dest.read_bytes()).hexdigest()
                            if fingerprint == digest:
                                break
                        index += 1
                        dest = form_dir / f"{Path(name).stem}-{index}{Path(name).suffix}"
                    else:
                        with tempfile.NamedTemporaryFile(dir=form_dir, delete=False) as tmp:
                            tmp_path = Path(tmp.name)
                        try:
                            tmp_path.write_bytes(content)
                            tmp_path.replace(dest)
                        finally:
                            tmp_path.unlink(missing_ok=True)
                        prior = {"attachment_id": uuid.uuid4().hex, "filename": dest.name, "path": str(dest), "bytes": len(content),
                                 "sha256": digest, "created_at": _now_iso()}
                        if upload_key:
                            prior["upload_key"] = upload_key
                        attachments.append(prior)
                        added = True
                    saved_meta.append(prior)
                if not added:
                    return saved_meta

                f["updated_at"] = _now_iso()
                forms[fi] = f

                _touch_job(j, editor)
                jobs[i] = j
                self._save(data)
                return saved_meta

        raise KeyError("Completion form not found")

    @transactional
    def query_jobs(
        self,
        date: Optional[str] = None,
        status: Optional[str] = None,
        q: Optional[str] = None,
        limit: int = 200,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        include_visits: bool = False,
    ) -> List[Dict[str, Any]]:
        jobs = self.list_jobs()
        if include_visits:
            jobs = list(scheduled_visits(jobs, calendar_only=True))

        if date_from:
            jobs = [j for j in jobs if str(j.get("date") or "") >= date_from]
        if date_to:
            jobs = [j for j in jobs if str(j.get("date") or "") <= date_to]

        if date:
            jobs = [j for j in jobs if str(j.get("date")) == date]

        if status:
            jobs = [j for j in jobs if str(j.get("status")) == status]

        if q:
            s = q.strip().lower()

            def hit(j: Dict[str, Any]) -> bool:
                hay = " | ".join([
                    str(j.get("job_number", "")),
                    str(j.get("customer", "")),
                    str(j.get("address", "")),
                    str(j.get("estimate_number", "")),
                    str(j.get("invoice_number", "")),
                    str(j.get("po_number", "")),
                    str(j.get("contact", "")),
                    str(j.get("phone", "")),
                    str(j.get("cell_phone", "")),
                    str(j.get("email", "")),
                    str(j.get("job_notes", "")),
                    str(j.get("office_notes", "")),
                ]).lower()
                if s in hay:
                    return True

                for f in (j.get("completion_forms") or []):
                    if s in str(f.get("technician_name", "")).lower():
                        return True
                    if s in str(f.get("tech_notes", "")).lower():
                        return True
                    if s in str(f.get("recommendations", "")).lower():
                        return True
                return False

            jobs = [j for j in jobs if hit(j)]

        return jobs[: max(1, min(int(limit), 10000))]
