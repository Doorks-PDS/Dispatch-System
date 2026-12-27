from __future__ import annotations

from app.services.pds_roles import ACCOUNT_ROLES, can_view_prices, effective_role
from typing import Literal, Optional
from app.routers.pds_office_reports import PayrollSetting, payroll_setting

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictStr

router = APIRouter(prefix="/employees", tags=["employees"])


ROLES = ACCOUNT_ROLES


def _store(request: Request):
    return request.app.state.employees_store


def _require(request: Request, x_api_key: Optional[str]):
    return request.app.state.require_key(x_api_key, request=request)


def _require_directory_editor(request, key):
    role = _require(request, key)
    if role not in {"office", "office_admin"} or not can_view_prices(request, role):
        raise HTTPException(403, "Office access is required to manage employee profiles.")


class EmployeeCreate(BaseModel):
    name: str = ""
    role: str = "tech"
    phone: str = ""
    email: str = ""
    address: str = ""
    password: str = ""


class EmployeeUpdate(BaseModel):
    name: Optional[str] = None
    role: Optional[str] = None
    phone: Optional[str] = None
    email: Optional[str] = None
    address: Optional[str] = None
    password: Optional[str] = None


class StaffEmailApply(BaseModel):
    model_config = ConfigDict(extra='forbid')
    fingerprint: str = Field(min_length=64, max_length=64, pattern=r'^[a-f0-9]{64}$')


class StaffEmailUpdate(BaseModel):
    model_config = ConfigDict(extra='forbid')
    email: StrictStr = Field(max_length=254)
    expected_email: StrictStr = Field(max_length=254)


class OpeningBalance(PayrollSetting):
    kind: Literal["opening_balance"] = "opening_balance"


@router.put("/payroll/opening-balance")
def set_opening_balance(payload: OpeningBalance, request: Request):
    return payroll_setting(request, payload)


@router.get('/email-directory')
def staff_email_directory(request: Request):
    from app.services.pds_account_recipients import directory
    return directory(request)


@router.get('/email-directory/review')
def staff_email_review(request: Request):
    from app.services.pds_staff_email_613 import directory
    return directory(request, review=True)


@router.post('/email-directory/apply-provided')
def staff_email_apply(request: Request, payload: StaffEmailApply):
    from app.services.pds_staff_email_613 import apply_provided
    return apply_provided(request, payload.fingerprint)


@router.put('/email-directory/{employee_id}')
def staff_email_update(request: Request, employee_id: str, payload: StaffEmailUpdate):
    from app.services.pds_staff_email_613 import update_email
    return update_email(request, employee_id, payload.email, payload.expected_email)


@router.get("")
def list_employees(request: Request, x_api_key: Optional[str] = Header(default=None), active_accounts: bool = False):
    role = _require(request, x_api_key)
    items = list(_store(request).list())
    users_store = getattr(request.app.state, "users_store", None)
    user_by_name = {}
    if users_store:
        for user in users_store.list_users():
            if not isinstance(user, dict):
                continue
            name = str(user.get("name") or user.get("username") or "").strip()
            if not name:
                continue
            user_by_name[name.lower()] = user

    seen = set()
    merged = []
    for item in items:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        key = name.lower()
        user = user_by_name.get(key)
        row = dict(item)
        for internal in ("crew_revisions","staff_intake_id","intake_owner","intake_complete","password"):
            row.pop(internal,None)
        if getattr(request.state, "auth_role", "") != "office_admin":
            row.pop("scheduling_profile", None)
        if user:
            row["role"] = str(user.get("role") or row.get("role") or "tech")
            if not row.get("email"):
                row["email"] = str(user.get("email") or "")
            row["login_user_id"] = user.get("id", "")
            row["login_username"] = user.get("username", "")
            row["login_active"] = bool(user.get("active", True))
            row["active"] = row.get("active") is not False and bool(user.get("active", True))
        row["active"] = row.get("active") is not False and str(row.get("status") or "Active").strip().lower() == "active"
        merged.append(row)
        if key:
            seen.add(key)

    if users_store:
        for user in users_store.list_users():
            if not isinstance(user, dict):
                continue
            name = str(user.get("name") or user.get("username") or "").strip()
            if not name:
                continue
            key = name.lower()
            if key in seen:
                continue
            merged.append({
                "id": user.get("id", ""),
                "name": name,
                "role": user.get("role", "tech"),
                "phone": "",
                "email": str(user.get("email") or ""),
                "address": "",
                "login_user_id": user.get("id", ""),
                "login_username": user.get("username", ""),
                "login_active": bool(user.get("active", True)),
                "active": bool(user.get("active", True)),
            })
            seen.add(key)

    if active_accounts:
        from app.routers.pds_scheduling import _people
        by_id = {str(row.get("id")): row for row in merged}
        merged = [{**by_id.get(person["id"], {}), **person, "active": True, "login_active": True}
                  for person in _people(request) if person.get("login_user_id")]
    if not can_view_prices(request, role):
        # Legacy imports can contain pay rates or other private payroll fields.
        fields = {"id", "name", "role", "phone", "email", "address", "login_user_id",
                  "login_username", "login_active", "status", "active"}
        merged = [{key: value for key, value in item.items()
                   if key in fields and isinstance(value, (str, bool, int))} for item in merged]
    merged.sort(key=lambda x: str((x.get("name") or "")).lower())
    return {"ok": True, "items": merged}


@router.post("")
def create_employee(request: Request, payload: EmployeeCreate, x_api_key: Optional[str] = Header(default=None)):
    _require_directory_editor(request, x_api_key)
    try:
        item = _store(request).create(payload.model_dump())
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True, "item": item}


@router.put("/{emp_id}")
def update_employee(request: Request, emp_id: str, payload: EmployeeUpdate, x_api_key: Optional[str] = Header(default=None)):
    _require_directory_editor(request, x_api_key)
    body = payload.model_dump(exclude_unset=True)
    if "role" in body:
        role = str(body.get("role") or "").strip().lower()
        if role and effective_role(role) not in ROLES:
            raise HTTPException(status_code=400, detail="Invalid role")
    try:
        item = _store(request).update(emp_id, body)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not item:
        raise HTTPException(status_code=404, detail="Employee not found")
    return {"ok": True, "item": item}


@router.delete("/{emp_id}")
def delete_employee(request: Request, emp_id: str, x_api_key: Optional[str] = Header(default=None)):
    _require_directory_editor(request, x_api_key)
    _store(request).delete(emp_id)
    return {"ok": True}


class StatusReview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    command: StrictStr = Field(min_length=1,max_length=200)
    stamp: StrictStr = Field(pattern=r"^[0-9a-f]{64}$")


@router.post("/status/review")
def review_status(request: Request, payload: StatusReview):
    from app.services.pds_employee_status import confirm
    return confirm(request, payload.command, payload.stamp)


@router.post("/status/apply")
def apply_status(request: Request, payload: StatusReview):
    from app.services.pds_employee_status import confirm
    return confirm(request, payload.command, payload.stamp, apply=True)
