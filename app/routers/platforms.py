"""Select the active PDS or SDC workspace without crossing its data boundary."""
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from app.services.workspace_retirement import (
    ACTIVE_WORKSPACES, NOTICE_KEY, RETIRED_MESSAGE,
    normalize_retired_session, require_active_workspace,
)

router = APIRouter(prefix="/platforms", tags=["platforms"])
PLATFORMS = ACTIVE_WORKSPACES

class Selection(BaseModel):
    platform: str
    # Older clients may still send this field. Workspace access is authorized by
    # the signed-in Office Admin role; no separate SDC PIN is required.
    pin: str = ""

def _admin(request: Request):
    user = getattr(request.state, "auth_user", None)
    if not user or str(getattr(request.state, "auth_role", "")) != "office_admin":
        raise HTTPException(403, "Only Office Admin can switch platforms")

@router.get("/current")
def current(request: Request):
    user = getattr(request.state, "auth_user", None)
    if not user:
        raise HTTPException(401, "Login required")
    normalize_retired_session(request)
    admin = getattr(request.state, "auth_role", "") == "office_admin"
    platform = str(request.session.get("active_platform") or "pds") if admin else "pds"
    if platform not in PLATFORMS: platform = "pds"
    # A legacy/default PDS display without a saved session leaves strict PDS APIs
    # rejecting staff and other workspace data until the user switches away/back.
    if request.session.get("active_platform") != platform:
        request.session["active_platform"] = platform
    result = {"platform": platform, "can_switch": admin, "available": list(PLATFORMS) if admin else ["pds"]}
    if request.session.pop(NOTICE_KEY, None):
        result["notice"] = RETIRED_MESSAGE + " Your workspace is now PDS."
        result["retired_workspace"] = "doorks"
    return result

@router.post("/switch")
def switch(request: Request, payload: Selection):
    _admin(request)
    target = payload.platform.lower().strip()
    require_active_workspace(target)
    if target not in PLATFORMS: raise HTTPException(400, "Unknown platform")
    request.session["active_platform"] = target
    request.session.pop(NOTICE_KEY, None)
    return {"platform": target, "can_switch": True}
