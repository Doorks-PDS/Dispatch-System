"""Office-admin approval workflow for PDS Scheduler notification email."""
from fastapi import APIRouter, Request
from pydantic import BaseModel, Field
from app.services import pds_schedule_notifications as notifications

router=APIRouter(prefix='/pds-schedule-notifications',tags=['pds-schedule-notifications'])

class Proposal(BaseModel):
    job_id:str
    recipient:str
    category:str
    subject:str
    message:str
    visit:dict[str,str] | None = None

class Decision(BaseModel):
    approve:bool

@router.get('/email/readiness')
def email_readiness(request:Request):
    return notifications.email_readiness(request)

@router.post('/email/proposals')
def propose(payload:Proposal,request:Request):
    return notifications.propose(request,payload.job_id,payload.recipient,payload.category,payload.subject,payload.message,visit=payload.visit)

@router.get('/jobs/{job_id}/email-history')
def history(job_id:str,request:Request):
    return notifications.history(request,job_id)

@router.post('/email/proposals/{proposal_id}/decision')
def decide(proposal_id:str,payload:Decision,request:Request):
    return notifications.decide(request,proposal_id,payload.approve)

from datetime import date
from typing import Literal

class CrewReminder(BaseModel):
    day: date
    channels: list[Literal["email", "sms"]] = Field(min_length=1, max_length=2)
    recipient_ids: list[str] | None = Field(default=None, max_length=200)
    quick_message: str = Field(default="", max_length=600)
    personal_notes: dict[str,str] = Field(default_factory=dict, max_length=200)
    visit_notes: dict[str,str] = Field(default_factory=dict, max_length=500)
    job_id: str = Field(default="", max_length=100)
    visit_id: str = Field(default="", max_length=100)
    fingerprint: str = Field(default="", max_length=64)

    approved_deliveries: list[tuple[str, Literal["email", "sms"]]] | None = None

    def options(self):
        return self.model_dump(exclude={"day", "channels", "fingerprint"})


@router.post('/staff/reminder-preview')
def staff_preview(payload: CrewReminder, request: Request):
    from app.services.pds_crew_reminders import run
    return run(request, payload.day.isoformat(), payload.channels, preview=True, **payload.options())


@router.post('/staff/remind')
def staff_reminder(payload: CrewReminder, request: Request):
    from app.services.pds_crew_reminders import run
    return run(request, payload.day.isoformat(), payload.channels, send=True,
               expected=payload.fingerprint, **payload.options())
