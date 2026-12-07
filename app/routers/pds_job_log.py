"""Office register and one-time worksheet setup, independent of old dispatch tickets."""
import csv
import hashlib
import json
import re
from uuid import UUID

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile

from app.routers.pds_scheduling import _dispatcher, _identity
from app.services import pds_job_log as log


router = APIRouter(prefix="/pds-job-log", tags=["Job Log"])


def valid_month(month):
    value = month or log.office_day()[:7]
    if not re.fullmatch(r"20[0-9]{2}-(?:0[1-9]|1[0-2])", value):
        raise HTTPException(422, "Choose a month between 2000 and 2099.")
    return value


@router.get("/preview")
@router.post("/reserve/{intake_id}")
def preview(request: Request, intake_id: UUID | None = None):
    from app.services.pds_roles import require_job_author
    user, role = _identity(request)
    require_job_author(role)
    key = f"{user['id']}:{intake_id}" if intake_id else ""
    return {"job_number": request.app.state.calendar_store.preview_intake_number(key)}


@router.get("")
def monthly(request: Request, month: str = "", q: str = Query("", max_length=250),
            offset: int = Query(0, ge=0), limit: int = Query(75, ge=1, le=200)):
    _dispatcher(request)
    return request.app.state.calendar_store.monthly_job_log(valid_month(month), q, offset, limit)


@router.post("/setup")
def setup(request: Request, upload: UploadFile = File(...), month: str = Form(...),
          columns: str = Form("{}"), commit: bool = Form(False)):
    _dispatcher(request)
    month = valid_month(month)
    content = upload.file.read(5 * 1024 * 1024 + 1)
    if len(content) > 5 * 1024 * 1024:
        raise HTTPException(413, "Choose a CSV under 5 MB.")
    try:
        selected = json.loads(columns)
        if not isinstance(selected, dict) or selected.keys() - log.COLUMNS.keys():
            raise ValueError("Invalid column selection.")
        parsed = log.parse_csv(content, month, selected)
        fingerprint = hashlib.sha256(content + month.encode() + json.dumps(parsed["mapping"], sort_keys=True).encode()).hexdigest()
        user = request.state.auth_user
        return request.app.state.calendar_store.seed_job_log(parsed, month, fingerprint,
                user.get("name") or user["id"], commit)
    except (ValueError, csv.Error) as error:
        raise HTTPException(422, str(error)) from error


@router.patch("/history")
def edit_history(request: Request, payload: dict):
    _dispatcher(request)
    fields=payload.get("fields")
    if not isinstance(fields,dict) or not fields or fields.keys()-{"customer","caller_name","contact","address","description"}:
        raise HTTPException(422,"Choose valid Job Log fields.")
    if not isinstance(payload.get("key"),str) or any(not isinstance(v,str) or len(v)>10000 for v in fields.values()):
        raise HTTPException(422,"Invalid Job Log edit.")
    try:
        request.app.state.calendar_store.edit_log_history(payload["key"], fields)
    except KeyError:
        raise HTTPException(404,"Job Log entry unavailable.")
    except ValueError as error:
        raise HTTPException(409,str(error))
    return {"ok": True}
