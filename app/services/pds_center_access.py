"""Secondary employee-session PIN for Moses Center."""
import hmac
import os

from fastapi import HTTPException

from app.services import login_guard

SESSION_KEY = "pds_center_pin_user"


def office(request):
    actor = getattr(request.state, "auth_user", None) or {}
    if (request.session.get("active_platform") != "pds" or not actor.get("id")
            or getattr(request.state, "auth_role", None) not in ("office", "office_admin")):
        raise HTTPException(403, "PDS office access required.")
    return actor


def unlocked(request):
    actor = getattr(request.state, "auth_user", None) or {}
    return bool(actor.get("id") and request.session.get("active_platform") == "pds"
                and getattr(request.state, "auth_role", None) in ("office", "office_admin")
                and request.session.get(SESSION_KEY) == [str(actor["id"]), request.state.auth_role])


def require(request):
    actor = office(request)
    if not unlocked(request):
        raise HTTPException(403, "Unlock Moses Center with its PIN.")
    return actor


def unlock(request, pin):
    uid = str(office(request)["id"])
    expected = os.environ.get("PDS_MOSES_CENTER_PIN")
    if not expected:
        raise HTTPException(503, "Moses Center PIN setup is required.")
    login_guard.check(request, uid, "moses-center")
    if not hmac.compare_digest(expected.encode(), pin.encode()):
        login_guard.failure(request, uid, "moses-center")
        raise HTTPException(403, "Incorrect Moses Center PIN.")
    login_guard.success(request, uid, "moses-center")
    request.session[SESSION_KEY] = [uid, request.state.auth_role]
    return {"unlocked": True}
