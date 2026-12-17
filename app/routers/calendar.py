from __future__ import annotations

from app.services.job_history import display_jobs, editor_fields
from app.services.calendar_store import FieldFormConflict
from app.services.pds_job_visibility import field_media, visible_attachments, visible_job, visible_jobs
from app.services.pds_roles import can_view_prices, scope_text
from datetime import date as CalendarDate
from uuid import UUID
from app.services.pds_job_pages import calendar_days, page_of
from starlette.concurrency import run_in_threadpool

import hashlib
import json
import mimetypes
import os
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Tuple

from fastapi import APIRouter, File, Header, HTTPException, Request, UploadFile, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

router = APIRouter(prefix="/calendar", tags=["calendar"])

# Keep unbounded documents/videos from consuming the persistent dispatch disk.
# Configurable for customers with larger drawings, but never unlimited by default.
MAX_CALENDAR_ATTACHMENT_BYTES = max(1, int(os.getenv('PDS_CALENDAR_ATTACHMENT_MAX_MB', '20'))) * 1024 * 1024
MAX_CALENDAR_UPLOAD_BATCH_BYTES = max(1, int(os.getenv('PDS_CALENDAR_ATTACHMENT_BATCH_MAX_MB', '50'))) * 1024 * 1024


async def _bounded_calendar_files(files: List[UploadFile]) -> List[Tuple[str, bytes]]:
    blobs: List[Tuple[str, bytes]] = []
    total = 0
    for f in files:
        name = (f.filename or "upload").replace("/", "_").replace("\\", "_")
        # Read only one byte beyond the limit, rather than loading an entire large file.
        content = await f.read(MAX_CALENDAR_ATTACHMENT_BYTES + 1)
        if len(content) > MAX_CALENDAR_ATTACHMENT_BYTES:
            raise HTTPException(413, f"Attachment exceeds the {MAX_CALENDAR_ATTACHMENT_BYTES // (1024 * 1024)} MB per-file limit")
        total += len(content)
        if total > MAX_CALENDAR_UPLOAD_BATCH_BYTES:
            raise HTTPException(413, "Calendar attachment batch exceeds configured size limit")
        blobs.append((name, content))
    return blobs





def _store(request: Request):
    return request.app.state.calendar_store


def _require(request: Request, x_api_key: Optional[str]):
    return request.app.state.require_key(x_api_key)


def _recorded_files(job, form_id):
    owner = job or {}
    if form_id is not None:
        owner = next((f for f in owner.get("completion_forms") or []
                      if isinstance(f, dict) and f.get("id") == form_id), {})
    return owner.get("attachments") or []


def _safe_attachment_path(request, job_id, filename, form_id=None):
    store = _store(request)
    parts = [job_id, "job", filename] if form_id is None else [job_id, "completion", form_id, filename]
    if any(not part or Path(part).name != part or part in {".", ".."} or "\\" in part for part in parts):
        raise HTTPException(404, "Attachment not found")
    path = store.upload_root.resolve().joinpath(*parts)
    if path.resolve() != path or not path.is_file():
        raise HTTPException(404, "Attachment not found")
    if not can_view_prices(request):
        entries = _recorded_files(store.get_job(job_id), form_id)
        matches = [item for item in entries if
                   (item.get("filename") or item.get("name") if isinstance(item, dict) else item) == filename]
        if not matches or not all(field_media(item) for item in matches):
            raise HTTPException(403, "Only field photos and videos are available here.")
        # Extensions alone do not distinguish a renamed PDF or spreadsheet.
        with path.open("rb") as stream:
            head = stream.read(16)
        if not (head.startswith((b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n", b"GIF87a", b"GIF89a", b"\x1aE\xdf\xa3"))
                or (head.startswith(b"RIFF") and head[8:12] == b"WEBP")
                or head[4:8] in {b"ftyp", b"moov", b"mdat"}):
            raise HTTPException(403, "Only field photos and videos are available here.")
    return path


class IntakeVisit(BaseModel):
    employee_ids: list[str] = Field(default_factory=list, max_length=30)
    time: str = Field(default="", pattern=r"^(?:(?:[01]\d|2[0-3]):[0-5]\d)?$")
    order: int | None = Field(default=None, ge=1, le=99)
    crew_note: str = Field(default="", max_length=600)


class IntakePreferences(BaseModel):
    ranked:list[str]=Field(default_factory=list,max_length=3)
    crew_size:int=Field(default=1,ge=1,le=99)


class JobCreate(BaseModel):
    technician_preferences:IntakePreferences|None=None
    caller_name: str = Field(default="", max_length=240)
    intake_request_id: UUID | None = None
    initial_visit: IntakeVisit | None = None
    supplier_po_reference: str = Field(default="", max_length=100)
    link_supplier_po: bool = False
    kind: str
    date: str
    status: Optional[str] = None

    customer: Optional[str] = ""
    customer_id: Optional[str] = ""
    contact: Optional[str] = ""
    phone: Optional[str] = ""
    cell_phone: Optional[str] = None
    email: Optional[str] = ""
    invoice_email: Optional[str] = None
    address: Optional[str] = ""

    estimate_number: Optional[str] = ""
    invoice_number: Optional[str] = ""
    po_number: Optional[str] = ""

    job_notes: Optional[str] = ""
    office_notes: Optional[str] = ""
    job_number: Optional[str] = ""
    parts_order: Optional[Dict[str, Any]] = None
    invoice_assigned_to: Optional[str] = ""
    quote_assigned_to: Optional[str] = ""
    sent_quote_number: Optional[str] = ""
    followup_job_id: Optional[str] = ""
    followup_job_number: Optional[str] = ""
    source_job_id: Optional[str] = ""
    source_job_number: Optional[str] = ""
    created_by: Optional[str] = ""
    last_modified_by: Optional[str] = ""


class JobUpdate(BaseModel):
    calendar_date_selected: bool = False
    kind: Optional[str] = None
    job_number: Optional[str] = None
    date: Optional[str] = None
    # Keep planned date synchronized when quick-moving a job on the calendar.
    # CalendarStore.update_job already supports these two persisted fields.
    scheduled_date: Optional[str] = None
    scheduled_time: Optional[str] = None
    status: Optional[str] = None

    customer: Optional[str] = None
    customer_id: Optional[str] = None
    caller_name: Optional[str] = None
    contact: Optional[str] = None
    phone: Optional[str] = None
    cell_phone: Optional[str] = None
    email: Optional[str] = None
    invoice_email: Optional[str] = None
    address: Optional[str] = None

    estimate_number: Optional[str] = None
    invoice_number: Optional[str] = None
    po_number: Optional[str] = None

    description: Optional[str] = None
    job_notes: Optional[str] = None
    office_notes: Optional[str] = None
    completion_forms: Optional[List[Dict[str, Any]]] = None
    parts_order: Optional[Dict[str, Any]] = None
    invoice_assigned_to: Optional[str] = None
    quote_assigned_to: Optional[str] = None
    sent_quote_number: Optional[str] = None
    followup_job_id: Optional[str] = None
    followup_job_number: Optional[str] = None
    source_job_id: Optional[str] = None
    source_job_number: Optional[str] = None
    approved: Optional[bool] = None
    approved_at: Optional[str] = None
    created_by: Optional[str] = None
    last_modified_by: Optional[str] = None


class CompletionCreate(BaseModel):
    form_kind: Literal["completion", "recommendation"] | None = None
    form_date: Optional[str] = ""
    technician_name: Optional[str] = ""
    door_type: Optional[str] = ""
    door_record_mode: Literal["auto", "skip", "existing", "new"] = "auto"
    door_location: Optional[str] = ""

    time_in: Optional[str] = ""
    time_out: Optional[str] = ""
    time_onsite_hours: Optional[float] = None

    tech_notes: Optional[str] = ""
    parts_used: Optional[str] = ""
    additional_recommendations: Optional[str] = ""

    recommendations: Optional[str] = ""
    parts_required: Optional[str] = ""
    time_required: Optional[str] = ""
    ready_to_quote: Optional[bool] = False
    rollup_includes_lunch: Optional[bool] = False

    status_update: Optional[str] = ""


class CompletionUpdate(CompletionCreate):
    date: Optional[CalendarDate] = None
    parts_order: Optional[Dict[str, Any]] = None


@router.get("/overview")
def month_overview(request: Request, date_from: CalendarDate, date_to: CalendarDate,
                   x_api_key: Optional[str] = Header(default=None)):
    _require(request, x_api_key)
    if not 0 <= (date_to - date_from).days < 42:
        raise HTTPException(422, "Choose a calendar range of one to 42 days.")
    days = calendar_days(request)
    result = {}
    for ordinal in range(date_from.toordinal(), date_to.toordinal() + 1):
        key = CalendarDate.fromordinal(ordinal).isoformat()
        cards = days.get(key, ())
        if cards:
            result[key] = {"total": len(cards), "preview": [
                {field: card[field] for field in ("customer", "kind", "job_number", "status")}
                for card in visible_jobs(request, cards[:12])
            ]}
    return {"days": result}


@router.get("/day")
def calendar_day(request: Request, date: CalendarDate, page: int = Query(1, ge=1),
                 x_api_key: Optional[str] = Header(default=None)):
    _require(request, x_api_key)
    rows, pagination = page_of(calendar_days(request).get(date.isoformat(), []), page)
    return {"jobs": visible_jobs(request, rows), **pagination}


@router.get("/jobs")
def list_jobs(
    request: Request,
    x_api_key: Optional[str] = Header(default=None),
    date: Optional[str] = None,
    status: Optional[str] = None,
    q: Optional[str] = None,
    limit: int = 200,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    include_visits: bool = False,
):
    _require(request, x_api_key)
    try:
        jobs = _store(request).query_jobs(date=date, status=status, q=q, limit=limit, date_from=date_from, date_to=date_to, **({"include_visits": True} if include_visits else {}))
        return {"ok": True, "jobs": display_jobs(request, jobs)}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/jobs/{job_id}")
def get_job(request: Request, job_id: str, x_api_key: Optional[str] = Header(default=None)):
    _require(request, x_api_key)
    job = _store(request).get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    if (request.session.get("active_platform")=="pds" and job.get("status")=="Done"
            and not job.get("invoice_number") and getattr(request.app.state,"documents_store",None)):
        from app.services.pds_moses_batch import historical_invoice_number
        number=historical_invoice_number(request,job)
        if number:
            job=dict(job,invoice_number=number)
    return {"ok": True, "job": display_jobs(request, [job])[0]}


def _site_billing_email(request, value):
    if value is None:
        return
    if not can_view_prices(request) or request.session.get('active_platform')!='pds':
        raise HTTPException(403,'PDS office access is required to change invoice recipients.')
    from app.services.moses_pds_document_email import _mailboxes
    _mailboxes(value,field='Site invoice email')


def _document_owners(request, fields, job_id=None):
    """Validate changes only. Legacy owner names may outlive a staff account."""
    from app.routers.pds_personal_paperwork import active_owner
    from app.routers.pds_scheduling import _people
    from app.services import pds_document_routing as routing
    if request.session.get("active_platform", "pds") != "pds" or not fields.keys() & routing.FIELDS.values():
        return
    current = _store(request).get_job(job_id) if job_id else {}
    if current is None:
        raise HTTPException(404, "Job not found")
    people = None
    for kind, field in routing.FIELDS.items():
        if field not in fields:
            continue
        target = (fields[field] or "").strip()
        if target == str(routing.owner(current, kind) or "").strip():
            fields.pop(field)
            continue
        if not can_view_prices(request):
            raise HTTPException(403, "PDS office access required for document assignments.")
        if target:
            if people is None:
                people = _people(request)
            if active_owner(target, people) not in {p["id"] for p in routing.eligible(people)}:
                raise HTTPException(422, "Choose a current office employee for each document assignment.")
        fields[field] = target


@router.post("/jobs")
def create_job(request: Request, payload: JobCreate, x_api_key: Optional[str] = Header(default=None)):
    role = _require(request, x_api_key)
    if request.session.get("active_platform", "pds") == "pds":
        from app.services.pds_roles import require_job_author
        require_job_author(getattr(request.state, "auth_role", None) or role)
    _site_billing_email(request,payload.invoice_email)
    from app.routers import pds_scheduling as scheduling
    from app.routers import pds_purchase_orders as orders

    prefs=payload.technician_preferences
    if prefs:
        from app.services import pds_dispatch_ranks as ranks
        ranks.validate(request,prefs.ranked,prefs.crew_size)
        if not payload.intake_request_id or payload.kind not in ('dispatch','sales_lead'):
            raise HTTPException(422,'Preferences require a dispatch or sales-lead intake ID.')
    fields = payload.model_dump(exclude={"technician_preferences","initial_visit", "intake_request_id", "supplier_po_reference", "link_supplier_po"})
    _document_owners(request, fields)
    request_key = ""
    digest = ""
    if payload.intake_request_id:
        user, _ = scheduling._identity(request)
        request_key = f"{user['id']}:{payload.intake_request_id}"
        original = payload.model_dump(mode="json", exclude={"created_by", "last_modified_by"})
        if prefs is None:original.pop('technician_preferences',None)
        if not original.get("cell_phone"):
            original.pop("cell_phone", None)
        if not original.get("caller_name"):
            original.pop("caller_name", None)
        digest = hashlib.sha256(json.dumps(original, sort_keys=True).encode()).hexdigest()
    visit = payload.initial_visit
    if visit is not None:
        scheduling._dispatcher(request)
        try:
            CalendarDate.fromisoformat(payload.date)
        except ValueError:
            raise HTTPException(422, "Choose a valid visit date.")
        if payload.status != "Scheduled":
            raise HTTPException(422, "Choose Scheduled to assign a visit at intake.")
        active = {p["id"] for p in scheduling.assignable_staff(request, visits_only=True)["staff"]}
        if len(set(visit.employee_ids)) != len(visit.employee_ids) or set(visit.employee_ids) - active:
            raise HTTPException(422, "Choose active staff from the crew list.")
        fields["initial_visit"] = dict(employee_ids=visit.employee_ids, time=visit.time,
                                       order=str(visit.order or ""), crew_note=visit.crew_note.strip())
    reference = payload.supplier_po_reference.strip()
    if reference or payload.link_supplier_po:
        scheduling._identity(request)
        if payload.status != "Parts on Order":
            raise HTTPException(422, "Supplier PO references at intake require Parts on Order.")
        fields["supplier_po_reference"] = reference
    editor = editor_fields(request)
    if editor:
        fields.update(editor, created_by=editor["last_modified_by"], created_by_name=editor["last_modified_by_name"])

    if request.session.get("active_platform") == "pds":
        from app.services.pds_job_log import directory_links
        fields["pds_register"] = True
        if payload.date:
            try:
                fields["intake_calendar_date"] = CalendarDate.fromisoformat(payload.date).isoformat()
            except ValueError:
                raise HTTPException(422, "Choose a valid calendar date.")
        crm = getattr(request.app.state, "crm_store", None)
        if payload.kind in {"dispatch", "sales_lead"} and hasattr(crm, "register_ticket_people"):
            fields["_intake_directory"] = crm
        else:
            directory_links(crm, fields)

    def save_ticket():
        store = _store(request)
        if request_key:
            return store.create_job(fields, desk_key=request_key, desk_digest=digest)
        return store.create_job(fields)

    try:
        if payload.link_supplier_po:
            if not request_key or not reference:
                raise HTTPException(422, "Enter the PDS PO number before linking.")
            job = orders.link_new_intake(request, fields, request_key, save_ticket)
        else:
            job = save_ticket()
        if prefs:ranks.initial(request,job['id'],prefs.model_dump())
        return {"ok": True, "job": display_jobs(request, [job])[0]}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.put("/jobs/{job_id}")
def update_job(request: Request, job_id: str, payload: JobUpdate, x_api_key: Optional[str] = Header(default=None)):
    _require(request, x_api_key)
    if payload.calendar_date_selected:
        from app.services.pds_roles import require_job_author
        require_job_author(getattr(request.state, "auth_role", None))
        if request.session.get("active_platform") != "pds" or "date" not in payload.model_fields_set:
            raise HTTPException(422, "Select a PDS calendar date.")
        if payload.date:
            try:
                if CalendarDate.fromisoformat(payload.date).isoformat() != payload.date:
                    raise ValueError
            except ValueError:
                raise HTTPException(422, "Choose a valid calendar date.")
    if 'invoice_email' in payload.model_fields_set:
        _site_billing_email(request, payload.invoice_email or '')
    fields = payload.model_dump(exclude_unset=True)
    _document_owners(request, fields, job_id)
    try:
        job = _store(request).update_job(job_id, {**fields, **editor_fields(request),
            "_pds_update": request.session.get("active_platform") == "pds",
            "_field_edit": not can_view_prices(request),
            "_pds_directory": getattr(request.app.state, "crm_store", None) if request.session.get("active_platform") == "pds" else None})
        return {"ok": True, "job": display_jobs(request, [job])[0]}
    except KeyError:
        raise HTTPException(status_code=404, detail="Job not found")
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.delete("/jobs/{job_id}")
def delete_job(request: Request, job_id: str, x_api_key: Optional[str] = Header(default=None)):
    if _require(request, x_api_key) not in {"office", "office_admin"}:
        raise HTTPException(403, "Office access is required to delete a job.")
    try:
        _store(request).delete_job(job_id, pds=request.session.get("active_platform")=="pds")
        return {"ok": True}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/jobs/{job_id}/checkin/start")
def start_checkin(request: Request, job_id: str, x_api_key: Optional[str] = Header(default=None)):
    _require(request, x_api_key)
    try:
        job = _store(request).start_check_in(job_id, editor=editor_fields(request))
        return {"ok": True, "job": display_jobs(request, [job])[0]}
    except KeyError:
        raise HTTPException(status_code=404, detail="Job not found")


@router.post("/jobs/{job_id}/checkin/stop")
def stop_checkin(request: Request, job_id: str, x_api_key: Optional[str] = Header(default=None)):
    _require(request, x_api_key)
    try:
        job = _store(request).stop_check_in(job_id, editor=editor_fields(request))
        return {"ok": True, "job": display_jobs(request, [job])[0]}
    except KeyError:
        raise HTTPException(status_code=404, detail="Job not found")


def _form_fields(request, payload):
    fields = payload.model_dump(exclude_unset=True)
    name = (fields.get("technician_name") or "").strip().casefold()
    if name and getattr(request, "session", {}).get("active_platform") == "pds" and getattr(request.app.state, "employees_store", None):
        from app.routers.pds_scheduling import _people
        people = [p for p in _people(request) if p["name"].strip().casefold() == name]
        if len(people) == 1:
            fields["technician_id"] = people[0]["id"]
    return fields


@router.post("/jobs/{job_id}/completion")
def add_completion(request: Request, job_id: str, payload: CompletionCreate, x_api_key: Optional[str] = Header(default=None)):
    _require(request, x_api_key)
    try:
        key = request.headers.get("X-Form-Request")
        form = _store(request).add_completion_form(job_id, _form_fields(request, payload), command_id="field-"+UUID(key).hex if key else "", editor=editor_fields(request))
        return {"ok": True, "form": visible_job(request, form)}
    except FieldFormConflict as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except KeyError:
        raise HTTPException(status_code=404, detail="Job not found")
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.put("/jobs/{job_id}/completion/{form_id}")
def update_completion(
    request: Request,
    job_id: str,
    form_id: str,
    payload: CompletionUpdate,
    x_api_key: Optional[str] = Header(default=None),
):
    _require(request, x_api_key)
    try:
        fields = dict(_form_fields(request, payload), _field_edit=not can_view_prices(request))
        form = _store(request).update_completion_form(job_id, form_id, fields, editor=editor_fields(request))
        return {"ok": True, "form": visible_job(request, form)}
    except KeyError:
        raise HTTPException(status_code=404, detail="Completion form not found")
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/jobs/{job_id}/attachments")
async def upload_job_attachments(
    request: Request,
    job_id: str,
    x_api_key: Optional[str] = Header(default=None),
    files: List[UploadFile] = File(...),
):
    _require(request, x_api_key)
    try:
        blobs = await _bounded_calendar_files(files)
        saved = _store(request).add_job_attachments(job_id, blobs, editor=editor_fields(request))
        return {"ok": True, "files": visible_attachments(request, saved)}
    except KeyError:
        raise HTTPException(status_code=404, detail="Job not found")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.delete("/jobs/{job_id}/attachment-records/{attachment_id}")
@router.delete("/jobs/{job_id}/completion/{form_id}/attachment-records/{attachment_id}")
def remove_attachment(request: Request, job_id: str, attachment_id: UUID, form_id: Optional[str] = None,
                      x_api_key: Optional[str] = Header(default=None)):
    from app.services.pds_conversation_tasks import visible_job as can_access_job
    _require(request, x_api_key)
    if request.session.get("active_platform") != "pds":
        raise HTTPException(403, "Open the PDS ticket to remove an attachment.")
    def can_remove(job):
        if not can_access_job(request, job):
            return False
        return can_view_prices(request) or any(
            isinstance(item, dict) and item.get("attachment_id") == attachment_id.hex and field_media(item)
            for item in _recorded_files(job, form_id))
    try:
        _store(request).remove_attachment(job_id, attachment_id.hex, form_id, editor=editor_fields(request),
                                          can_edit=can_remove)
    except KeyError:
        raise HTTPException(404, "Attachment not found on this ticket.")
    return {"ok": True}


@router.get("/jobs/{job_id}/attachments/{filename}")
def get_job_attachment(
    request: Request,
    job_id: str,
    filename: str,
    x_api_key: Optional[str] = Header(default=None),
    inline: bool = Query(default=False),
):
    _require(request, x_api_key)
    path = _safe_attachment_path(request, job_id, filename)
    media_type = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
    return FileResponse(path=str(path), media_type=media_type, filename=path.name,
                        headers={"Cache-Control":"private, no-store", "X-Content-Type-Options":"nosniff"},
                        content_disposition_type="inline" if inline else "attachment")


@router.post("/jobs/{job_id}/completion/{form_id}/attachments")
async def upload_completion_attachments(
    request: Request,
    job_id: str,
    form_id: str,
    x_api_key: Optional[str] = Header(default=None),
    files: List[UploadFile] = File(...),
):
    _require(request, x_api_key)
    try:
        blobs = await _bounded_calendar_files(files)
        key = request.headers.get("X-Photo-Request")
        if key and len(blobs) != 1:
            raise HTTPException(400, "A photo request ID applies to one file.")
        saved = await run_in_threadpool(_store(request).add_completion_attachments, job_id, form_id, blobs,
                                        upload_key=UUID(key).hex if key else "", editor=editor_fields(request))
        return {"ok": True, "files": visible_attachments(request, saved)}
    except KeyError:
        raise HTTPException(status_code=404, detail="Completion form not found")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/jobs/{job_id}/completion/{form_id}/attachments/{filename}")
def get_completion_attachment(
    request: Request,
    job_id: str,
    form_id: str,
    filename: str,
    x_api_key: Optional[str] = Header(default=None),
    inline: bool = Query(default=False),
):
    _require(request, x_api_key)
    path = _safe_attachment_path(request, job_id, filename, form_id)
    media_type = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
    return FileResponse(path=str(path), media_type=media_type, filename=path.name,
                        headers={"Cache-Control":"private, no-store", "X-Content-Type-Options":"nosniff"},
                        content_disposition_type="inline" if inline else "attachment")


@router.get("/jobs/{job_id}/quick-read")
def quick_read(request: Request, job_id: str):
    from app.services.pds_quick_read import quick_read as summarize
    if request.session.get("active_platform") != "pds" or not getattr(request.state, "auth_user", None):
        raise HTTPException(403, "Open the PDS workspace to read this ticket.")
    job = get_job(request, job_id, None)["job"]
    return {"job_id": job_id, "sections": summarize(job, photo_links=True)}



class BriefSelection(BaseModel):
    id: str = Field(default="",max_length=160)
    index: int | None = Field(default=None,ge=0)
    identity: list[str] = Field(default_factory=list,max_length=3)


class BriefRequest(BaseModel):
    selection: BriefSelection | None = None
    question: str = Field(default="",max_length=900)
    previous_questions: list[str] = Field(default_factory=list,max_length=4)


@router.post("/jobs/{job_id}/document-brief")
def document_brief(request: Request, job_id: str, payload: BriefRequest):
    from app.routers.pds_scheduling import _identity
    from app.services import pds_document_brief
    _identity(request)
    job=get_job(request,job_id,None)["job"]
    prepared=pds_document_brief.prepare(request,job,payload.selection)
    brief=visible_job(request, prepared)
    # Links were built by the server using already-filtered photo records.
    brief["photos"]=prepared.get("photos", [])
    if payload.question.strip():
        previous=[q[:900] for q in payload.previous_questions]
        answer=pds_document_brief.answer(brief,payload.question.strip(),previous)
        return {"answer":answer if can_view_prices(request) else scope_text(answer)}
    return brief
