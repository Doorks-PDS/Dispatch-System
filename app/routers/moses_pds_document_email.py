"""PDS document email workflow: preview -> proposal -> approved Resend send."""
from fastapi import APIRouter, Request
from pydantic import BaseModel, Field, StrictBool
from app.services import moses_pds_document_email as delivery

router = APIRouter(prefix='/moses-pds-email', tags=['moses-pds-email'])

class Approval(BaseModel):
    approve: bool

class Recipients(BaseModel):
    text: str | None = Field(default=None, min_length=1, max_length=12000)
    attachment_ids: list[str] = Field(default_factory=list, max_length=10)
    preview_fingerprint: str = Field(default='', max_length=64)
    po_update: StrictBool = False
    invoice_copy: StrictBool = False
    resend_of: str = Field(default="", max_length=64)
    covers_followup: StrictBool = False
    to: str | list[str] = Field(max_length=1500)
    cc: str | list[str] = Field(default='', max_length=1500)

class UnsentReview(BaseModel):
    fingerprint: str = Field(min_length=64, max_length=64, pattern=r'^[a-f0-9]{64}$')
    document_number: str = Field(min_length=7, max_length=30)
    confirm_provider_not_sent: StrictBool = False

@router.get('/review-queue')
def review_queue(request: Request):
    return delivery.review_queue(request)

@router.get('/activity')
def document_activity(request: Request, month: str):
    from app.routers.pds_office_reports import _office
    _office(request)
    from app.services.pds_document_activity import report
    return report(request, month)

class BillingEmail(BaseModel):
    customer_id: str = Field(min_length=1, max_length=150)
    email: str = Field(min_length=1, max_length=1500)
    expected: str = Field(max_length=1500)


@router.post('/invoice/{number}/billing-email')
def confirm_billing(number: str, payload: BillingEmail, request: Request):
    return delivery.confirm_billing(request, number, payload.customer_id, payload.email, payload.expected)


@router.get('/{kind}/{number}/preview')
def preview(kind: str, number: str, request: Request, po_update: bool=False, invoice_copy: bool=False):
    return delivery.preview(request, kind, number, po_update=po_update, invoice_copy=invoice_copy)

@router.post('/{kind}/{number}/proposal')
def propose(kind: str, number: str, request: Request, payload: Recipients | None = None):
    note = delivery.selected_note(kind, payload.po_update, payload.invoice_copy) if payload else ''
    return delivery.propose(request, kind, number, payload.model_dump(exclude={'po_update','invoice_copy'}) if payload else None,
                            **({'service_note':note} if note else {}))

@router.post('/proposals/{proposal_id}/decision')
def decide(proposal_id: str, payload: Approval, request: Request):
    return delivery.decide(request, proposal_id, payload.approve)

class FollowupChoice(BaseModel):
    accept: StrictBool


@router.post('/proposals/{proposal_id}/followup')
def choose_followup(proposal_id: str, payload: FollowupChoice, request: Request):
    return delivery.choose_followup(request, proposal_id, payload.accept)


@router.post('/proposals/{proposal_id}/resolve-unsent')
def resolve_unsent(proposal_id: str, payload: UnsentReview, request: Request):
    return delivery.resolve_unsent(request, proposal_id, payload.fingerprint,
                                  payload.document_number, payload.confirm_provider_not_sent)

@router.get('/{kind}/{number}/history')
def history(kind: str, number: str, request: Request):
    return {'items': delivery.history(request, kind, number)}
