from __future__ import annotations

import csv
import hashlib
import logging
import os
from app.services.pds_roles import effective_role, can_view_prices, scope_text
from pathlib import Path
from typing import Optional, Tuple, List, Dict, Any

from contextvars import ContextVar

from fastapi import FastAPI, Header, HTTPException, Request, UploadFile, File, Query
from starlette.middleware.base import BaseHTTPMiddleware
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from app.services.workspace_session import WorkspaceSessionMiddleware
from app.services import staff_sessions
from pydantic import BaseModel
from starlette.responses import FileResponse

from app.services.atlas_chat import handle_chat
from app.services.storage import get_repo_data_dir, get_writable_data_dir
from app.services.workspace_retirement import retirement_response

try:
    from app.services.forms_library import list_forms as _list_forms  # type: ignore
except Exception:
    _list_forms = None  # type: ignore

try:
    from app.services.forms_library import get_form_path as _get_form_path  # type: ignore
except Exception:
    try:
        from app.services.forms_library import resolve_form_path as _resolve_form_path  # type: ignore
    except Exception:
        _resolve_form_path = None  # type: ignore
    _get_form_path = None  # type: ignore

from app.services.pds_job_log import office_day as job_log_office_day
from app.services.calendar_store import CalendarStore
from app.services.legacy_store import LegacyStore
from app.routers.pds_purchase_orders import router as pds_purchase_orders_router
from app.routers.pds_van_stock import router as pds_van_stock_router
from app.routers.calendar import router as calendar_router
from app.routers.pds_scheduling import router as pds_scheduling_router
from app.routers import pds_personal_paperwork

from app.services.notifications_store import NotificationsStore
from app.routers.notifications import router as notifications_router

from app.services.timecards_store import TimeCardsStore
from app.routers.timecards import router as timecards_router

from app.services.employees_store import EmployeesStore
from app.routers.employees import router as employees_router

from app.services.documents_store import DocumentsStore
from app.routers.documents import router as documents_router
from app.routers.pds_field_scope import router as pds_field_scope_router

from app.services.crm_store import CRMStore
from app.routers.crm import router as crm_router

from app.services.timeoff_store import TimeOffStore
from app.routers.timeoff import router as timeoff_router

from app.routers.data import router as data_router
from app.routers.pds_technical_library import router as pds_technical_library_router
from app.routers.auth import router as auth_router
from app.routers.admin import router as admin_router
from app.services.user_store import UsersStore
from app.services.address_store import AddressStore
from app.routers.addresses import router as addresses_router
from app.services.saddleback_store import SaddlebackStore
from app.routers.saddleback import router as saddleback_router
from app.services.shared_settings_store import SharedSettingsStore
from app.routers.shared_settings import router as shared_settings_router
from app.services.document_approvals_store import DocumentApprovalsStore
from app.routers.document_approvals import router as document_approvals_router
from app.services.pricing_store import PricingStore
from app.routers.pricing import router as pricing_router
from app.routers.receipts import router as receipts_router
from app.routers.moses import router as moses_router
from app.routers.moses_command import router as moses_command_router
from app.services.door_logs_store import DoorLogsStore
from app.services.pds_door_compilation import DoorCompiler
from app.routers.door_logs import router as door_logs_router


PROJECT_ROOT = Path(__file__).resolve().parent
REPO_DATA_DIR = get_repo_data_dir(PROJECT_ROOT)
DATA_DIR = get_writable_data_dir(PROJECT_ROOT)
FORMS_DIR = REPO_DATA_DIR / "forms"
UPLOADS_DIR = DATA_DIR / "uploads"
STATIC_DIR = PROJECT_ROOT / "static"
TEMPLATES_DIR = PROJECT_ROOT / "templates"

DATA_DIR.mkdir(parents=True, exist_ok=True)
FORMS_DIR.mkdir(parents=True, exist_ok=True)
UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
STATIC_DIR.mkdir(parents=True, exist_ok=True)
TEMPLATES_DIR.mkdir(parents=True, exist_ok=True)

TECH_KEYS = {os.getenv("DOORKS_TECH_KEY")}
OFFICE_KEYS = {os.getenv("DOORKS_OFFICE_KEY")}
CURRENT_AUTH = ContextVar("doorks_current_auth", default=None)
SEED_ADMIN = {
    "username": "Jason Brewster",
    "name": "Jason Brewster",
    "email": "Jason@prioritydoors.com",
    "role": "office_admin",
}


def _current_auth_role() -> Optional[str]:
    ctx = CURRENT_AUTH.get() or {}
    role = ctx.get("role") if isinstance(ctx, dict) else None
    return str(role) if role else None


def _current_auth_user() -> Optional[Dict[str, Any]]:
    ctx = CURRENT_AUTH.get() or {}
    user = ctx.get("user") if isinstance(ctx, dict) else None
    return user if isinstance(user, dict) else None


def require_key(x_api_key: Optional[str], request: Optional[Request] = None) -> str:
    role = None
    if request is not None:
        role = getattr(request.state, "auth_role", None)
        if not role:
            try:
                session = getattr(request, "session", {}) or {}
                user_id = str(session.get("user_id") or "").strip()
                if user_id:
                    raw = app.state.users_store.get_by_id(user_id)
                    if staff_sessions.valid(session,raw):
                        role = effective_role(raw.get("role") or "tech")
            except Exception:
                role = None
    if not role:
        role = _current_auth_role()
    if role:
        return role
    if x_api_key and x_api_key in OFFICE_KEYS:
        return "office_admin"
    if x_api_key and x_api_key in TECH_KEYS:
        return "tech"
    raise HTTPException(status_code=401, detail="Login required")


def list_forms(project_root: Path) -> List[Dict[str, Any]]:
    if _list_forms is not None:
        return _list_forms(str(project_root))
    out = []
    for p in sorted(FORMS_DIR.glob("*.pdf")):
        fid = p.stem.lower().replace(" ", "_").replace("-", "_")
        out.append(
            {
                "id": fid,
                "title": p.stem.replace("-", " "),
                "description": "",
                "tags": [],
                "download_url": f"/forms/download/{fid}",
                    "open_url": f"/forms/download/{fid}?inline=1",
            }
        )
    return out


def resolve_form_file(form_id: str) -> Tuple[Path, str]:
    if _get_form_path is not None:
        fp = _get_form_path(form_id, str(PROJECT_ROOT))
        p = Path(fp)
        if p.exists():
            return p, p.name

    resolver = globals().get("_resolve_form_path")
    if resolver is not None:
        try:
            p = resolver(str(PROJECT_ROOT), form_id)
            if p and Path(p).exists():
                p = Path(p)
                return p, p.name
        except Exception:
            pass

    wanted = str(form_id or "").lower().replace(" ", "_").replace("-", "_")
    for c in FORMS_DIR.glob("*.pdf"):
        fid = c.stem.lower().replace(" ", "_").replace("-", "_")
        if fid == wanted:
            return c, c.name
    raise HTTPException(status_code=404, detail="Form not found")


app = FastAPI(title="Doorks", version="6.7.0", telemetry={"logs": False})

app.state.project_root = str(PROJECT_ROOT)
app.state.repo_data_dir = str(REPO_DATA_DIR)
app.state.data_dir = str(DATA_DIR)
from app.services.jesus_series import Publisher
sdc_series_publisher = Publisher(app.state.data_dir)
app.router.add_event_handler("startup", sdc_series_publisher.start)
app.router.add_event_handler("shutdown", sdc_series_publisher.stop)

from app.services.jesus_radar import DailyIndexWorker
daily_knowledge_index = DailyIndexWorker(app.state.data_dir)
app.router.add_event_handler("startup",daily_knowledge_index.start)
app.router.add_event_handler("shutdown",daily_knowledge_index.stop)
pds_personal_paperwork.initialize(DATA_DIR)
app.state.require_key = require_key
app.state.calendar_store = CalendarStore(PROJECT_ROOT)
app.state.legacy_store = LegacyStore(PROJECT_ROOT)
app.state.calendar_store.legacy_store = app.state.legacy_store
logging.getLogger("uvicorn.error").info("PDS Job Log next dispatch number: %s",
    app.state.calendar_store.preview_next_job_number("dispatch", job_log_office_day()))
app.state.notifications_store = NotificationsStore(PROJECT_ROOT)
app.state.timecards_store = TimeCardsStore(PROJECT_ROOT)
app.state.employees_store = EmployeesStore(PROJECT_ROOT)
app.state.documents_store = DocumentsStore(PROJECT_ROOT)
from app.services.pds_original_invoice import retire as retire_original_pds_invoice
app.router.add_event_handler("startup", lambda: retire_original_pds_invoice(app.state.documents_store, app.state.calendar_store))
app.state.crm_store = CRMStore(PROJECT_ROOT)
app.state.timeoff_store = TimeOffStore(PROJECT_ROOT)
app.state.users_store = UsersStore(PROJECT_ROOT)
app.state.address_store = AddressStore(PROJECT_ROOT)
app.state.saddleback_store = SaddlebackStore(PROJECT_ROOT)
from app.services.sdc_spending import classify_historical_spending
app.router.add_event_handler("startup", lambda: classify_historical_spending(app))
app.state.shared_settings_store = SharedSettingsStore(PROJECT_ROOT)
app.state.document_approvals_store = DocumentApprovalsStore(PROJECT_ROOT)
app.state.door_logs_store = DoorLogsStore(PROJECT_ROOT)
app.state.door_compiler = DoorCompiler(app.state.calendar_store, app.state.door_logs_store)
app.router.add_event_handler("startup", app.state.door_compiler.start)
app.router.add_event_handler("shutdown", app.state.door_compiler.stop)
from app.services.pds_invoice_tracker import install_reminder_clock
install_reminder_clock(app)
app.state.pricing_store = PricingStore(PROJECT_ROOT)
# An existing office directory is authoritative, including admin resets and deactivations.
if not app.state.users_store.list_users():
    from app.services.user_store import hash_secret
    initial_password = os.getenv("DOORKS_BOOTSTRAP_ADMIN_PASSWORD", "")
    initial_pin = os.getenv("DOORKS_BOOTSTRAP_ADMIN_PIN", "")
    if len(initial_password) >= 12 and len(initial_pin) == 4 and initial_pin.isascii() and initial_pin.isdigit():
        app.state.users_store.ensure_seed_user(**SEED_ADMIN, password_hash=hash_secret(initial_password), pin_hash=hash_secret(initial_pin))

@app.get("/static/app.js", include_in_schema=False)
def workspace_asset(request: Request):
    from app.services.workspace_asset import workspace_response
    return workspace_response(request, STATIC_DIR / "app.js")


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

from app.routers.pds_prio_trials import router as pds_prio_trials_router
app.include_router(pds_prio_trials_router)
app.include_router(pds_purchase_orders_router)
app.include_router(pds_van_stock_router)
from app.routers.pds_supplier_quotes import router as pds_supplier_quotes_router
app.include_router(pds_supplier_quotes_router)
from app.routers.pds_business_mail import router as pds_business_mail_router
app.include_router(pds_business_mail_router)
from app.routers.pds_customer_portal import router as pds_customer_portal_router
app.include_router(pds_customer_portal_router)
from app.routers.pds_office_reports import router as pds_office_reports_router
app.include_router(pds_office_reports_router)
from app.routers.pds_quickbooks_bridge import router as pds_quickbooks_bridge_router
app.include_router(pds_quickbooks_bridge_router)
from app.routers.document_vault import router as document_vault_router
from app.routers.accounting_ledger import router as accounting_ledger_router
app.include_router(document_vault_router)
app.include_router(accounting_ledger_router)
app.include_router(calendar_router)
app.include_router(pds_scheduling_router)
app.include_router(pds_personal_paperwork.router)
app.include_router(data_router)
app.include_router(pds_technical_library_router)
from app.routers.pds_catalog_import import router as pds_catalog_import_router
app.include_router(pds_catalog_import_router)
app.include_router(notifications_router)
app.include_router(timecards_router)
app.include_router(employees_router)
app.include_router(pds_field_scope_router)
app.include_router(documents_router)
app.include_router(crm_router)
app.include_router(timeoff_router)
app.include_router(auth_router)
from app.routers.owner_pin_recovery import router as owner_pin_recovery_router
app.state.pin_recovery_owner = SEED_ADMIN
app.include_router(owner_pin_recovery_router)
app.include_router(admin_router)
app.include_router(addresses_router)
app.include_router(saddleback_router)
from app.routers.platform_layout import router as platform_layout_router
app.include_router(platform_layout_router)
app.include_router(shared_settings_router)
app.include_router(document_approvals_router)
app.include_router(door_logs_router)
app.include_router(pricing_router)
app.include_router(receipts_router)
from app.routers.dispatch_ai import router as dispatch_ai_router
app.include_router(dispatch_ai_router)
app.include_router(moses_router)
app.include_router(moses_command_router)
from app.routers.moses_pds_document_email import router as moses_pds_document_email_router
app.include_router(moses_pds_document_email_router)
from app.routers.accounting import router as accounting_router
app.include_router(accounting_router)
from app.routers.platforms import router as platforms_router
app.include_router(platforms_router)
from app.routers.workspaces import router as workspaces_router
app.include_router(workspaces_router)
from app.routers.sdc_order_documents import router as sdc_order_documents_router
app.include_router(sdc_order_documents_router)
from app.routers.sdc_accounting import router as sdc_accounting_router
app.include_router(sdc_accounting_router)
from app.routers.atlas_campaigns import router as atlas_campaigns_router
app.include_router(atlas_campaigns_router)
from app.services.sdc_atlas_delivery import verify_once as verify_atlas_mail
app.router.add_event_handler("startup", lambda: verify_atlas_mail(app))
from app.services.sdc_mail_intake import recover_meta_forwards
app.router.add_event_handler("startup", lambda: recover_meta_forwards(app))
from app.services import office_mail_health
app.router.add_event_handler("startup", lambda: office_mail_health.start(app))
from app.routers.pds_takeoffs import router as pds_takeoffs_router
app.include_router(pds_takeoffs_router)
from app.routers.workspace_ai import router as workspace_ai_router
app.include_router(workspace_ai_router)
from app.routers.doorks_storefront import router as doorks_storefront_router
app.include_router(doorks_storefront_router)
from app.routers import atlas_training
from app.services.atlas_training_policy import LearningError
app.include_router(atlas_training.router)
app.add_exception_handler(LearningError, atlas_training.training_error)
from app.routers.sdc_door_quotes import router as sdc_door_quotes_router
app.include_router(sdc_door_quotes_router)
from app.routers.pds_parts_store import router as pds_parts_store_router
app.include_router(pds_parts_store_router)
# Retired workspace UI and intake stay closed. Preserve only the verified
# callback that reconciles payments initiated before retirement.
from app.routers.doorks_portals import stripe_webhook as retired_doorks_stripe_webhook
app.add_api_route('/doorks-portals/stripe/webhook', retired_doorks_stripe_webhook,
                 methods=['POST'], include_in_schema=False)
from app.routers.doorks_assistant import router as doorks_assistant_router
app.include_router(doorks_assistant_router)
from app.routers.moses_action_center import router as moses_action_center_router
app.include_router(moses_action_center_router)
from app.routers.moses_drafts import router as moses_drafts_router
app.include_router(moses_drafts_router)
from app.routers.doorks_packages import router as doorks_packages_router
app.include_router(doorks_packages_router)
from app.routers.ai_data_import import router as ai_data_import_router
app.include_router(ai_data_import_router)

# PDS Twilio SMS signup, policies and validated inbound keyword consent
from app.routers.pds_sms import router as pds_sms_router
app.include_router(pds_sms_router)
from app.routers.moses_pds_sms import router as moses_pds_sms_router
app.include_router(moses_pds_sms_router)
from app.routers.pds_schedule_notifications import router as pds_schedule_notifications_router
app.include_router(pds_schedule_notifications_router)
from app.routers.pds_phone_intake import router as pds_phone_intake_router
app.include_router(pds_phone_intake_router)
from app.routers.pds_moses_center import router as moses_center_router
app.include_router(moses_center_router)
from app.routers.pds_calendar_queue import router as pds_calendar_queue_router
app.include_router(pds_calendar_queue_router)
from app.routers.pds_job_log import router as pds_job_log_router
app.include_router(pds_job_log_router)


class AuthContextMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        user = None
        role = None
        try:
            session = getattr(request, "session", {}) or {}
            user_id = str(session.get("user_id") or "").strip()
            if user_id:
                raw = request.app.state.users_store.get_by_id(user_id)
                if staff_sessions.valid(session, raw):
                    user = {
                        "id": raw.get("id", ""),
                        "username": raw.get("username", ""),
                        "name": raw.get("name", ""),
                        "email": raw.get("email", ""),
                        "role": raw.get("role", "tech"),
                        "active": bool(raw.get("active", True)),
                        "created_at": raw.get("created_at", ""),
                    }
                    role = effective_role(user.get("role") or "tech")
                else:
                    request.session.clear()
        except Exception:
            user = None
            role = None

        request.state.auth_user = user
        request.state.auth_role = role
        retired_response = retirement_response(request)
        if retired_response is not None:
            return retired_response
        token = CURRENT_AUTH.set({"user": user, "role": role})
        try:
            response = await call_next(request)
        finally:
            CURRENT_AUTH.reset(token)
        return response


app.add_middleware(AuthContextMiddleware)
app.add_middleware(
    WorkspaceSessionMiddleware,
    secret_key=staff_sessions.signing_key(DATA_DIR),
    same_site="lax",
    https_only=os.getenv("RENDER","").lower()=="true" or os.getenv("DOORKS_HTTPS_ONLY","").lower()=="true",
    max_age=60 * 60 * 12,
)


class ChatRequest(BaseModel):
    q: str
    mode: Optional[str] = None
    conversation_id: Optional[str] = None
    debug: Optional[bool] = False
    include_sources: Optional[bool] = False


@app.get("/", response_class=HTMLResponse)
@app.get("/ui", response_class=HTMLResponse)
def ui(_: Request):
    template_path = TEMPLATES_DIR / "ui.html"
    if not template_path.exists():
        return HTMLResponse(content="UI template missing. Create templates/ui.html.", status_code=500)
    html = template_path.read_text(encoding="utf-8", errors="ignore")
    google_maps_api_key = os.getenv("GOOGLE_MAPS_API_KEY", "")
    html = html.replace("__GOOGLE_MAPS_API_KEY__", google_maps_api_key)
    # Asset URLs change automatically when deployed CSS/JS changes.
    # Prevent Safari from reusing an old 5.48 UI across releases.
    for filename, placeholder in (("app.js", "__APP_ASSET_VERSION__"),
                                  ("style.css", "__CSS_ASSET_VERSION__")):
        digest = hashlib.sha256((STATIC_DIR / filename).read_bytes()).hexdigest()[:12]
        html = html.replace(placeholder, digest)
    return HTMLResponse(content=html, headers={"Cache-Control": "no-store"})


@app.get("/pds/technical-documents", response_class=HTMLResponse)
def pds_technical_documents_page(request: Request):
    if not getattr(request.state, "auth_user", None):
        raise HTTPException(status_code=401, detail="Sign in to PDS to open the technical library")
    if request.session.get("active_platform", "pds") != "pds" or getattr(request.state, "auth_role", None) not in {"office_admin", "office", "lead", "tech"}:
        raise HTTPException(status_code=403, detail="PDS staff access required")
    return FileResponse(STATIC_DIR / "pds_technical_library.html", media_type="text/html", headers={"Cache-Control": "no-store"})


@app.get("/forms")
def forms(_: Request, x_api_key: Optional[str] = Header(default=None)):
    require_key(x_api_key, request=_)
    return {"ok": True, "forms": list_forms(PROJECT_ROOT)}


@app.get("/forms/download/{form_id}")
def forms_download(_: Request, form_id: str, x_api_key: Optional[str] = Header(default=None), inline: bool = Query(default=False)):
    require_key(x_api_key, request=_)
    fp, filename = resolve_form_file(form_id)
    headers = {"Content-Disposition": f"inline; filename=\"{filename}\""} if inline else None
    return FileResponse(path=str(fp), media_type="application/pdf", filename=None if inline else filename, headers=headers)


@app.post("/media/upload")
async def media_upload(
    x_api_key: Optional[str] = Header(default=None),
    files: List[UploadFile] = File(...),
):
    require_key(x_api_key)

    saved = []
    for f in files:
        name = (f.filename or "upload").replace("/", "_").replace("\\", "_")
        dest = UPLOADS_DIR / name
        content = await f.read()
        dest.write_bytes(content)
        saved.append({"filename": name, "bytes": len(content), "path": str(dest)})

    return {"ok": True, "files": saved}


@app.get("/parts/list")
def parts_list(
    request: Request,
    q: str = Query(default=""),
    limit: int = Query(default=500, ge=1, le=5000),
    x_api_key: Optional[str] = Header(default=None),
):
    priced = can_view_prices(request, require_key(x_api_key, request))

    path = DATA_DIR / "parts_list.csv"
    if not path.exists():
        return {"ok": True, "items": []}

    items = []
    qn = (q or "").strip().lower()
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            item = {
                "Item": row.get("Item", ""),
                "Description": row.get("Description", ""),
                "Cost": row.get("Cost", ""),
                "Preferred Vendor": row.get("Preferred Vendor", ""),
                "Price": row.get("Price", ""),
            }
            if not priced:
                item = {k: scope_text(item[k]) for k in ("Item", "Description", "Preferred Vendor")}
            hay = " ".join([str(item["Item"]), str(item["Description"]), str(item["Preferred Vendor"])]).lower()
            if qn and qn not in hay:
                continue
            items.append(item)
            if len(items) >= limit:
                break
    return {"ok": True, "items": items}


@app.post("/atlas/chat")
def atlas_chat(payload: ChatRequest, request: Request, x_api_key: Optional[str] = Header(default=None)):
    role = require_key(x_api_key, request)
    mode = (payload.mode or "").strip().lower() or "tech"
    if mode == "office" and not can_view_prices(request, role):
        raise HTTPException(403, "Office access required for office chat. Use technical search for parts.")
    resp = handle_chat(
        q=payload.q,
        mode=mode,
        conversation_id=payload.conversation_id,
        requester_role=role,
        project_root=str(PROJECT_ROOT),
        debug=bool(payload.debug),
        include_sources=bool(payload.include_sources),
    )
    return JSONResponse(resp)


@app.get("/health")
def health():
    from app import PDS_RELEASE
    return {"ok": True, "service": "doorks", "version": app.version, "pds_release": PDS_RELEASE}

# PRIO Coin admin-only *prototype*: browser-session illustration, not financial records.
@app.get('/pds/prio-coin-preview', response_class=HTMLResponse, include_in_schema=False)
def pds_prio_preview(request: Request):
    from fastapi import HTTPException
    if not getattr(request.state, 'auth_user', None) or getattr(request.state, 'auth_role', None) != 'office_admin':
        raise HTTPException(status_code=403, detail='PDS office admin access required')
    if (getattr(request, 'session', {}) or {}).get('active_platform', 'pds') not in ('pds', None):
        raise HTTPException(status_code=403, detail='PDS workspace required')
    prototype = PROJECT_ROOT / 'app' / 'resources' / 'prio_coin_admin_preview.html'
    return HTMLResponse(prototype.read_text(encoding='utf-8'), headers={'Cache-Control':'no-store'})
