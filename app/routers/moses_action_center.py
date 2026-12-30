"""Moses Action Center queues, office draft editing and reviewed delivery."""
from fastapi import APIRouter, Request
from pydantic import BaseModel, Field
from app.services.moses_action_center import overview, pds_draft_detail

router = APIRouter(prefix='/moses-action-center', tags=['moses-action-center'])


@router.get('/overview')
def current_work(request: Request):
    return overview(request)


@router.get('/pds/drafts/{draft_id}')
def draft_detail(draft_id: str, request: Request):
    return pds_draft_detail(request, draft_id)


@router.get('/pds/jobs/{job_id}/context')
def job_context(job_id: str, request: Request):
    from app.services.moses_pds_job_context import inspect
    return inspect(request, job_id)

@router.get('/pds/document-emails/pending')
def pending_document_emails(request: Request):
    from app.services.moses_pds_document_actions import pending
    return pending(request)


@router.get('/pds/operations/board')
def operations_board(request:Request):
    from app.services.moses_pds_operations_plan import board
    return board(request)

@router.get('/pds/operations/receipts')
def saved_operation_receipts(request:Request):
    from app.services.moses_pds_operations_plan import receipts
    return receipts(request)

@router.get('/pds/operations/invoice-handoff/{job_id}')
def verified_invoice_handoff(job_id:str,request:Request):
    from app.services.moses_pds_invoice_plan import inspect
    return inspect(request,job_id)

@router.post('/pds/operations/prepare-invoice-handoffs')
def prepare_invoice_handoffs(request:Request):
    from app.services.moses_pds_invoice_plan import prepare
    return prepare(request)

@router.get('/pds/jobs/{job_id}/estimate-scopes')
def pds_estimate_scopes(job_id: str, request: Request):
    from app.services.moses_pds_estimate_scopes import inspect
    return inspect(request, job_id)

from typing import Literal
from app.services import pds_document_queue

@router.get('/pds/document-work')
def document_work(request: Request):
    return pds_document_queue.board(request)

@router.post('/pds/document-work/{kind}/prepare')
def prepare_document_work(kind: Literal['estimate','invoice'], request: Request):
    return pds_document_queue.board(request,prepare=kind)

@router.post('/pds/jobs/{job_id}/scope-suggestions')
def suggest_scopes(job_id:str, count:int, request: Request):
    return pds_document_queue.split(request,job_id,count)


class ScopeEdit(BaseModel):
    scope: str = Field(min_length=1, max_length=12000)
    previous: str
    digest: str = Field(min_length=64, max_length=64)


@router.put('/pds/document-work/{kind}/{job_id}/scope')
def save_packet_scope(kind: str, job_id: str, payload: ScopeEdit, request: Request):
    from app.services.pds_document_queue import save_scope
    return save_scope(request, kind, job_id, payload.digest, payload.previous, payload.scope)


@router.get('/pds/ready-to-schedule')
def ready_to_schedule(request: Request):
    return {"items": pds_document_queue.ready_to_schedule(request)}


@router.get('/pds/quickbooks-handoff')
def quickbooks_handoff(request: Request):
    from app.services.pds_quickbooks_bridge import handoff_counts
    return handoff_counts(request)


@router.get('/pds/quickbooks-queue')
def quickbooks_queue(request: Request):
    from app.services.pds_quickbooks_bridge import job_flow_queue
    return job_flow_queue(request)


from app.services import pds_moses_batch as billing_board
from app.services.pds_roles import may_purchase


class BoardTicket(BaseModel):
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    number: str = Field(default="", max_length=40)


class BoardStage(BoardTicket):
    verified_lines: bool = Field(default=False, strict=True)


class BoardPrepare(BoardTicket):
    estimate_number: str = Field(default="", pattern=r"^RE[0-9]+$|^$")
    use_field_notes: bool = Field(default=False, strict=True)
    use_quoted_work: bool = Field(default=False, strict=True)


class BoardEdit(BoardTicket):
    editor: dict
    reviewed: bool = False


class QuickEdit(BaseModel):
    model_config = {"extra": "forbid"}
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    editor: dict
    acknowledged: list[str] = Field(default_factory=list)


class BoardConfirmation(BaseModel):
    number: str = Field(min_length=1,max_length=40)
    proposal_id: str = Field(min_length=1,max_length=80)
    fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")


@router.get('/pds/billing-board')
def billing_tickets(request: Request, saved: bool = False, personal: bool = False):
    board = {**({"other_drafts":billing_board.other_drafts(request)} if saved else {}),"rows":billing_board.rows(request,saved=saved),"can_prepare":request.state.auth_role in {"office","office_admin"},
            "can_purchase":may_purchase(request,"pds")}
    if personal:
        from app.routers.pds_scheduling import _people
        from app.services.pds_document_routing import personal_board
        return personal_board(request, board, _people(request), billing_board.queue.job_index(request))
    return board


class CustomerPODecision(BaseModel):
    model_config = {"extra": "forbid"}
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    decision: Literal["apply", "dismiss"]
    po_number: str = Field(default="", max_length=80)
    verified: bool = Field(default=False, strict=True)


@router.get('/pds/billing-board/po-replies')
def po_replies(request: Request):
    from app.services.pds_po_review_queue import reviews
    return {"items": reviews(request)}


@router.post('/pds/billing-board/po-replies/{ident}/decision')
def decide_po_reply(ident: str, payload: CustomerPODecision, request: Request):
    from app.services.pds_po_review_queue import decide
    return decide(request, ident, payload)


class EmailReview(BoardStage):
    model_config = {"extra": "forbid"}
    kind: Literal["estimate", "invoice"]
    job_id: str = Field(default="", max_length=100)


class EmailApproval(BoardTicket):
    model_config = {"extra": "forbid"}
    kind: Literal["estimate", "invoice"]
    job_id: str = Field(default="", max_length=100)
    approve: bool = Field(strict=True)


@router.post('/pds/billing-board/email/review')
def review_outbox_item(payload: EmailReview,request: Request):
    from app.services import pds_billing_outbox
    return pds_billing_outbox.review(request, **payload.model_dump())


@router.post('/pds/billing-board/email/send')
def approve_outbox_item(payload: EmailApproval,request: Request):
    from app.services import pds_billing_outbox
    return pds_billing_outbox.approve(request, **payload.model_dump())


class BoardUpload(BaseModel):
    version: str = Field(pattern=r"^[a-f0-9]{64}$")
    uploaded: bool
    method: Literal["upload","email"] = "upload"


@router.get('/pds/billing-board/{kind}/documents/{number}/upload-status')
def get_board_upload(kind: Literal["estimate","invoice"], number: str, request: Request):
    return billing_board.upload_status(request,kind,number)


@router.post('/pds/billing-board/{kind}/documents/{number}/upload-status')
def board_upload(kind: Literal["estimate","invoice"], number: str, payload: BoardUpload, request: Request):
    return billing_board.record_upload(request,kind,number,payload.version,payload.uploaded,payload.method)


@router.post('/pds/billing-board/{kind}/{job_id}/prepare')
def prepare_ticket(kind: Literal["estimate","invoice"],job_id: str, payload: BoardPrepare,request: Request,personal: bool=False):
    return billing_board.prepare(request,kind,job_id,payload.revision,payload.estimate_number,
                                 personal=personal,use_field_notes=payload.use_field_notes,
                                 use_quoted_work=payload.use_quoted_work)


@router.post('/pds/billing-board/{kind}/{job_id}/quick-edit')
def quick_editor(kind: Literal["estimate","invoice"],job_id: str,payload: BoardTicket,request: Request):
    return billing_board.quick_editor(request,kind,job_id,payload.revision)


@router.put('/pds/billing-board/{kind}/{job_id}/quick-edit')
def save_quick_editor(kind: Literal["estimate","invoice"],job_id: str,payload: QuickEdit,request: Request):
    return billing_board.save(request,kind,job_id,payload.revision,payload.editor,False,
                              quick_checks=payload.acknowledged)


@router.put('/pds/billing-board/{kind}/{job_id}')
def edit_ticket(kind: Literal["estimate","invoice"],job_id: str,payload: BoardEdit,request: Request,personal: bool=False):
    return billing_board.save(request,kind,job_id,payload.revision,payload.editor,payload.reviewed,personal=personal)


@router.post('/pds/billing-board/{kind}/{job_id}/confirm-paperwork')
def confirm_saved_paperwork(kind: Literal["estimate","invoice"],job_id: str,payload: BoardTicket,request: Request):
    return billing_board.confirm_paperwork(request,kind,job_id,payload.number,payload.revision)


@router.post('/pds/billing-board/{kind}/{job_id}/draft/{action}')
def change_board_draft(kind: Literal["estimate","invoice"],job_id: str,action: Literal["defer","resume","refresh","remove"],
                       payload: BoardTicket,request: Request):
    return billing_board.change_draft(request,kind,job_id,payload.revision,action)


@router.post('/pds/billing-board/{kind}/{job_id}/stage')
def stage_ticket(kind: Literal["estimate","invoice"],job_id: str,payload: BoardStage,request: Request):
    return billing_board.stage_delivery(request,kind,job_id,payload.number,payload.revision,verified_lines=payload.verified_lines)


@router.post('/pds/billing-board/{kind}/{job_id}/email-review')
def review_ticket_email(kind: Literal["estimate","invoice"],job_id: str,payload: BoardTicket,request: Request):
    return billing_board.email_review(request,kind,job_id,payload.number,payload.revision)


@router.post('/pds/billing-board/{kind}/{job_id}/send')
def confirm_ticket_email(kind: Literal["estimate","invoice"],job_id: str,payload: BoardConfirmation,request: Request):
    return billing_board.send(request,kind,job_id,payload.number,payload.proposal_id,payload.fingerprint)
