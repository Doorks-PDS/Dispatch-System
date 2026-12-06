from fastapi import APIRouter, HTTPException, Request
from typing import Any, Dict
from pydantic import BaseModel, Field, StrictBool

router = APIRouter()

class PricingUpdate(BaseModel):
    trip: float = 190
    fuel: float = 20
    labor: float = 190
    crew_labor: float = 250
    tax: float = 7.75
    default_terms: str = "Due on Receipt"
    billing_terms: list[str] = []
    tax_cities: list[Dict[str, Any]] = []

@router.get("/pricing")
def get_pricing(request: Request):
    if not getattr(request.state, "auth_user", None):
        request.app.state.require_key(None)
    return request.app.state.pricing_store.load()

@router.put("/pricing")
def update_pricing(data: PricingUpdate, request: Request):
    if not getattr(request.state, "auth_user", None):
        request.app.state.require_key(None)
    elif request.state.auth_role not in {"office", "office_admin"}:
        raise HTTPException(403, "Office access required to change company pricing.")
    request.app.state.pricing_store.save(data.dict())
    return {"ok": True}

class DocumentFlags(BaseModel):
    freight_standard: float = Field(default=35, gt=0, le=999999, allow_inf_nan=False)
    freight_oversize: float = Field(default=50, gt=0, le=999999, allow_inf_nan=False)
    freight: StrictBool
    estimate_threshold: float | None = Field(ge=0, le=999999999, allow_inf_nan=False)


@router.put("/pricing/document-flags")
def update_document_flags(data: DocumentFlags, request: Request):
    from app.routers.pds_scheduling import _dispatcher
    _dispatcher(request)
    request.app.state.pricing_store.save({"document_flags": data.model_dump(exclude_unset=True)})
    return data
