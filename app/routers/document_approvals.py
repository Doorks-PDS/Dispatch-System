from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel, Field

router = APIRouter(prefix="/document-approvals", tags=["document-approvals"])


def _store(request: Request):
    return request.app.state.document_approvals_store


def _require(request: Request, x_api_key: Optional[str]) -> str:
    return str(request.app.state.require_key(x_api_key, request) or "")


def _can_write(role: str) -> bool:
    return str(role or "") in {"admin", "office_admin", "office", "lead"}


class ApprovalPayload(BaseModel):
    send_orders:dict[str,str]=Field(default_factory=dict,max_length=50)
    approved: bool = False
    approved_at: Optional[str] = ""
    estimate_number: Optional[str] = ""
    filename: Optional[str] = ""
    customer: Optional[str] = ""


@router.get("")
def get_document_approvals(request: Request, x_api_key: Optional[str] = Header(default=None)):
    _require(request, x_api_key)
    return {"ok": True, "approvals": _store(request).get_all()}


@router.put("/{key}")
def set_document_approval(key: str, request: Request, payload: ApprovalPayload, x_api_key: Optional[str] = Header(default=None)):
    role = _require(request, x_api_key)
    if not _can_write(role):
        raise HTTPException(status_code=403, detail="Only office/admin/lead users can update estimate approval status")
    try:
        selected={}
        if payload.send_orders:
            if not payload.approved:
                raise HTTPException(422,"Approve the estimate before sending a supplier order.")
            selected={o["record_id"]:o for o in _purchase_plan(request,key) if o["record_id"] in payload.send_orders}
            if payload.send_orders!={ident:o["fingerprint"] for ident,o in selected.items()}:
                raise HTTPException(409,"The supplier order changed. Review it before approval.")
        saved=_store(request).set_approval(key,payload.model_dump(exclude={"send_orders"}))
        result={"ok":True,"approval":saved}
        if selected:
            from app.services import pds_approval_orders
            messages=[]
            for order in selected.values():
                try:
                    delivery=pds_approval_orders.deliver(request,order)
                except HTTPException as exc:
                    delivery=str(exc.detail)
                messages.append(order["number"]+" · "+delivery)
            result["order_delivery"]=messages
        return result
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


def _purchase_plan(request,key):
    from app.services import pds_approval_orders
    if request.session.get("active_platform")!="pds" or getattr(request.state,"auth_role","") not in ("office","office_admin"):
        raise HTTPException(403,"PDS office access required.")
    docs=[d for d in request.app.state.documents_store.list_indexed_documents()
          if d.get("type")=="estimate" and d.get("platform","pds")=="pds" and key=="estimate:"+str(d.get("number"))]
    if len(docs)!=1 or not docs[0].get("job_id"):
        return []
    doc=docs[0]
    job=request.app.state.calendar_store.get_job(doc["job_id"])
    if not job or (job.get("platform") or "pds")!="pds" or str(job.get("customer","")).strip().casefold()!=str(doc.get("customer","")).strip().casefold():
        return []
    return pds_approval_orders.preview(request,doc["job_id"],doc["number"])


@router.get('/{key}/purchase-plan')
def purchase_plan(key:str,request:Request):
    return {"orders":_purchase_plan(request,key)}
