"""Read-only source-backed action center for the same Moses agent and office UI.

No new data store, no cross-workspace aggregation, and no execution endpoints.
"""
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
