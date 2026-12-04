"""Receive a caller-confirmed intake from the PDS voice agent."""
import hashlib
import os
import re
import secrets
from typing import Literal

from fastapi import APIRouter, Header, HTTPException, Request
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


@router.post("/intake")
def intake(payload: IntakeCall, request: Request, authorization: str = Header(default="")):
    secret = os.getenv("PDS_PHONE_INTAKE_SECRET", "").strip()
    agent_id = os.getenv("PDS_PHONE_AGENT_ID", "").strip()
    if len(secret) < 32 or not agent_id:
        raise HTTPException(503, "Phone intake is not configured.")
    if not secrets.compare_digest(authorization.encode(), ("Bearer " + secret).encode()) or payload.call.agent_id != agent_id:
        raise HTTPException(403, "Phone intake credential was not accepted.")
    if not payload.args.confirmed:
        raise HTTPException(422, "Read back the details and ask the caller to confirm.")
    fields = payload.args.model_dump(exclude={"confirmed"})
    # One confirmed intake per call. CalendarStore checks this key inside its write transaction.
    key = "pds-phone-" + hashlib.sha256(payload.call.call_id.encode()).hexdigest()
    actor = {"created_by":"pds-phone", "created_by_name":"Moses · phone",
             "last_modified_by":"pds-phone", "last_modified_by_name":"Moses · phone"}
    job = request.app.state.calendar_store.create_job(
        {**fields, **actor, "date":office_today().isoformat()}, intake_id=key)
    # Subsequent corrections or a second site on the same call require office follow-up.
    if any(str(job.get(k) or "") != str(v) for k, v in fields.items()):
        raise HTTPException(409, "A different intake already exists for this call. Transfer to the office for changes.")
    return {"saved":True, "reference":job["job_number"], "kind":job["kind"], "appointment_confirmed":False}


@router.get("/status")
def office_status(request: Request):
    from app.routers.pds_customer_portal import office
    office(request)
    configured = bool(os.getenv("PDS_PHONE_AGENT_ID", "").strip()) and len(os.getenv("PDS_PHONE_INTAKE_SECRET", "").strip()) >= 32
    jobs = [job for job in request.app.state.calendar_store.list_jobs() if job.get("created_by") == "pds-phone"]
    jobs.sort(key=lambda job: job.get("created_at", ""), reverse=True)
    return {"configured": configured, "received": len(jobs), "recent": [
        {key: job.get(key, "") for key in ("id","job_number","customer","kind","date")} for job in jobs[:12]]}
