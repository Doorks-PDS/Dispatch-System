from __future__ import annotations

import json
import re
import threading
from copy import deepcopy
from datetime import datetime, timezone
from uuid import uuid4

from app.services.file_transaction import transactional
from app.services.storage import get_writable_data_dir


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class DoorLogsStore:
    def __init__(self, project_root):
        self.path = get_writable_data_dir(project_root) / "door_logs.json"
        self._lock = threading.RLock()
        if not self.path.exists():
            self.save([])

    @transactional
    def load(self):
        with self._lock:
            try:
                data = json.loads(self.path.read_text())
            except FileNotFoundError:
                data = []
            if not isinstance(data, list):
                raise ValueError("Door records could not be read.")
            changed = False
            for item in data:
                if not isinstance(item, dict):
                    continue
                if not isinstance(item.get("history"), list):
                    item["history"] = []
                    changed = True
            if changed:
                self.save(data)
            return deepcopy(data)

    @transactional
    def save(self, data):
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(self.path.suffix + ".tmp")
            tmp.write_text(json.dumps(data, indent=2))
            tmp.replace(self.path)

    @transactional
    def create(self, log):
        with self._lock:
            data = self.load()
            item = deepcopy(log or {})
            item["id"] = uuid4().hex
            item.setdefault("history", [])
            item.setdefault("created_at", _now_iso())
            item["updated_at"] = _now_iso()
            data.append(item)
            self.save(data)
            return deepcopy(item)

    @transactional
    def update(self, log_id, updates):
        with self._lock:
            data = self.load()
            updated = None
            for item in data:
                if item.get("id") == log_id:
                    original_history = item.get("history") if isinstance(item.get("history"), list) else []
                    if item.get("compiled_opening"):
                        item.pop("compiled_opening")
                    item.update(deepcopy(updates or {}))
                    if "history" not in (updates or {}):
                        item["history"] = original_history
                    item["updated_at"] = _now_iso()
                    updated = deepcopy(item)
                    break
            if updated is None:
                raise KeyError(f"Door record not found: {log_id}")
            self.save(data)
            return updated

    @transactional
    def append_history(self, log_id, history_entry):
        with self._lock:
            data = self.load()
            updated = None
            for item in data:
                if item.get("id") != log_id:
                    continue
                history = item.get("history") if isinstance(item.get("history"), list) else []
                entry = deepcopy(history_entry or {})
                entry.setdefault("id", uuid4().hex)
                entry.setdefault("created_at", _now_iso())

                source_key = str(entry.get("source_key") or "").strip()
                duplicate = None
                if source_key:
                    duplicate = next((row for row in history if str(row.get("source_key") or "") == source_key), None)
                if duplicate is not None:
                    entry["id"] = duplicate.get("id") or entry["id"]
                    entry["created_at"] = duplicate.get("created_at") or entry["created_at"]
                    duplicate.update(entry)
                else:
                    history.append(entry)

                item["history"] = history
                if entry.get("date","") >= str(item.get("last_service_date") or ""):
                    for source, target in (("date","last_service_date"),("technician","last_technician"),
                                           ("job_number","job_number"),("summary","work_performed"),
                                           ("summary","repairs"),("recommendations","additional_recommendations"),
                                           ("door_location","door_location"),("door_type","door_type")):
                        if entry.get(source):
                            item[target] = entry[source]
                    if entry.get("recommendations") or entry.get("ready_to_quote"):
                        item["needs_follow_up"] = True
                    if entry.get("recommendations"):
                        item["has_recommendations"] = True
                item["updated_at"] = _now_iso()
                updated = deepcopy(item)
                break
            if updated is None:
                raise KeyError(f"Door record not found: {log_id}")
            self.save(data)
            return updated

    @transactional
    def attach_photo(self, log_id, content, extension, filename, author):
        from hashlib import sha256
        from pathlib import Path
        digest = sha256(content).hexdigest()
        with self._lock:
            records = self.load()
            item = next((r for r in records if r.get("id") == log_id), None)
            if item is None:
                raise KeyError(log_id)
            photos = item.setdefault("photos", [])
            if any(p.get("id") == digest for p in photos):
                return item
            folder = self.path.parent / "door_photos" / log_id
            folder.mkdir(parents=True, exist_ok=True)
            target = folder / (digest + extension)
            target.write_bytes(content)
            photos.append({"id":digest, "extension":extension, "name":Path(filename).name[:160],
                           "added_at":_now_iso(), "added_by":author})
            item["updated_at"] = _now_iso()
            try:
                self.save(records)
            except Exception:
                target.unlink(missing_ok=True)
                raise
            return deepcopy(item)

    @transactional
    def delete(self, log_id):
        with self._lock:
            data = self.load()
            from app.services.pds_door_compilation import remember_removed_sources
            for item in data:
                if item.get("id") == log_id:
                    remember_removed_sources(self, item)
            filtered = [item for item in data if item.get("id") != log_id]
            self.save(filtered)
            if len(filtered) != len(data) and re.fullmatch(r"[0-9a-f]{32}", log_id):
                from shutil import rmtree
                rmtree(self.path.parent / "door_photos" / log_id, ignore_errors=True)
