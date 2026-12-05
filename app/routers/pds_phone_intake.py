"""Receive a caller-confirmed intake from the PDS voice agent."""
import hashlib
import io
import json
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED
import os
import re
import secrets
from typing import Literal

from fastapi import APIRouter, Header, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator

from app.services.pds_sick_leave import office_today

router = APIRouter(prefix="/pds-phone", tags=["PDS phone intake"])


class Call(BaseModel):
    call_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,120}$")
    agent_id: str = Field(min_length=1, max_length=120)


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


def confirmed_fields(payload: IntakeCall, authorization: str):
    secret = os.getenv("PDS_PHONE_INTAKE_SECRET", "").strip()
    agent_id = os.getenv("PDS_PHONE_AGENT_ID", "").strip()
    if len(secret) < 32 or not agent_id:
        raise HTTPException(503, "Phone intake is not configured.")
    if not secrets.compare_digest(authorization.encode(), ("Bearer " + secret).encode()) or payload.call.agent_id != agent_id:
        raise HTTPException(403, "Phone intake credential was not accepted.")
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
    job = request.app.state.calendar_store.create_job(
        {**fields, **directory_ids(request, fields), **actor, "date":office_today().isoformat()},
        intake_id=key, intake_digest=digest)
    # Subsequent corrections or a second site on the same call require office follow-up.
    original = job.get("reception_intake_digest")
    same_request = original == digest if original else all(str(job.get(k) or "") == v for k, v in fields.items())
    if not same_request:
        raise HTTPException(409, "A different intake already exists for this call. Transfer to the office for changes.")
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


@router.get("/status")
def office_status(request: Request):
    from app.routers.pds_customer_portal import office
    office(request)
    configured = bool(os.getenv("PDS_PHONE_AGENT_ID", "").strip()) and len(os.getenv("PDS_PHONE_INTAKE_SECRET", "").strip()) >= 32
    jobs = [job for job in request.app.state.calendar_store.list_jobs() if job.get("created_by") == "pds-phone"]
    jobs.sort(key=lambda job: job.get("created_at", ""), reverse=True)
    return {"configured": configured, "received": len(jobs), "recent": [
        {key: job.get(key, "") for key in ("id","job_number","customer","kind","date")} for job in jobs[:12]]}

def starter_bytes():
    folder = Path(__file__).resolve().parents[1] / "resources" / "pds_receptionist"
    buffer = io.BytesIO()
    with ZipFile(buffer, "w", compression=ZIP_DEFLATED) as kit:
        for name in ("START-HERE.md", "moses-prompt.txt"):
            kit.write(folder / name, name)
        kit.writestr("function-parameters.json", json.dumps(Intake.model_json_schema(), indent=2))
    return buffer.getvalue()


@router.get("/starter.zip")
def starter(request: Request):
    from app.routers.pds_customer_portal import office
    office(request)
    return Response(starter_bytes(), media_type="application/zip", headers={
        "Content-Disposition": 'attachment; filename="Moses-Receptionist-Starter.zip"',
        "Cache-Control": "private, no-store"
    })
