"""Retire the Doorks workspace without moving or deleting its records.

The shared application still serves PDS and SDC. Some shared modules retain
their historical ``doorks`` names; only workspace access is retired here.
Verified payment/delivery callbacks for previously issued transactions remain
available so retirement cannot silently discard financial history.
"""
from __future__ import annotations

import posixpath

from fastapi import HTTPException, Request
from starlette.responses import JSONResponse
from starlette.routing import Match


ACTIVE_WORKSPACES = ("pds", "sdc")
RETIRED_WORKSPACE = "doorks"
NOTICE_KEY = "retired_workspace_notice"
RETIRED_MESSAGE = "The Doorks workspace has been retired. Use PDS or SDC."
SESSION_MESSAGE = (
    "The Doorks workspace has been retired. Reload the workspace before saving. "
    "This request was not applied."
)

# These routers belong only to the retired workspace. The assistant, software
# storefront and package manifest are shared and must not appear in this list.
_RETIRED_PREFIXES = (
    "/doorks-portals",
    "/doorks-accounting",
    "/doorks-workflow",
    "/doorks-operations",
    "/workspaces/doorks",
    "/document-vault/doorks",
    "/accounting-ledger/doorks",
    "/ai-data-import/doorks",
    "/workspace-ai/doorks",
    "/doorks-assistant/doorks",
    "/pds-purchase-orders/receiving/doorks",
    "/pds-purchase-orders/ai-po/doorks",
    "/pds-purchase-orders/manage/doorks",
)
_RETIRED_PAGES = frozenset({
    "/static/doorks_home.html",
    "/static/doorks_portal.html",
    "/static/doorks_request_service.html",
    "/static/doorks_workflow_review.html",
})
_PUBLIC_RECONCILIATION = frozenset({
    "/doorks-portals/stripe/webhook",
    "/doorks-assistant/public/stripe/webhook",
    "/doorks-assistant/public/resend/webhook",
})
_SESSION_TRANSITIONS = frozenset({
    "/platforms/switch", "/auth/login", "/auth/login-pin", "/auth/logout",
})


def require_active_workspace(platform: str) -> None:
    """Fail closed for an explicitly requested retired workspace.

    Unknown-workspace handling stays with the existing caller. In particular,
    this helper must never reinterpret a Doorks collection as PDS or SDC.
    """
    if str(platform).strip().casefold() == RETIRED_WORKSPACE:
        raise HTTPException(410, RETIRED_MESSAGE)


def normalize_retired_session(request: Request) -> bool:
    """Move only the old workspace selection to the existing PDS default.

    User identity and role are unchanged. A sticky notice blocks subsequent
    writes until the client reloads /platforms/current or explicitly switches.
    No business file is opened, copied or modified by this transition.
    """
    request.session.pop("doorks_portal_account", None)
    if str(request.session.get("active_platform") or "").casefold() != RETIRED_WORKSPACE:
        return False
    request.session["active_platform"] = "pds"
    request.session.pop("pds_center_pin_user", None)
    request.session.pop("accounting_pin_user", None)
    if getattr(request.state, "auth_user", None):
        request.session[NOTICE_KEY] = RETIRED_WORKSPACE
    return True


def _path(request: Request) -> str:
    # ASGI path is already URL-decoded. Normalize the same dot/extra-slash
    # spellings StaticFiles accepts so old public HTML cannot bypass retirement.
    return "/" + posixpath.normpath("/" + request.scope.get("path", "").lstrip("/")).lstrip("/")


def _explicit_retired_route(request: Request, path: str) -> bool:
    lower = path.casefold().rstrip("/") or "/"
    if lower in _RETIRED_PAGES:
        return True
    if any(lower == prefix or lower.startswith(prefix + "/") for prefix in _RETIRED_PREFIXES):
        return True
    if lower == "/moses/part-image" or (
        lower.startswith("/moses/part-image/")
        and not (lower == "/moses/part-image/pds" or lower.startswith("/moses/part-image/pds/"))
    ):
        return True
    # Middleware runs before routing, so request.path_params is still empty.
    # Match the same route the application will use; this also protects future
    # shared endpoints with an explicit {platform} segment.
    for route in request.app.routes:
        match, child_scope = route.matches(request.scope)
        if match is not Match.NONE:
            platform = child_scope.get("path_params", {}).get("platform")
            if str(platform or "").strip().casefold() == RETIRED_WORKSPACE:
                return True
            if match is Match.FULL:
                return False
    return False


def retirement_response(request: Request):
    """Called after authentication, before dispatch, from main middleware."""
    normalize_retired_session(request)
    path = _path(request)
    reconciliation = request.method == "POST" and path in _PUBLIC_RECONCILIATION
    if not reconciliation and _explicit_retired_route(request, path):
        return JSONResponse(
            {"detail": RETIRED_MESSAGE, "workspace": RETIRED_WORKSPACE, "retired": True},
            status_code=410,
            headers={"Cache-Control": "no-store", "X-Workspace-Retired": RETIRED_WORKSPACE},
        )
    if (request.session.get(NOTICE_KEY) == RETIRED_WORKSPACE
            and request.method not in {"GET", "HEAD", "OPTIONS"}
            and path not in _SESSION_TRANSITIONS and not reconciliation):
        return JSONResponse(
            {"detail": SESSION_MESSAGE, "workspace": "pds", "reload_required": True},
            status_code=409,
            headers={"Cache-Control": "no-store", "X-Workspace-Retired": RETIRED_WORKSPACE},
        )
    return None
