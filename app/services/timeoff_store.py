from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from pathlib import Path
from typing import Any, Dict, List, Optional
from app.services.file_transaction import atomic_write_text, transactional
from app.services.storage import bootstrap_data_file


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class TimeOffStore:
    project_root: Path | str

    def __post_init__(self) -> None:
        self.project_root = Path(self.project_root)
        self.path = bootstrap_data_file(self.project_root, "timeoff_requests.json")
        self._ensure()

    @transactional
    def _ensure(self) -> None:
        if not self.path.exists():
            self._save({"version": 1, "items": []})

    def _load(self) -> Dict[str, Any]:
        data = json.loads(self.path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("items"), list):
            raise ValueError("Time off records could not be read")
        return data

    def _save(self, data: Dict[str, Any]) -> None:
        atomic_write_text(self.path, json.dumps(data, indent=2, ensure_ascii=False))

    @transactional
    def record_sick(self, employee_id, name, start, end, actor, *, approved=True):
        status = "approved" if approved else "pending"
        data = self._load()
        for row in data["items"]:
            if not isinstance(row, dict):
                continue
            same_employee = (row.get("employee_id") == employee_id if row.get("employee_id")
                             else str(row.get("employee_name") or "").strip().casefold() == name.casefold())
            if not same_employee or row.get("status") not in {"approved", "pending"}:
                continue
            first = str(row.get("start_date") or "")
            last = str(row.get("end_date") or first)
            if last < start or first > end:
                continue
            if (row.get("reason") == "sick" and row.get("status") == status
                    and first == start and last == end):
                return row, False
            raise ValueError("This employee already has time off in that range. Review the existing request.")
        item = self._new_item({"employee_name": name, "start_date": start, "end_date": end,
                               "notes": "Out sick", "emergency": True, "status": status})
        item.update(employee_id=employee_id, reason="sick", requested_by=actor)
        if approved:
            item["approved_by"] = actor
        data["items"].append(item)
        self._save(data)
        return item, True

    def list_items(self, employee_name: str = "", status: str = "", limit: int = 500) -> List[Dict[str, Any]]:
        items = self._load().get("items", [])
        out: List[Dict[str, Any]] = []
        emp = employee_name.strip().lower()
        stat = status.strip().lower()
        for item in items:
            if not isinstance(item, dict):
                continue
            if emp and emp not in str(item.get("employee_name") or "").lower():
                continue
            if stat and stat != str(item.get("status") or "").lower():
                continue
            out.append(item)
        today = datetime.now(ZoneInfo("America/Los_Angeles")).date().isoformat()
        upcoming = [row for row in out if (row.get("end_date") or row.get("start_date") or "") >= today]
        past = [row for row in out if (row.get("end_date") or row.get("start_date") or "") < today]
        upcoming.sort(key=lambda row: (row.get("start_date") or "", row.get("created_at") or ""))
        past.sort(key=lambda row: (row.get("end_date") or row.get("start_date") or "", row.get("created_at") or ""), reverse=True)
        out = upcoming + past
        return out[: max(1, min(limit, 5000))]

    @staticmethod
    def _new_item(payload: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "id": uuid.uuid4().hex[:12],
            "employee_name": str(payload.get("employee_name") or "").strip(),
            "start_date": str(payload.get("start_date") or "").strip(),
            "end_date": str(payload.get("end_date") or payload.get("start_date") or "").strip(),
            "notes": str(payload.get("notes") or "").strip(),
            "emergency": bool(payload.get("emergency", False)),
            "status": str(payload.get("status") or "pending").strip().lower() or "pending",
            "created_at": _now_iso(),
            "updated_at": _now_iso(),
        }

    @transactional
    def create_item(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        data = self._load()
        item = self._new_item(payload)
        data["items"].append(item)
        self._save(data)
        return item

    @transactional
    def update_item(self, item_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        data = self._load()
        items = data.get("items", [])
        for idx, item in enumerate(items):
            if str(item.get("id") or "") != str(item_id):
                continue
            updated = dict(item)
            if payload.get("employee_name") and payload["employee_name"].strip() != item.get("employee_name"):
                updated.pop("employee_id", None)
            for key in ["employee_name", "start_date", "end_date", "notes", "status"]:
                if key in payload and payload[key] is not None:
                    updated[key] = str(payload[key]).strip()
            if "emergency" in payload and payload["emergency"] is not None:
                updated["emergency"] = bool(payload["emergency"])
            updated["status"] = str(updated.get("status") or "pending").lower()
            updated["updated_at"] = _now_iso()
            items[idx] = updated
            data["items"] = items
            self._save(data)
            return updated
        raise KeyError("Time off request not found")

    @transactional
    def delete_item(self, item_id: str) -> None:
        data = self._load()
        items = data.get("items", [])
        kept = [x for x in items if str(x.get("id") or "") != str(item_id)]
        if len(kept) == len(items):
            raise KeyError("Time off request not found")
        data["items"] = kept
        self._save(data)
