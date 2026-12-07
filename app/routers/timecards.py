from __future__ import annotations

from typing import Optional, Literal

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel, Field
from app.services import pds_timecard_staff as staff

router = APIRouter(prefix="/timecards", tags=["timecards"])


def _store(request: Request):
    return request.app.state.timecards_store


def _require(request: Request, x_api_key: Optional[str]):
    role = request.app.state.require_key(x_api_key)
    if role in {"tech", "lead", "hybrid"}:
        raise HTTPException(403, "Sign in to access your own timecards.")
    return role


def _auth_user(request: Request):
    return getattr(request.state, "auth_user", None)


def _auth_role(request: Request) -> str:
    return str(getattr(request.state, "auth_role", "") or ((_auth_user(request) or {}).get("role") or ""))


def _self_name(request: Request) -> str:
    user = _auth_user(request) or {}
    return str(user.get("name") or user.get("username") or "").strip()


class TimeCardCreate(BaseModel):
    employee_id: str = ""
    technician_name: str = ""
    date: str = ""
    start_time: str = ""
    end_time: str = ""
    lunch_taken: bool = False
    lunch_start: str = ""
    lunch_end: str = ""
    second_meal: Optional[Literal["", "taken", "missed", "paid", "waived"]] = None
    second_meal_start: Optional[str] = None
    second_meal_end: Optional[str] = None
    notes: str = ""
    use_pto: bool = False
    pto_hours: float = 0
    is_holiday: bool = False
    holiday_hours: float = 0
    double_time_hours: float = Field(0, ge=0, le=24)
    double_time_mode: Optional[Literal["ca_daily", "manual", "other"]] = None
    is_rollup_timecard: bool = False
    rollup_hours: float = 0
    supervisor_approved: bool = False
    supervisor_approved_at: str = ""


def validate_second_meal(data):
    if data.get("second_meal") == "taken":
        from app.services.pds_daily_hours import shift
        if not data.get("start_time") or not data.get("end_time") or shift(data)[2]:
            raise HTTPException(422, "Enter both meal times within the shift, without overlap.")


def _pds_staff_session(request):
    return bool(_auth_user(request)) and request.session.get("active_platform", "pds") == "pds"


@router.get("/staff")
def timecard_staff(request: Request):
    if not _pds_staff_session(request) or _auth_role(request) not in {"office", "office_admin"}:
        raise HTTPException(403, "PDS office access required.")
    return {"staff": [{"id": p["id"], "name": p["name"], "role": p["role"]} for p in staff.field_staff(request)]}


class DailyPreview(TimeCardCreate):
    item_id: str = ""


@router.post("/daily-hours")
def daily_preview(request: Request, payload: DailyPreview):
    if not _pds_staff_session(request):
        raise HTTPException(403, "PDS staff access required")
    from app.services.pds_daily_hours import allocate
    store = _store(request)
    existing = store.get(payload.item_id) if payload.item_id else None
    if existing and _auth_role(request) in {"office", "office_admin"} and payload.technician_name == existing.get("technician_name"):
        person = {"id": existing.get("employee_id"), "name": existing["technician_name"]}
    else:
        person = staff.resolve(request, payload.employee_id, payload.technician_name)
    others = [c for c in store.payroll_items() if c.get("date") == payload.date and c.get("id") != payload.item_id
              and store.belongs_to(c, person, person["name"])]
    draft = {**payload.model_dump(), "id": payload.item_id or "~preview"}
    rows = allocate([*others, draft])
    card = next(c for c in rows if c["id"] == draft["id"])
    return {"suggested": card["suggested_double_time_hours"], "invalid": card["hours_review"],
            "worked": card["workday_hours"], "meal_due": card["second_meal_due"],
            "meal_note": card["meal_note"], "meal_review": card["meal_review"]}


@router.get("")
def list_timecards(request: Request, x_api_key: Optional[str] = Header(default=None), technician: Optional[str] = None, month: Optional[str] = None, limit: int = 500):
    user = _auth_user(request)
    role = _auth_role(request)
    if not user:
        _require(request, x_api_key)
    if role in {"tech", "lead", "hybrid"} and _pds_staff_session(request):
        person = staff.resolve(request)
        return {"ok": True, "items": _store(request).list(month=month, limit=limit, owner=person,
                login_name=_self_name(request), daily=True)}
    if role in {"tech", "lead", "hybrid"}:
        technician = _self_name(request)
    items = _store(request).list(technician=technician, month=month, limit=limit, daily=_pds_staff_session(request))
    return {"ok": True, "items": items}


@router.post("")
def create_timecard(request: Request, payload: TimeCardCreate, x_api_key: Optional[str] = Header(default=None)):
    user = _auth_user(request)
    role = _auth_role(request)
    if not user:
        _require(request, x_api_key)
    if not payload.date:
        raise HTTPException(status_code=400, detail="Missing date")
    data = payload.dict()
    if _pds_staff_session(request):
        person = staff.resolve(request, payload.employee_id, payload.technician_name)
        data.update(staff.entry_fields(request, person))
        if data.get("double_time_mode") is None:
            data["double_time_mode"] = "manual" if data.get("double_time_hours") else "ca_daily"
    elif role in {"tech", "lead", "hybrid"}:
        data["technician_name"] = _self_name(request)
    if role in {"tech", "lead", "hybrid"}:
        data.update(supervisor_approved=False, supervisor_approved_at="")
    validate_second_meal(data)
    item = _store(request).create(data)
    return {"ok": True, "item": item}


@router.put("/{item_id}")
def update_timecard(request: Request, item_id: str, payload: TimeCardCreate, x_api_key: Optional[str] = Header(default=None)):
    user = _auth_user(request)
    role = _auth_role(request)
    if not user:
        _require(request, x_api_key)
    data = payload.dict()
    target = _store(request).get(item_id)
    if target is None:
        raise HTTPException(404, "Timecard not found.")
    owner_name = str(target.get("technician_name") or "").strip()
    if _pds_staff_session(request) and role in {"tech", "lead", "hybrid"}:
        person = staff.resolve(request)
        if not _store(request).belongs_to(target, person, _self_name(request)):
            raise HTTPException(403, "You can only edit your own time cards")
        data.update(technician_name=person["name"], employee_id=person["id"])
    elif _pds_staff_session(request) and (
        (payload.technician_name and payload.technician_name.casefold() != owner_name.casefold())
        or (payload.employee_id and payload.employee_id != target.get("employee_id"))
    ):
        # A historical owner can still be reviewed. A reassignment needs an eligible worker.
        person = staff.resolve(request, payload.employee_id, payload.technician_name)
        data.update(technician_name=person["name"], employee_id=person["id"])
    elif role in {"tech", "lead", "hybrid"}:
        if owner_name.casefold() != _self_name(request).casefold():
            raise HTTPException(403, "You can only edit your own time cards")
        data["technician_name"] = _self_name(request)
    if role in {"tech", "lead", "hybrid"}:
        data.update(supervisor_approved=False, supervisor_approved_at="")
    validate_second_meal({**target, **{k:v for k,v in data.items() if v is not None}})
    item = _store(request).update(item_id, data, field_actor=role in {"lead","tech","hybrid"})
    return {"ok": True, "item": item}

@router.delete("/{item_id}")
def delete_timecard(request: Request, item_id: str, x_api_key: Optional[str] = Header(default=None)):
    user = _auth_user(request)
    role = _auth_role(request)
    if not user:
        _require(request, x_api_key)
    if role in {"tech", "lead", "hybrid"}:
        target = _store(request).get(item_id)
        own = _self_name(request)
        valid = target and (_store(request).belongs_to(target, staff.resolve(request), own)
                if _pds_staff_session(request) else str(target.get("technician_name") or "").casefold() == own.casefold())
        if not valid:
            raise HTTPException(status_code=403, detail="You can only delete your own time cards")
    _store(request).delete(item_id, field_actor=role in {"lead","tech","hybrid"})
    return {"ok": True}


@router.get("/approvals/summary")
def pds_timecard_approval_summary(request: Request, month: str = ""):
    """Office-admin-only monthly totals; excludes individual HR fields.

    Reuses Moses's PDS approval-count adapter, not a second payroll data store.
    The calendar month is YYYY-MM; omitted month means current Pacific month.
    """
    from app.services.moses_pds_timecards import pending_approvals
    return pending_approvals(request, month)

from pydantic import Field

class SpokenTimeCard(BaseModel):
    transcript: str = Field(min_length=1,max_length=6000)

@router.post("/dictation")
def timecard_dictation(payload: SpokenTimeCard, request: Request):
    from app.services.pds_timecard_dictation import propose
    if not _auth_user(request) or request.session.get("active_platform")!="pds" or _auth_role(request) not in {"office_admin","office","tech","lead"}:
        raise HTTPException(403,"PDS time card access required")
    return {"fields":propose(payload.transcript)}
