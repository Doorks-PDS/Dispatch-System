from __future__ import annotations
 
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from app.services.file_transaction import transactional, atomic_write_text
from app.services.storage import bootstrap_data_file
 
 
def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()
 
 
def _read_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError("Time cards could not be read") from exc
 
 
def _write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path,json.dumps(obj, indent=2, ensure_ascii=False))
 
 
class TimeCardsStore:
    """
    Backend-persisted time cards.
    Saved to data/time_cards.json
    """
    def __init__(self, project_root: Path):
        self.project_root = project_root
        self.path = bootstrap_data_file(self.project_root, "time_cards.json")
        self._ensure()
 
    @transactional
    def _ensure(self) -> None:
        if not self.path.exists():
            _write_json(self.path, {"version":1, "items":[]})
            return
        data=_read_json(self.path,None)
        if not isinstance(data,dict) or not isinstance(data.get("items"),list):
            raise ValueError("Time cards could not be read")

    @staticmethod
    def belongs_to(card, person, login_name):
        if card.get("employee_id"):
            return card["employee_id"] == person["id"]
        name = str(card.get("technician_name") or card.get("employee_name") or card.get("employee") or "").strip().casefold()
        return bool(name) and name in {person["name"].casefold(), login_name.strip().casefold()}

    def get(self, item_id):
        self._ensure()
        items = _read_json(self.path, {"items": []})["items"]
        return next((row for row in items if row.get("id") == item_id), None)

    @transactional
    def set_pay_basis(self, item_id, basis, expected, actor, approved=None):
        from fastapi import HTTPException
        data=_read_json(self.path, {"items":[]})
        card=next((c for c in data["items"] if c.get("id")==item_id and (c.get("platform") or "pds")=="pds"),None)
        if not card:raise HTTPException(404,"Timecard unavailable")
        if expected != str(card.get("pay_basis_version",""))+"|"+str(card.get("updated_at","")):
            raise HTTPException(409,"Timecard changed. Reopen the payroll detail.")
        old=card.get("pay_basis","standard")
        approval_changed=approved is not None and bool(card.get("supervisor_approved"))!=approved
        if approval_changed:
            from app.routers.timecards import validate_second_meal
            validate_second_meal(card)
        if old!=basis or approval_changed:
            at=_now_iso()
            card.update(pay_basis=basis,pay_basis_version=uuid.uuid4().hex,updated_at=at)
            if old!=basis:
                card.setdefault("pay_basis_history",[]).append(dict(previous=old,value=basis,at=at,actor=actor["id"]))
            if approval_changed:
                card.update(supervisor_approved=approved,supervisor_approved_at=at if approved else "")
            _write_json(self.path,data)
        return {"ok":True}

    def payroll_items(self):
        self._ensure()
        return json.loads(self.path.read_text(encoding="utf-8"))["items"]

    def list(self, technician: Optional[str] = None, month: Optional[str] = None, limit: int = 500, *, owner=None, login_name="", daily=False) -> List[Dict[str, Any]]:
        self._ensure()
        data = _read_json(self.path, {"items": []})
        items = data.get("items", [])
        if not isinstance(items, list):
            return []
 
        from app.services.pds_absence_views import sick_timecards, sibling_items
        items = items + list(sick_timecards(sibling_items(self.path, "timeoff_requests.json"), month))
        out = [r for r in items if self.belongs_to(r, owner, login_name)] if owner else items[:]
        if technician:
            t = technician.strip().lower()
            out = [x for x in out if t in str(x.get("technician_name", "")).lower()]
 
        # month = "YYYY-MM"
        if month:
            out = [x for x in out if str(x.get("date", "")).startswith(month)]
 
        if daily:
            from app.services.pds_daily_hours import decorate
            out = decorate(out)
        out.sort(key=lambda x: str(x.get("date", "")) + str(x.get("created_at", "")), reverse=True)
        return out[: max(1, min(int(limit), 2000))]
 
    @transactional
    def create(self, payload: Dict[str, Any], *, operation_id: str = "") -> Dict[str, Any]:
        self._ensure()
        data = _read_json(self.path, {"items": []})
        items = data.get("items", [])
        if not isinstance(items, list):
            items = []
            data["items"] = items
 
        item = {
            "id": uuid.uuid4().hex,
            "created_at": _now_iso(),
            "updated_at": _now_iso(),
 
            "technician_name": str(payload.get("technician_name") or "").strip(),
            "date": str(payload.get("date") or "").strip(),  # YYYY-MM-DD
            "start_time": str(payload.get("start_time") or "").strip(),  # HH:MM
            "end_time": str(payload.get("end_time") or "").strip(),      # HH:MM
 
            "lunch_taken": bool(payload.get("lunch_taken", False)),
            "lunch_start": str(payload.get("lunch_start") or "").strip(),
            "lunch_end": str(payload.get("lunch_end") or "").strip(),
 
            "notes": str(payload.get("notes") or "").strip(),
            "use_pto": bool(payload.get("use_pto", False)),
            "pto_hours": float(payload.get("pto_hours") or 0),
            "is_holiday": bool(payload.get("is_holiday", False)),
            "holiday_hours": float(payload.get("holiday_hours") or 0),
            "double_time_hours": float(payload.get("double_time_hours") or payload.get("dt_hours") or 0),
            "is_rollup_timecard": bool(payload.get("is_rollup_timecard", False)),
            "rollup_hours": float(payload.get("rollup_hours") or 0),
            "supervisor_approved": bool(payload.get("supervisor_approved", False)),
            "supervisor_approved_at": str(payload.get("supervisor_approved_at") or "").strip(),
        }
 
        for key in ("employee_id", "entered_by_user_id", "entered_by_name"):
            if payload.get(key):
                item[key] = payload[key]
        for key in ("second_meal", "second_meal_start", "second_meal_end"):
            if payload.get(key) is not None:
                item[key] = payload[key]
        if payload.get("double_time_mode"):
            item["double_time_mode"] = payload["double_time_mode"]
        elif payload.get("employee_id"):
            item["double_time_mode"] = "manual" if item["double_time_hours"] else "ca_daily"
        if operation_id:
            for existing in items:
                if existing.get("moses_operation")==operation_id:
                    return existing
                person = {"id": item.get("employee_id"), "name": item["technician_name"]}
                if existing.get("date") == item["date"] and self.belongs_to(existing, person, item["technician_name"]):
                    raise ValueError(f"{item['technician_name']} already has a timecard on this date. Open Time Card to review it.")
            item["moses_operation"]=operation_id
        if item["holiday_hours"] or item["is_holiday"]:
            person = {"id":item.get("employee_id"), "name":item["technician_name"]}
            credited = self._holiday_on(items, person, item["date"])
            if credited:
                if not any(item[k] for k in ("start_time","end_time","pto_hours","double_time_hours","rollup_hours")):
                    return credited
                item.update(is_holiday=False, holiday_hours=0, holiday_covered_by=credited["id"])
        items.append(item)
        data["items"] = items
        _write_json(self.path, data)
        return item
 
    @classmethod
    def _holiday_on(cls, items, person, day, excluding=None):
        return next((c for c in items if c.get("id") != excluding and c.get("date")==day
                     and (c.get("holiday_hours") or c.get("is_holiday"))
                     and cls.belongs_to(c, person, person["name"])), None)

    @transactional
    def holiday_batch(self, people, days, hours, label, actor, operation_id, expected="", office=True):
        """Review and post a group as one atomic update to the ordinary payroll store."""
        import hashlib
        from fastapi import HTTPException

        self._ensure()
        data = _read_json(self.path, None)
        items = data["items"]
        batches = data.get("holiday_batches", {})
        spec = [sorted(p["id"] for p in people), days, hours, label, actor["id"], office]
        def digest(value):
            return hashlib.sha256(json.dumps(value, separators=(",", ":")).encode()).hexdigest()
        request_key = digest(spec)
        previous = batches.get(operation_id)
        if previous:
            if previous["request_key"] != request_key:
                raise HTTPException(409, "This holiday entry changed. Review it again.")
            return previous["receipt"]

        ids_by_name = {}
        for person in people:
            ids_by_name.setdefault(person["name"].strip().casefold(), []).append(person["id"])
        existing = {}
        for card in items:
            if card.get("date") not in days or not (card.get("is_holiday") or card.get("holiday_hours")):
                continue
            name = str(card.get("technician_name") or card.get("employee_name") or card.get("employee") or "").strip().casefold()
            owners = [card["employee_id"]] if card.get("employee_id") else ids_by_name.get(name, [])
            for owner in owners:
                if not card.get("employee_id") and len(owners)>1:
                    raise HTTPException(409, "Link the older holiday timecard to an employee before recording group pay.")
                key = (owner, card["date"])
                existing.setdefault(key, []).append(card)
        rows = []
        for day in days:
            for person in sorted(people, key=lambda p:p["id"]):
                previous_cards = existing.get((person["id"],day), [])
                primary = next((c for c in previous_cards if c.get("holiday_owner") == "office"),
                               previous_cards[0] if previous_cards else {})
                action = "create" if not primary else "covered"
                if office and primary and (primary.get("holiday_owner") != "office" or len(previous_cards)>1):
                    action = "absorb"
                before = sum(float(c.get("holiday_hours") or 0) for c in previous_cards)
                after = hours if action == "create" or (action == "absorb" and primary.get("holiday_owner") != "office") else float(primary.get("holiday_hours") or 0)
                rows.append(dict(employee_id=person["id"], name=person["name"], date=day,
                                 existing=before, hours=after, action=action, primary_id=primary.get("id"),
                                 prior_ids=[c["id"] for c in previous_cards]))
        revision = digest([request_key, rows])
        receipt = dict(batch_id=operation_id, rows=rows, new_cards=sum(r["action"]=="create" for r in rows),
                       net_hours=sum(r["hours"]-r["existing"] for r in rows), hours_per_day=hours,
                       revision=revision, posted=False)
        if not expected:
            return receipt
        if expected != revision:
            raise HTTPException(409, "Time cards or the selection changed. Review the updated totals.")
        now = _now_iso()
        for row in rows:
            if row["action"] == "covered":
                continue
            prior = existing.get((row["employee_id"], row["date"]), [])
            card = next((c for c in prior if c["id"] == row["primary_id"]), None)
            if card is None:
                card = dict(id=uuid.uuid4().hex, employee_id=row["employee_id"], technician_name=row["name"],
                            date=row["date"], start_time="", end_time="", lunch_taken=False, use_pto=False,
                            pto_hours=0, double_time_hours=0, notes=label, created_at=now,
                            entered_by_user_id=actor["id"], entered_by_name=actor.get("name") or actor.get("username",""))
                items.append(card)
            for other in prior:
                if other is not card:
                    other.update(is_holiday=False, holiday_hours=0, holiday_covered_by=card["id"], updated_at=now)
            card.update(employee_id=row["employee_id"], is_holiday=True, holiday_hours=row["hours"], holiday_label=label, holiday_batch_id=operation_id,
                        holiday_owner="office" if office else "self", supervisor_approved=False,
                        supervisor_approved_at="", updated_at=now)
        receipt["posted"] = True
        data.setdefault("holiday_batches", {})[operation_id] = dict(request_key=request_key, receipt=receipt)
        _write_json(self.path, data)
        return receipt

    @transactional
    def update(self, item_id: str, payload: Dict[str, Any], *, field_actor=False) -> Dict[str, Any]:
        self._ensure()
        data = _read_json(self.path, {"items": []})
        items = data.get("items", [])
        if not isinstance(items, list):
            items = []
            data["items"] = items
        for i, existing in enumerate(items):
            if str(existing.get("id")) == str(item_id):
                merged = dict(existing)
                merged.update({
                    "updated_at": _now_iso(),
                    "technician_name": str(payload.get("technician_name") or existing.get("technician_name") or "").strip(),
                    "date": str(payload.get("date") or existing.get("date") or "").strip(),
                    "start_time": str(payload.get("start_time", existing.get("start_time")) or "").strip(),
                    "end_time": str(payload.get("end_time", existing.get("end_time")) or "").strip(),
                    "lunch_taken": bool(payload.get("lunch_taken", existing.get("lunch_taken", False))),
                    "lunch_start": str(payload.get("lunch_start") or existing.get("lunch_start") or "").strip(),
                    "lunch_end": str(payload.get("lunch_end") or existing.get("lunch_end") or "").strip(),
                    "notes": str(payload.get("notes") or existing.get("notes") or "").strip(),
                    "use_pto": bool(payload.get("use_pto", existing.get("use_pto", False))),
                    "pto_hours": float(payload.get("pto_hours", existing.get("pto_hours", 0)) or 0),
                    "is_holiday": bool(payload.get("is_holiday", existing.get("is_holiday", False))),
                    "holiday_hours": float(payload.get("holiday_hours", existing.get("holiday_hours", 0)) or 0),
                    "double_time_hours": float(payload.get("double_time_hours", payload.get("dt_hours", existing.get("double_time_hours", existing.get("dt_hours", 0)))) or 0),
                    "is_rollup_timecard": bool(payload.get("is_rollup_timecard", existing.get("is_rollup_timecard", False))),
                    "rollup_hours": float(payload.get("rollup_hours", existing.get("rollup_hours", 0)) or 0),
                    "supervisor_approved": bool(payload.get("supervisor_approved", existing.get("supervisor_approved", False))),
                    "supervisor_approved_at": str(payload.get("supervisor_approved_at") or existing.get("supervisor_approved_at") or "").strip(),
                })
                for key in ("second_meal", "second_meal_start", "second_meal_end"):
                    if payload.get(key) is not None:
                        merged[key] = payload[key]
                if payload.get("double_time_mode"):
                    merged["double_time_mode"] = payload["double_time_mode"]
                if payload.get("employee_id"):
                    merged["employee_id"] = payload["employee_id"]
                if field_actor and existing.get("holiday_owner") == "office":
                    protected = ("employee_id", "technician_name", "date", "is_holiday", "holiday_hours")
                    if any(existing.get(k) != merged.get(k) for k in protected):
                        from fastapi import HTTPException
                        raise HTTPException(409, "Office holiday hours are already recorded. Ask the office to change them.")
                if merged.get("is_holiday") or merged.get("holiday_hours"):
                    person = {"id":merged.get("employee_id"), "name":merged["technician_name"]}
                    other = self._holiday_on(items,person,merged["date"],item_id)
                    if other:
                        from fastapi import HTTPException
                        raise HTTPException(409, "This employee already has holiday pay on that date.")
                items[i] = merged
                _write_json(self.path, data)
                return merged
        raise ValueError("Timecard no longer exists.")

    @transactional
    def delete(self, item_id: str, *, field_actor=False) -> None:
        self._ensure()
        if field_actor and (self.get(item_id) or {}).get("holiday_owner") == "office":
            from fastapi import HTTPException
            raise HTTPException(409, "Ask the office to change this holiday entry.")
        data = _read_json(self.path, {"items": []})
        items = data.get("items", [])
        if not isinstance(items, list):
            return
        data["items"] = [x for x in items if str(x.get("id")) != item_id]
        _write_json(self.path, data)
