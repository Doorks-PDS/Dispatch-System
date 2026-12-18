from fastapi import APIRouter, HTTPException, Request
from typing import Any, Dict
from app.services import pds_document_terms
from pydantic import BaseModel, Field, StrictBool

router = APIRouter()

class PricingUpdate(BaseModel):
    revision:int|None=Field(default=None,ge=0)
    trip: float = Field(default=190,ge=0,allow_inf_nan=False)
    fuel: float = Field(default=20,ge=0,allow_inf_nan=False)
    labor: float = Field(default=190,ge=0,allow_inf_nan=False)
    crew_labor: float = Field(default=250,ge=0,allow_inf_nan=False)
    tax: float = Field(default=7.75,ge=0,le=100,allow_inf_nan=False)
    default_terms: str = pds_document_terms.DEFAULT
    billing_terms: list[str] = []
    tax_cities: list[Dict[str, Any]] = []

@router.get("/pricing")
def get_pricing(request: Request):
    from app.services.pds_roles import can_view_prices
    role = None if getattr(request.state, "auth_user", None) else request.app.state.require_key(None)
    if not can_view_prices(request, role):
        return {}
    store=request.app.state.pricing_store
    from app.services.file_transaction import file_transaction
    with file_transaction(store.path):
        result={k:v for k,v in store.load().items() if k != "reviewed_jobsite_cities"}
        if getattr(request.state,"auth_role","")=="office_admin":
            result["settings_revision"]=store.versions()[-1]["revision"]
    return result

@router.put("/pricing")
def update_pricing(data: PricingUpdate, request: Request):
    from app.routers.pds_scheduling import _admin
    _admin(request)
    user=request.state.auth_user
    settings=data.model_dump(exclude={"revision"})
    if "default_terms" not in data.model_fields_set:
        settings.pop("default_terms")
    version=request.app.state.pricing_store.save(settings,actor=user.get("name") or user["id"],expected=data.revision)
    return {"ok":True,"revision":version}

class DocumentFlags(BaseModel):
    revision:int|None=Field(default=None,ge=0)
    freight_standard: float = Field(default=35, gt=0, le=999999, allow_inf_nan=False)
    freight_oversize: float = Field(default=50, gt=0, le=999999, allow_inf_nan=False)
    freight: StrictBool
    estimate_threshold: float | None = Field(ge=0, le=999999999, allow_inf_nan=False)


@router.put("/pricing/document-flags")
def update_document_flags(data: DocumentFlags, request: Request):
    from app.routers.pds_scheduling import _admin
    _admin(request)
    user=request.state.auth_user
    revision=request.app.state.pricing_store.save({"document_flags":data.model_dump(exclude_unset=True,exclude={"revision"})},actor=user.get("name") or user["id"],expected=data.revision)
    return {**data.model_dump(),"revision":revision}

class JobsiteTaxReview(BaseModel):
    record: str = Field(pattern=r"^[a-f0-9]{64}$")
    city: str = Field(min_length=1, max_length=80)
    rate: float | None = Field(default=None, ge=0, le=15, allow_inf_nan=False)


@router.post("/pricing/jobsite-tax-review")
def resolve_jobsite_tax(data: JobsiteTaxReview, request: Request):
    from app.services.file_transaction import file_transaction
    from app.services.pds_tax_cities import CITY, REVIEW
    from app.services.pds_tax_report import report
    city = " ".join(data.city.split())
    if not CITY.fullmatch(city) or city.casefold() in {REVIEW.casefold(), "no sales tax", "unallocated payments"}:
        raise HTTPException(422, "Enter the physical service city.")
    store = request.app.state.pricing_store
    with file_transaction(store.path):
        state = store.load()
        # Re-check the same report permissions and the source identity before saving.
        rows = report(request, period="all")["rows"]
        assigned = dict(state.get("reviewed_jobsite_cities", {}))
        if assigned.get(data.record, "").casefold() == city.casefold():
            return {"ok": True, "city": assigned[data.record]}
        if not any(row.get("city_review_id") == data.record for row in rows):
            raise HTTPException(409, "This record has changed. Refresh the sales tax report.")
        cities = list(state["tax_cities"])
        existing = next((c for c in cities if c["city"].casefold() == city.casefold()), None)
        if existing:
            city = existing["city"]
            if data.rate is not None and float(existing["rate"]) != data.rate:
                raise HTTPException(409, "The registered rate differs. Review it in Business Settings.")
        elif data.rate is None:
            raise HTTPException(422, "Enter the verified rate to add this city.")
        else:
            cities.append({"city": city, "rate": data.rate})
        assigned[data.record] = city
        store.save({"tax_cities": cities, "reviewed_jobsite_cities": assigned})
    return {"ok": True, "city": city}

from app.routers.pds_scheduling import Revert


@router.get("/pricing/settings/history")
def pricing_history(request:Request):
    from app.routers.pds_scheduling import _admin
    _admin(request)
    return {"items":[{k:v for k,v in r.items() if k!="values"} for r in reversed(request.app.state.pricing_store.versions())]}


@router.get("/pricing/settings/history/{number}")
def past_pricing(request:Request,number:int):
    from app.routers.pds_scheduling import _admin
    _admin(request)
    row=next((r for r in request.app.state.pricing_store.versions() if r["revision"]==number),None)
    if not row:raise HTTPException(404,"Pricing version unavailable.")
    return {"data":row["values"]}


@router.post("/pricing/settings/revert")
def restore_pricing(request:Request,payload:Revert):
    from app.routers.pds_scheduling import _admin
    _admin(request)
    user=request.state.auth_user
    version=request.app.state.pricing_store.save({},expected=payload.revision,restore=payload.restore,actor=user.get("name") or user["id"])
    return {"revision":version}
