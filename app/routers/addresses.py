from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Header, HTTPException, Query, Request
from pydantic import BaseModel, Field
from app.services.pds_roles import can_view_prices, scope_text
from app.services.directory_history import visible_row

router = APIRouter(prefix="/addresses", tags=["addresses"])


class AddressCreate(BaseModel):
    address: str
    customer: str = ""
    company_name: str = ""
    customer_id: str = ""
    label: str = ""
    notes: str = ""


def _require(request: Request, x_api_key: Optional[str]):
    return request.app.state.require_key(x_api_key)


def _store(request: Request):
    return request.app.state.address_store


@router.get("")
def list_addresses(
    request: Request,
    q: str = Query(default=""),
    limit: int = Query(default=1000, ge=1, le=5000),
    include_legacy: bool = Query(default=True),
    saved_only: bool = Query(default=False),
    x_api_key: Optional[str] = Header(default=None),
):
    role = _require(request, x_api_key)
    items = _store(request).list(q=q, limit=limit, include_legacy=include_legacy, saved_only=saved_only)
    return {"ok": True, "items": [visible_row(request, item, role) for item in items]}


@router.post("")
def create_address(request: Request, payload: AddressCreate, x_api_key: Optional[str] = Header(default=None)):
    role = _require(request, x_api_key)
    try:
        item = _store(request).create(payload.dict())
        return {"ok": True, "item": visible_row(request, item, role)}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.put("/{item_id}")
def update_address(request: Request, item_id: str, payload: AddressCreate, x_api_key: Optional[str] = Header(default=None)):
    role = _require(request, x_api_key)
    try:
        item = _store(request).update(item_id, payload.dict())
        return {"ok": True, "item": visible_row(request, item, role)}
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.delete("/{item_id}")
def delete_address(request: Request, item_id: str, x_api_key: Optional[str] = Header(default=None)):
    role = _require(request, x_api_key)
    if not can_view_prices(request, role):
        raise HTTPException(403, "Office access is required to delete a service address.")
    try:
        _store(request).delete(item_id)
        return {"ok": True}
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.get("/pds/suggestions")
def pds_suggestions(request: Request, customer: str = Query(default="", max_length=240),
                    street: str = Query(default="", max_length=128)):
    if not getattr(request.state, "auth_user", None) or request.session.get("active_platform") != "pds":
        raise HTTPException(403, "Sign in to PDS to search service addresses")
    if street:
        from app.services.socal_addresses import suggest
        return {"regional": suggest(street)}
    saved = _store(request).customer_sites(customer)
    if customer.strip():
        from app.services.address_store import _normalize_key
        company = _normalize_key(customer)
        jobs = request.app.state.calendar_store.list_jobs()
        saved.extend(job["address"].strip() for job in jobs
                     if _normalize_key(job.get("customer")) == company
                     and isinstance(job.get("address"),str) and job["address"].strip())
    if not can_view_prices(request):
        saved = [safe for address in saved if (safe := scope_text(address))]
    return {"saved": list(dict.fromkeys(saved))}


class ServiceTaxLookup(BaseModel):
    address: str = Field(min_length=1, max_length=400)
    customer_id: str = Field(default="", max_length=150)


@router.post("/pds/service-tax")
def pds_service_tax(payload: ServiceTaxLookup, request: Request):
    if (not getattr(request.state, "auth_user", None) or request.session.get("active_platform") != "pds"
            or not can_view_prices(request)):
        raise HTTPException(403, "PDS office access required for jobsite tax.")
    from app.services.pds_address_tax import editor_lookup
    return editor_lookup(request, payload.address, payload.customer_id.strip())
