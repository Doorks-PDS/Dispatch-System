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
        return self.record_sick_batch([{"id":employee_id,"name":name}], start, end, actor, approved=approved)[0]

    @transactional
    def record_sick_batch(self, people, start, end, actor, *, approved):
        data = self._load()
        results = [self._sick_entry(data, person["id"], person["name"], start, end, actor, approved) for person in people]
        if any(changed for _, changed in results):
            self._save(data)
        return results

    @transactional
    def set_sick_pto(self, item_id, hours, revision, actor):
        from datetime import date
        from fastapi import HTTPException
        data=self._load()
        row=next((r for r in data['items'] if r.get('id')==item_id and r.get('reason')=='sick' and (r.get('platform') or 'pds')=='pds'),None)
        if not row:raise HTTPException(404,'Sick request unavailable.')
        if row.get('updated_at','')!=revision or row.get('status') not in ('approved','pending'):
            raise HTTPException(409,'The absence changed. Reopen payroll before saving.')
        span=(date.fromisoformat(row.get('end_date') or row['start_date'])-date.fromisoformat(row['start_date'])).days+1
        if hours<0 or hours>24*span:raise HTTPException(422,'PTO hours exceed the duration of this absence.')
        old=row.get('pto_hours',0) if row.get('use_pto') else 0
        if old!=hours:
            row.update(pto_hours=hours,use_pto=bool(hours),updated_at=_now_iso())
            row.setdefault('pto_history',[]).append(dict(previous=old,hours=hours,actor=actor,at=row['updated_at']))
            self._save(data)
        return {'ok':True}

    def _sick_entry(self, data, employee_id, name, start, end, actor, approved):
        status = "approved" if approved else "pending"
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
            if row.get("reason") == "sick" and first == start and last == end:
                if approved and row["status"] == "pending":
                    row.update(status="approved", approved_by=actor, updated_at=_now_iso())
                    return row, True
                return row, False
            raise ValueError("This employee already has time off in that range. Review the existing request.")
        item = self._new_item({"employee_name": name, "start_date": start, "end_date": end,
                               "notes": "Out sick", "emergency": True, "status": status})
        item.update(employee_id=employee_id, reason="sick", requested_by=actor)
        if approved:
            item["approved_by"] = actor
        data["items"].append(item)
        return item, True

    def list_items(self, employee_name: str = "", status: str = "", limit: int = 500, *, exact_owner: bool = False,
                   calendar_range: Optional[tuple[str, str]] = None) -> List[Dict[str, Any]]:
        from app.services.pds_absence_views import holiday_requests, sibling_items
        items = self._load()["items"] + list(holiday_requests(sibling_items(self.path, "time_cards.json")))
        out: List[Dict[str, Any]] = []
        emp = employee_name.strip().lower()
        stat = status.strip().lower()
        for item in items:
            if not isinstance(item, dict):
                continue
            name = str(item.get("employee_name") or "").strip().lower()
            if (exact_owner and (not emp or emp != name)) or (emp and emp not in name):
                continue
            if stat and stat != str(item.get("status") or "").lower():
                continue
            if calendar_range:
                start = str(item.get("start_date") or "")
                end = str(item.get("end_date") or start)
                if not start or start > calendar_range[1] or end < calendar_range[0]:
                    continue
            out.append(item)
        if calendar_range:
            return out
        today = datetime.now(ZoneInfo("America/Los_Angeles")).date().isoformat()
        upcoming = [row for row in out if (row.get("end_date") or row.get("start_date") or "") >= today]
        past = [row for row in out if (row.get("end_date") or row.get("start_date") or "") < today]
        upcoming.sort(key=lambda row: (row.get("start_date") or "", row.get("created_at") or ""))
        past.sort(key=lambda row: (row.get("end_date") or row.get("start_date") or "", row.get("created_at") or ""), reverse=True)
        out = upcoming + past
        return out[: max(1, min(limit, 5000))]

    @staticmethod
    def _new_item(payload: Dict[str, Any]) -> Dict[str, Any]:
        if payload.get("use_pto") and not float(payload.get("pto_hours") or 0) > 0:
            raise ValueError("Enter the requested PTO hours.")
        return {
            "id": uuid.uuid4().hex[:12],
            "employee_name": str(payload.get("employee_name") or "").strip(),
            "start_date": str(payload.get("start_date") or "").strip(),
            "end_date": str(payload.get("end_date") or payload.get("start_date") or "").strip(),
            "notes": str(payload.get("notes") or "").strip(),
            "emergency": bool(payload.get("emergency", False)),
            "use_pto": bool(payload.get("use_pto", False)),
            "pto_hours": float(payload.get("pto_hours") or 0) if payload.get("use_pto") else 0,
            "status": str(payload.get("status") or "pending").strip().lower() or "pending",
            "created_at": _now_iso(),
            "updated_at": _now_iso(),
        }

    @transactional
    def create_item(self, payload: Dict[str, Any], *, operation_id: str = "") -> Dict[str, Any]:
        data = self._load()
        if operation_id:
            for existing in data["items"]:
                if existing.get("moses_operation")==operation_id:
                    return existing
                if (existing.get("employee_name","").casefold()==payload["employee_name"].casefold()
                    and existing.get("status") in {"pending","approved"}
                    and existing.get("start_date","")<=payload["end_date"]
                    and (existing.get("end_date") or existing.get("start_date",""))>=payload["start_date"]):
                    raise ValueError("You already have a request overlapping these dates. Review Time Off.")
        item = self._new_item(payload)
        if operation_id:
            item["moses_operation"]=operation_id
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
            if payload.get("use_pto") is not None or payload.get("pto_hours") is not None:
                updated["use_pto"] = bool(payload.get("use_pto", updated.get("use_pto")))
                updated["pto_hours"] = float(payload.get("pto_hours", updated.get("pto_hours")) or 0) if updated["use_pto"] else 0
                if updated["use_pto"] and updated["pto_hours"] <= 0:
                    raise ValueError("Enter the requested PTO hours.")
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
