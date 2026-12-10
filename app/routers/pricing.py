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
    return {k:v for k,v in request.app.state.pricing_store.load().items() if k != "reviewed_jobsite_cities"}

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
