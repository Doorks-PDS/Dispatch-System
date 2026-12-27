from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Header, HTTPException, Request, Response
from pydantic import BaseModel, Field
from app.services.directory_history import visible_row
from app.services.pds_roles import can_view_prices

router = APIRouter(prefix="/crm", tags=["crm"])


def _store(request: Request):
    return request.app.state.crm_store


def _require(request: Request, x_api_key: Optional[str]):
    return request.app.state.require_key(x_api_key)


class CustomerCreate(BaseModel):
    company_name: str = ""
    address: str = ""
    city: str = ""
    state: str = ""
    zip_code: str = ""
    phone_number: str = ""
    cell_phone: str = ""
    email: str = ""
    invoice_email: str = ""
    invoice_cc: str = Field(default="", max_length=1023)
    billing_address: str = Field(default="", max_length=500)
    payment_terms: str = Field(default="", max_length=120)
    notes: str = ""


class ContactCreate(BaseModel):
    name: str = ""
    company_name: str = ""
    customer_id: str = ""
    phone_number: str = ""
    cell_phone: str = ""
    email: str = ""
    title: str = ""
    notes: str = ""


def _pds_intake(request, x_api_key):
    _require(request, x_api_key)
    from app.services.pds_roles import require_job_author
    if request.session.get("active_platform") != "pds":
        raise HTTPException(403, "Open the PDS workspace to save intake records.")
    require_job_author(getattr(request.state, "auth_role", None))
    return _store(request)


def _customer_input(request, payload, role=None, *, updating=False):
    values = payload.model_dump(exclude_unset=updating)
    if can_view_prices(request, role):
        return values
    # Empty fields in an old editor must not clear hidden billing details.
    for key in ("invoice_email", "invoice_cc", "billing_address", "payment_terms"):
        if key in values and (updating or values[key]):
            raise HTTPException(403, "Office access is required to change customer billing.")
        values.pop(key, None)
    return values


@router.post("/intake/customer")
def intake_customer(request: Request, payload: CustomerCreate, x_api_key: Optional[str] = Header(default=None)):
    store = _pds_intake(request, x_api_key)
    try:
        return {"item": visible_row(request, store.intake_customer(_customer_input(request, payload)))}
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/intake/contact")
def intake_contact(request: Request, payload: ContactCreate, x_api_key: Optional[str] = Header(default=None)):
    store = _pds_intake(request, x_api_key)
    if not payload.name.strip():
        raise HTTPException(422, "Enter a contact name.")
    try:
        customer = store.intake_customer({"company_name": payload.company_name}, payload.customer_id)
        contact = store.intake_contact(customer, payload.model_dump(), adding=True)
        return {"item": visible_row(request, contact), "customer": visible_row(request, customer)}
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/customers")
def list_customers(request: Request, x_api_key: Optional[str] = Header(default=None)):
    role = _require(request, x_api_key)
    return {"ok": True, "items": [visible_row(request, item, role) for item in _store(request).list_customers()]}


@router.post("/customers")
def create_customer(request: Request, payload: CustomerCreate, x_api_key: Optional[str] = Header(default=None)):
    role = _require(request, x_api_key)
    try:
        item = _store(request).create_customer(_customer_input(request, payload, role))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True, "item": visible_row(request, item, role)}


@router.put("/customers/{item_id}")
def update_customer(request: Request, item_id: str, payload: CustomerCreate, x_api_key: Optional[str] = Header(default=None)):
    role = _require(request, x_api_key)
    try:
        item = _store(request).update_customer(item_id, _customer_input(request, payload, role, updating=True))
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    return {"ok": True, "item": visible_row(request, item, role)}


@router.get("/contacts")
def list_contacts(
    request: Request,
    company_name: Optional[str] = None,
    customer_id: Optional[str] = None,
    x_api_key: Optional[str] = Header(default=None)
):
    role = _require(request, x_api_key)
    items = _store(request).list_contacts(company_name=company_name, customer_id=customer_id)
    return {"ok": True, "items": [visible_row(request, item, role) for item in items]}


@router.post("/contacts")
def create_contact(request: Request, payload: ContactCreate, x_api_key: Optional[str] = Header(default=None)):
    role = _require(request, x_api_key)
    try:
        item = _store(request).create_contact(payload.dict())
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True, "item": visible_row(request, item, role)}


@router.put("/contacts/{item_id}")
def update_contact(request: Request, item_id: str, payload: ContactCreate, x_api_key: Optional[str] = Header(default=None)):
    role = _require(request, x_api_key)
    try:
        item = _store(request).update_contact(item_id, payload.model_dump(exclude_unset=True))
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    return {"ok": True, "item": visible_row(request, item, role)}


@router.get("/customers/{customer_id}/locations")
def customer_locations(customer_id: str, request: Request, x_api_key: Optional[str] = Header(default=None)):
    role = _require(request, x_api_key)
    customers = _store(request).list_customers()
    customer = next((row for row in customers if row["id"] == customer_id), None)
    if customer is None:
        raise HTTPException(404, "Customer not found")
    company = customer["company_name"]
    rows = request.app.state.address_store.saved_for_customer(customer_id, company)
    if sum(row["company_name"].strip().casefold() == company.strip().casefold() for row in customers) != 1:
        rows = [row for row in rows if row.get("customer_id") == customer_id]
    return {"items": [visible_row(request, item, role) for item in rows]}


from app.services import customer_delivery


@router.get("/document-delivery")
def document_delivery(request: Request):
    return {"items":customer_delivery.rows(request)}


@router.patch("/document-delivery/{customer_id}")
def change_document_delivery(customer_id: str, change: customer_delivery.Change, request: Request, first_url: bool=False):
    return customer_delivery.update(request,customer_id,change,first_url)


@router.get("/history/{kind}/{identifier}")
def profile_history(kind: str, identifier: str, request: Request):
    from app.services.directory_history import history
    return history(request,kind,identifier)


@router.get("/ticket-profile/{job_id}")
def ticket_profile(job_id: str, request: Request, response: Response):
    from app.services.pds_ticket_directory import profile
    response.headers["Cache-Control"] = "private, no-store"
    return profile(request, job_id)
