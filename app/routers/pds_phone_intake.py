"""Receive a caller-confirmed intake from the PDS voice agent."""
import hashlib
import io
import json
from datetime import datetime, timezone
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED
import os
import re
import secrets
from typing import Literal

from fastapi import APIRouter, Header, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator

from app.services.pds_catalog_guard import catalog_lock, atomic_json
from app.services.pds_sick_leave import office_today

router = APIRouter(prefix="/pds-phone", tags=["PDS phone intake"])


class Call(BaseModel):
    call_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,120}$")
    agent_id: str = Field(min_length=1, max_length=120)
    from_number: str | None = Field(default=None, max_length=64)


class CallerContext(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    company: str = Field(default="", max_length=200)
    contact: str = Field(default="", max_length=160)
    phone: str = Field(default="", max_length=35)
    address: str = Field(default="", max_length=400)
    issue: str = Field(default="", max_length=1000)
    requested_day: str = Field(default="", max_length=35)
    crew_size: int | None = Field(default=None, ge=1, le=12)


class ContextCall(BaseModel):
    call: Call
    args: CallerContext


class Intake(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    kind: Literal["dispatch", "sales_lead"]
    customer: str = Field(min_length=1, max_length=200)
    address: str = Field(min_length=1, max_length=400)
    contact: str = Field(min_length=1, max_length=160)
    phone: str = Field(min_length=7, max_length=35)
    job_notes: str = Field(min_length=3, max_length=1800)
    confirmed: StrictBool

    @field_validator("phone")
    @classmethod
    def callback_number(cls, value):
        if not re.fullmatch(r"[+()0-9 .-]+", value) or not 7 <= len(re.sub(r"\D", "", value)) <= 15:
            raise ValueError("A callback number is required")
        return value


class IntakeCall(BaseModel):
    call: Call
    args: Intake


def authorize_call(payload, authorization: str):
    secret = os.getenv("PDS_PHONE_INTAKE_SECRET", "").strip()
    agent_id = os.getenv("PDS_PHONE_AGENT_ID", "").strip()
    if len(secret) < 32 or not agent_id:
        raise HTTPException(503, "Phone intake is not configured.")
    if not secrets.compare_digest(authorization.encode(), ("Bearer " + secret).encode()) or payload.call.agent_id != agent_id:
        raise HTTPException(403, "Phone intake credential was not accepted.")

@router.post("/caller-context")
def caller_context(payload: ContextCall, request: Request, authorization: str = Header(default="")):
    from app.services.reception_evidence import phone_context
    authorize_call(payload, authorization)
    fields = payload.args.model_dump()
    fields["phone"] = fields["phone"] or payload.call.from_number or ""
    return phone_context(request, fields)


def confirmed_fields(payload, authorization: str):
    authorize_call(payload, authorization)
    if not payload.args.confirmed:
        raise HTTPException(422, "Read back the details and ask the caller to confirm.")
    return payload.args.model_dump(exclude={"confirmed"})


@router.post("/practice-intake")
def practice(payload: IntakeCall, authorization: str = Header(default="")):
    fields = confirmed_fields(payload, authorization)
    return {"practice": True, "saved": False, "appointment_confirmed": False, "readback": fields}


def directory_ids(request, fields):
    # Keep the caller's wording and callback; staff directory details stay inside Doorks.
    from app.services.moses_intake_directory import address_key, resolve
    candidate = dict(fields)
    resolve(request, {"fields": candidate}, fields)
    if address_key(candidate["address"]) != address_key(fields["address"]):
        candidate.pop("address_id", None)
    return {k: candidate[k] for k in ("customer_id", "address_id", "contact_id") if candidate.get(k)}


@router.post("/intake")
def intake(payload: IntakeCall, request: Request, authorization: str = Header(default="")):
    fields = confirmed_fields(payload, authorization)
    # One confirmed intake per call. CalendarStore checks this key inside its write transaction.
    key = "pds-phone-" + hashlib.sha256(payload.call.call_id.encode()).hexdigest()
    actor = {"created_by":"pds-phone", "created_by_name":"Moses · phone",
             "last_modified_by":"pds-phone", "last_modified_by_name":"Moses · phone"}
    digest = hashlib.sha256(json.dumps(fields, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    links = directory_ids(request, fields)
    job = request.app.state.calendar_store.create_job(
        {**fields, **links, **actor, "pds_register": True, "caller_name": fields.get("contact", ""),
         "caller_contact_id": links.get("contact_id", ""), "date":office_today().isoformat()},
        intake_id=key, intake_digest=digest)
    # Subsequent corrections or a second site on the same call require office follow-up.
    original = job.get("reception_intake_digest")
    same_request = original == digest if original else all(str(job.get(k) or "") == v for k, v in fields.items())
    if not same_request:
        raise HTTPException(409, "A different intake already exists for this call. Transfer to the office for changes.")
    from app.routers.pds_moses_center import phone_case
    phone_case(request,key,fields,job)
    return {"saved":True, "reference":job["job_number"], "kind":job["kind"], "appointment_confirmed":False}


class Rehearsal(BaseModel):
    message: str = Field(min_length=3, max_length=2500)


@router.post("/office-rehearsal")
def office_rehearsal(payload: Rehearsal, request: Request):
    from app.routers.pds_customer_portal import office
    from app.services.moses_reception_intake import extract
    office(request)
    fields = extract(payload.message)
    required = ("customer", "address", "contact", "phone", "job_notes")
    return {"readback": {key: fields[key] for key in required if fields.get(key)},
            "missing": [key for key in required if not fields.get(key)], "saved": False}


class PhoneMessage(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    kind: Literal["voicemail", "inquiry"]
    contact: str = Field(min_length=1, max_length=160)
    phone: str = Field(min_length=7, max_length=35)
    message: str = Field(min_length=3, max_length=1800)
    confirmed: StrictBool

    @field_validator("phone")
    @classmethod
    def callback(cls, value):
        return Intake.callback_number(value)


class MessageCall(BaseModel):
    call: Call
    args: PhoneMessage


def message_path(request):
    root = getattr(request.app.state, 'data_dir', None)
    if not root:
        raise HTTPException(503, "Phone message storage unavailable")
    return Path(root) / 'pds_receptionist' / 'messages.json'


def read_messages(path):
    try:
        data = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
        if not isinstance(data, dict) or any(not isinstance(v, dict) for v in data.values()):
            raise ValueError
        return data
    except (ValueError, OSError) as exc:
        raise HTTPException(503, "Phone messages could not be loaded") from exc


@router.post("/message")
def leave_message(payload: MessageCall, request: Request, authorization: str = Header(default="")):
    fields = confirmed_fields(payload, authorization)
    ident = hashlib.sha256(payload.call.call_id.encode()).hexdigest()
    path = message_path(request)
    with catalog_lock(path):
        rows = read_messages(path)
        previous = rows.get(ident)
        if previous:
            if any(previous.get(key) != value for key, value in fields.items()):
                raise HTTPException(409, "A different message was already filed for this call")
        else:
            rows[ident] = {**fields, "id":ident, "created_at":datetime.now(timezone.utc).isoformat(), "handled":False}
            atomic_json(path, rows)
    from app.routers.pds_moses_center import phone_case
    phone_case(request,'pds-phone-message-'+ident,fields)
    return {"saved":True, "kind":fields["kind"]}


@router.post("/practice-message")
def practice_message(payload: MessageCall, authorization: str = Header(default="")):
    return {"practice":True, "saved":False, "readback":confirmed_fields(payload, authorization)}


@router.post("/messages/{message_id}/handled")
def handle_message(message_id: str, request: Request):
    from app.routers.pds_customer_portal import office
    office(request)
    # Follow the same case-then-message lock order as office review and recover on retry.
    from app.routers import pds_moses_center as center
    with center.database(request) as db:
        db.execute('BEGIN IMMEDIATE')
        found=db.execute('SELECT data FROM cases WHERE source=?',('pds-phone-message-'+message_id,)).fetchone()
        mark_message(request,message_id,True)
        if found:
            row=json.loads(found[0])
            if row['state']=='Review':
                row.update(state='Resolved',version=row['version']+1)
                row['history'].append(dict(at=center.now(),actor=request.state.auth_user['id'],action='Handled in Phone intake'))
                db.execute('UPDATE cases SET data=? WHERE id=?',(json.dumps(row),row['id']))
    return {"handled":True}


def mark_message(request,message_id,handled):
    path = message_path(request)
    with catalog_lock(path):
        rows = read_messages(path)
        if message_id not in rows:
            raise HTTPException(404, "Message not found")
        if bool(rows[message_id].get('handled'))!=handled:
            rows[message_id].update(handled=handled, handled_at=datetime.now(timezone.utc).isoformat(),
                                    handled_by=request.state.auth_user["id"] if handled else '')
            atomic_json(path, rows)


@router.get("/status")
def office_status(request: Request):
    from app.routers.pds_customer_portal import office
    office(request)
    configured = bool(os.getenv("PDS_PHONE_AGENT_ID", "").strip()) and len(os.getenv("PDS_PHONE_INTAKE_SECRET", "").strip()) >= 32
    jobs = [job for job in request.app.state.calendar_store.list_jobs() if job.get("created_by") == "pds-phone"]
    jobs.sort(key=lambda job: job.get("created_at", ""), reverse=True)
    messages = sorted(read_messages(message_path(request)).values(), key=lambda row:row["created_at"], reverse=True)
    return {"configured": configured, "received": len(jobs),
            "totals": {kind:sum(job.get("kind") == kind for job in jobs) for kind in ("dispatch","sales_lead")},
            "messages": [row for row in messages if not row.get("handled")],
            "recent": [
        {key: job.get(key, "") for key in ("id","job_number","customer","kind","date")} for job in jobs[:100]]}

def starter_bytes(lessons=()):
    folder = Path(__file__).resolve().parents[1] / "resources" / "pds_receptionist"
    buffer = io.BytesIO()
    with ZipFile(buffer, "w", compression=ZIP_DEFLATED) as kit:
        for name in ("START-HERE.md", "moses-prompt.txt"):
            if name=="moses-prompt.txt" and lessons:
                kit.writestr(name, (folder / name).read_text() +
                    "\nOwner-reviewed call handling preferences. Existing caller verification and dispatch rules take precedence.\n" +
                    "\n".join("- "+lesson for lesson in lessons))
            else:
                kit.write(folder / name, name)
        kit.writestr("caller-context-parameters.json", json.dumps(CallerContext.model_json_schema(), indent=2))
        kit.writestr("message-parameters.json", json.dumps(PhoneMessage.model_json_schema(), indent=2))
        kit.writestr("function-parameters.json", json.dumps(Intake.model_json_schema(), indent=2))
    return buffer.getvalue()


@router.get("/starter.zip")
def starter(request: Request):
    from app.routers.pds_customer_portal import office
    office(request)
    from app.services.assistant_teaching import active_lessons
    return Response(starter_bytes(active_lessons(request,"pds","receptionist")), media_type="application/zip", headers={
        "Content-Disposition": 'attachment; filename="Moses-Receptionist-Starter.zip"',
        "Cache-Control": "private, no-store"
    })
