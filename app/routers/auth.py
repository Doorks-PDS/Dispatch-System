from __future__ import annotations
import logging
import secrets
import sqlite3
import time

from app.services.pds_roles import ACCOUNT_ROLES, effective_role
from typing import Any, Dict, Optional

from app.services import staff_sessions, staff_resume
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field
from app.services import login_guard, password_reset_requests

router = APIRouter(prefix="/auth", tags=["auth"])

ROLES = ACCOUNT_ROLES


class LoginRequest(BaseModel):
    username: str
    password: str


class PinRequest(BaseModel):
    pin: str


class UserCreateRequest(BaseModel):
    username: str
    name: str = ""
    email: str = ""
    role: str = "tech"
    password: str
    pin: str
    active: bool = True


class UserUpdateRequest(BaseModel):
    username: Optional[str] = None
    name: Optional[str] = None
    email: Optional[str] = None
    role: Optional[str] = None
    active: Optional[bool] = None


class PasswordUpdateRequest(BaseModel):
    password: str


class PinUpdateRequest(BaseModel):
    pin: str


class ActiveUpdateRequest(BaseModel):
    active: bool


def _store(request: Request):
    store = getattr(request.app.state, "users_store", None)
    if store is None:
        raise HTTPException(status_code=500, detail="Users store not configured")
    return store


def _sanitize(user: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": user.get("id", ""),
        "username": user.get("username", ""),
        "name": user.get("name", ""),
        "email": user.get("email", ""),
        "role": user.get("role", "tech"),
        "active": bool(user.get("active", True)),
    }


def _require_admin(request: Request) -> Dict[str, Any]:
    user = getattr(request.state, "auth_user", None)
    role = getattr(request.state, "auth_role", None)
    if not user or role != "office_admin":
        raise HTTPException(status_code=403, detail="Office admin access required")
    return user


class ResetNotification(BaseModel):
    username: str = Field(min_length=1,max_length=160)


@router.post("/password-help")
def notify_password_help(payload: ResetNotification,request: Request):
    return password_reset_requests.request_help(request,payload.username)


@router.get("/password-help")
def password_help_queue(request: Request):
    _require_admin(request)
    return {"items":password_reset_requests.pending(request)}


@router.get("/me")
def auth_me(request: Request):
    user = getattr(request.state, "auth_user", None)
    if not user:
        return {"logged_in": False, "user": None, "roles": ROLES}
    return {"logged_in": True, "user": _sanitize(user), "roles": ROLES,
            "check_after": staff_sessions.check_after(request.session),
            "active_platform": request.session.get("active_platform", "pds")}


@router.post("/login")
def auth_login(payload: LoginRequest, request: Request):
    store = _store(request)
    login_guard.check(request,payload.username)
    staff_resume.forget(request)
    raw_user = store.verify_password_only(payload.username, payload.password)
    if not raw_user:
        login_guard.failure(request,payload.username)
        request.session.clear()
        raise HTTPException(status_code=401, detail="Invalid username or password")

    login_guard.success(request,payload.username)
    request.session.clear()
    user_id = str(raw_user.get("id", ""))
    staff_sessions.begin(request.session,raw_user,pending=True)

    if str(raw_user.get("pin_hash") or "").strip():
        owner=getattr(request.app.state,"pin_recovery_owner",{}) or {}
        eligible=bool(owner.get("username") and raw_user.get("role")=="office_admin" and
                      raw_user["username"].casefold()==owner["username"].casefold())
        return {"ok": True, "requires_pin": True, "user": _sanitize(raw_user), "owner_pin_recovery":eligible}

    safe_user = store.verify_pin(user_id, "")
    if not safe_user:
        raise HTTPException(status_code=401, detail="Unable to complete login")
    request.session.pop("pending_user_id", None)
    request.session["user_id"] = safe_user.get("id", "")
    request.session["active_platform"] = "pds"
    return {"ok": True, "requires_pin": False, "user": safe_user}


@router.post("/login-pin")
def auth_login_pin(payload: PinRequest, request: Request):
    store = _store(request)
    pending_user_id = str(request.session.get("pending_user_id") or "").strip()
    if not pending_user_id:
        raise HTTPException(status_code=401, detail="Username/password step expired. Please start over.")
    raw = store.get_by_id(pending_user_id)
    if not staff_sessions.valid(request.session, raw, pending=True):
        request.session.clear()
        raise HTTPException(401, "Sign in again before entering the PIN.")
    login_guard.check(request,pending_user_id,"pin")
    user = store.verify_pin(pending_user_id, payload.pin)
    if not user:
        login_guard.failure(request,pending_user_id,"pin")
        raise HTTPException(status_code=401, detail="Invalid PIN")
    login_guard.success(request,pending_user_id,"pin")
    request.session.pop("pending_user_id", None)
    request.session["user_id"] = user.get("id", "")
    request.session["staff_device"] = secrets.token_urlsafe(24)
    request.session["active_platform"] = "pds"
    return {"ok": True, "user": user}


class TabBinding(BaseModel):
    user_id: str
    platform: str


class TabResume(BaseModel):
    proof: str
    pin: Optional[str] = None


@router.post("/bind-tab")
def bind_tab(payload: TabBinding, request: Request, response: Response):
    response.headers["Cache-Control"] = "private, no-store"
    return staff_resume.bind(request, payload.user_id, payload.platform)


@router.post("/resume-tab")
def resume_tab(payload: TabResume, request: Request, response: Response):
    response.headers["Cache-Control"] = "private, no-store"
    return staff_resume.resume(request, payload.proof, payload.pin)


@router.post("/activity")
def staff_activity(request: Request):
    if not getattr(request.state,"auth_user",None):
        raise HTTPException(401, "Sign in to continue.")
    # Don't reissue an old signed cookie for the first click after login.
    now = int(time.time())
    if now - int(request.session.get("staff_active_at") or 0) >= 60:
        request.session["staff_active_at"] = now
    return {"ok":True, "check_after":staff_sessions.check_after(request.session)}


@router.post("/logout")
def auth_logout(request: Request):
    try:
        staff_resume.forget(request)
    except (sqlite3.Error, OSError):
        # A storage outage must not keep a signed-in cookie on a shared browser.
        logging.getLogger(__name__).exception("Could not remove the server tab registration.")
    request.session.clear()
    return {"ok": True}


@router.get("/users")
def list_users(request: Request):
    _require_admin(request)
    return {"ok": True, "items": [_sanitize(x) for x in _store(request).list_users()]}


@router.post("/users")
def create_user(payload: UserCreateRequest, request: Request):
    _require_admin(request)
    if effective_role(payload.role) not in ROLES:
        raise HTTPException(status_code=400, detail="Invalid role")
    pin = "".join(ch for ch in str(payload.pin or "") if ch.isdigit())[-4:]
    if len(pin) != 4:
        raise HTTPException(status_code=400, detail="PIN must be 4 digits")
    login_guard.password_policy(payload.password)
    try:
        item = _store(request).create_user(
            username=payload.username,
            name=payload.name or payload.username,
            email=payload.email,
            role=payload.role,
            password=payload.password,
            pin=pin,
            active=payload.active,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True, "item": _sanitize(item)}


@router.put("/users/{user_id}")
def update_user(user_id: str, payload: UserUpdateRequest, request: Request):
    _require_admin(request)
    try:
        item = _store(request).update_user(
            user_id,
            username=payload.username,
            name=payload.name,
            email=payload.email,
            role=payload.role,
            active=payload.active,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not item:
        raise HTTPException(status_code=404, detail="User not found")
    return {"ok": True, "item": _sanitize(item)}


@router.put("/users/{user_id}/password")
def update_password(user_id: str, payload: PasswordUpdateRequest, request: Request):
    _require_admin(request)
    login_guard.password_policy(payload.password)
    try:
        item = _store(request).set_password(user_id, payload.password)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not item:
        raise HTTPException(status_code=404, detail="User not found")
    login_guard.unlock(request,item["username"])
    login_guard.unlock(request,user_id)
    password_reset_requests.resolve(request,user_id)
    return {"ok": True, "item": _sanitize(item)}


@router.put("/users/{user_id}/pin")
def update_pin(user_id: str, payload: PinUpdateRequest, request: Request):
    _require_admin(request)
    pin = "".join(ch for ch in str(payload.pin or "") if ch.isdigit())[-4:]
    if len(pin) != 4:
        raise HTTPException(status_code=400, detail="PIN must be 4 digits")
    try:
        item = _store(request).set_pin(user_id, pin)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not item:
        raise HTTPException(status_code=404, detail="User not found")
    login_guard.unlock(request,item["username"])
    login_guard.unlock(request,user_id)
    return {"ok": True, "item": _sanitize(item)}


@router.put("/users/{user_id}/active")
def update_active(user_id: str, payload: ActiveUpdateRequest, request: Request):
    current = _require_admin(request)
    if str(current.get("id") or "") == str(user_id) and payload.active is False:
        raise HTTPException(status_code=400, detail="You cannot disable your own account")
    try:
        item = _store(request).set_active(user_id, payload.active)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not item:
        raise HTTPException(status_code=404, detail="User not found")
    return {"ok": True, "item": _sanitize(item)}


@router.delete("/users/{user_id}")
def delete_user(user_id: str, request: Request):
    current = _require_admin(request)
    if str(current.get("id") or "") == str(user_id):
        raise HTTPException(status_code=400, detail="You cannot delete your own account")
    try:
        ok = _store(request).delete_user(user_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not ok:
        raise HTTPException(status_code=404, detail="User not found")
    return {"ok": True}


@router.post("/users/{user_id}/unlock")
def unlock_user(user_id: str, request: Request):
    _require_admin(request)
    user=_store(request).get_by_id(user_id)
    if not user: raise HTTPException(status_code=404,detail="User not found")
    login_guard.unlock(request,user.get("username",""))
    login_guard.unlock(request,user_id)
    return {"ok":True,"message":"Account restriction cleared; IP-based protections remain active."}
