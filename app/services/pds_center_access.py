"""Moses Center is available to signed-in PDS office administrators."""
from fastapi import HTTPException
from app.services.pds_roles import can_view_prices

SESSION_KEY = "pds_center_pin_user"


def unlocked(request):
    actor = getattr(request.state, "auth_user", None) or {}
    return bool(actor.get("id") and request.session.get("active_platform") == "pds"
                and getattr(request.state, "auth_role", None) == "office_admin" and can_view_prices(request))


def require(request):
    if not unlocked(request):
        raise HTTPException(403, "PDS office administrator access required.")
    return request.state.auth_user


office = require


def unlock(request, pin):
    require(request)
    return {"unlocked": True}
