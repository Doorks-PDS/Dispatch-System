from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel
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
    notes: str = ""
    use_pto: bool = False
    pto_hours: float = 0
    is_holiday: bool = False
    holiday_hours: float = 0
    double_time_hours: float = 0
    is_rollup_timecard: bool = False
    rollup_hours: float = 0
    supervisor_approved: bool = False
    supervisor_approved_at: str = ""


def _pds_staff_session(request):
    return bool(_auth_user(request)) and request.session.get("active_platform", "pds") == "pds"


@router.get("/staff")
def timecard_staff(request: Request):
    if not _pds_staff_session(request) or _auth_role(request) not in {"office", "office_admin"}:
        raise HTTPException(403, "PDS office access required.")
    return {"staff": [{"id": p["id"], "name": p["name"], "role": p["role"]} for p in staff.field_staff(request)]}


@router.get("")
def list_timecards(request: Request, x_api_key: Optional[str] = Header(default=None), technician: Optional[str] = None, month: Optional[str] = None, limit: int = 500):
    user = _auth_user(request)
    role = _auth_role(request)
    if not user:
        _require(request, x_api_key)
    if role in {"tech", "lead", "hybrid"} and _pds_staff_session(request):
        person = staff.resolve(request)
        return {"ok": True, "items": _store(request).list(month=month, limit=limit, owner=person,
                login_name=_self_name(request))}
    if role in {"tech", "lead", "hybrid"}:
        technician = _self_name(request)
    items = _store(request).list(technician=technician, month=month, limit=limit)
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
    elif role in {"tech", "lead", "hybrid"}:
        data["technician_name"] = _self_name(request)
    if role in {"tech", "lead", "hybrid"}:
        data.update(supervisor_approved=False, supervisor_approved_at="")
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
