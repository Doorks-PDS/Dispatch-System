from typing import Literal
from xml.etree.ElementTree import ParseError

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from pydantic import BaseModel, Field, StrictBool
from starlette.concurrency import run_in_threadpool

from app.services import pds_qbwc as desktop
from app.services import pds_desktop_directory as directory
from app.services import pds_desktop_numbers as numbers
from app.services import pds_desktop_posting as posting
from app.services import pds_desktop_items as items
from app.services import pds_billing_import

router = APIRouter(prefix='/desktop')
PRIVATE = {'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'}


class Pairing(BaseModel):
    company_file: str = Field(min_length=1, max_length=512)


class CompanyFileChange(Pairing):
    previous_file: str = Field(min_length=1, max_length=512)


class Confirmation(BaseModel):
    confirm: bool


@router.post('/pair')
def pair(payload: Pairing, request: Request):
    return JSONResponse(desktop.pair(request, payload.company_file), headers=PRIVATE)


@router.post('/company-file')
def update_company_file(payload: CompanyFileChange, request: Request):
    result = desktop.update_company_file(request, payload.company_file, payload.previous_file)
    return JSONResponse(result, headers=PRIVATE)


@router.post('/reset-password')
def reset_password(payload: Confirmation, request: Request):
    if not payload.confirm:
        raise HTTPException(422, 'Confirm the connector password reset.')
    return JSONResponse(desktop.reset_password(request), headers=PRIVATE)


@router.post('/disconnect')
def disconnect(payload: Confirmation, request: Request):
    if not payload.confirm:
        raise HTTPException(422, 'Confirm disconnection first')
    return JSONResponse(desktop.disconnect(request), headers=PRIVATE)


@router.get('/company.qwc')
def profile(request: Request):
    return Response(desktop.profile(request), media_type='application/octet-stream',
                    headers={**PRIVATE, 'Content-Disposition': 'attachment; filename="Doorks-PDS.qwc"'})


# Web Connector probes the profile's AppURL before it starts a SOAP session.
@router.api_route('/service', methods=['GET', 'HEAD'], response_class=PlainTextResponse, include_in_schema=False)
@router.get('/help', response_class=PlainTextResponse)
def help_page():
    return 'Open Doorks > QuickBooks Hub > Setup to view the last company verification.'


@router.post('/service')
async def service(request: Request):
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > desktop.LIMIT:
            raise HTTPException(413, 'SOAP envelope too large')
        data.extend(chunk)
    try:
        xml = await run_in_threadpool(desktop.exchange, request, bytes(data))
    except (ParseError, ValueError):
        raise HTTPException(400, 'Invalid Web Connector request') from None
    return Response(xml, media_type='text/xml', headers=PRIVATE)

DirectoryKind = Literal['customers', 'suppliers', 'vendors']
DocumentKind = Literal['invoice', 'supplier_po']


class SelectedEntry(BaseModel):
    local: str = Field(min_length=1, max_length=160)
    run: str = Field(min_length=1, max_length=64)
    remote: str = Field(min_length=1, max_length=64)


class Link(SelectedEntry):
    shared_billing: StrictBool = False
    copy_billing: StrictBool = False
    previous: str = Field(max_length=64)
    name: str = Field(min_length=1, max_length=512)


class ContactFields(SelectedEntry):
    previous: dict[str, str]


@router.post('/directory/read')
def read_directory(payload: Confirmation, request: Request):
    if not payload.confirm:
        raise HTTPException(422, 'Confirm the directory refresh.')
    return JSONResponse(directory.queue(request), headers=PRIVATE)


@router.get('/directory/{kind}')
def search_directory(kind: DirectoryKind, request: Request, local: str = '', term: str = ''):
    if len(local) > 160 or len(term) > 200:
        raise HTTPException(422, 'Search is too long.')
    return JSONResponse(directory.browse(request, kind, local, term), headers=PRIVATE)


@router.post('/directory/{kind}/link')
def link_entry(kind: DirectoryKind, payload: Link, request: Request):
    result = directory.approve(request, kind, **payload.model_dump(exclude={"copy_billing"}))
    if kind == "customers" and payload.copy_billing:
        result["billing"] = pds_billing_import.fill_for_link(request, payload.local, payload.run, payload.remote)
    return JSONResponse(result, headers=PRIVATE)


@router.post('/directory/customers/unlink')
def unlink_billing_customer(payload: SelectedEntry, request: Request):
    return JSONResponse(directory.unlink_customer(request, **payload.model_dump()), headers=PRIVATE)


@router.post('/directory/{kind}/contacts')
def update_contacts(kind: DirectoryKind, payload: ContactFields, request: Request):
    return JSONResponse(directory.copy_fields(request, kind, **payload.model_dump()), headers=PRIVATE)


@router.post('/items/read')
def read_items(payload: Confirmation, request: Request):
    if not payload.confirm:
        raise HTTPException(422, 'Confirm the item list refresh.')
    return JSONResponse(items.queue(request), headers=PRIVATE)


@router.get('/items')
def search_items(request: Request, run: str, term: str = '', category: Literal['line', 'tax'] = 'line'):
    if len(run) != 32 or len(term) > 160:
        raise HTTPException(422, 'Invalid item search.')
    return JSONResponse(items.search(request, term, category, run), headers=PRIVATE)


class NumberCheck(BaseModel):
    reference: str = Field(default='', max_length=11)


class NumberSelection(BaseModel):
    check_id: str = Field(min_length=32, max_length=32)


@router.post('/numbers/{kind}/{number}/check')
def check_number(kind: DocumentKind, number: str, payload: NumberCheck, request: Request):
    return JSONResponse(numbers.enqueue(request, kind, number, payload.reference), headers=PRIVATE)


@router.post('/numbers/{kind}/{number}/confirm')
def confirm_number(kind: DocumentKind, number: str, payload: NumberSelection, request: Request):
    return JSONResponse(numbers.confirm(request, kind, number, payload.check_id), headers=PRIVATE)



class PostingRequest(BaseModel):
    use_saved_matches: bool = False
    save_returned_number: bool = False
    confirm: bool
    token: str = Field(min_length=64, max_length=64)
    items: list[str] = Field(min_length=1, max_length=152)
    item_ids: list[str] = Field(default_factory=list, max_length=152)
    item_run: str | None = Field(default=None, max_length=32)
    tax_item_id: str = Field(default='', max_length=64)
    terms: str = Field(default='', max_length=31)
    tax_item: str = Field(default='', max_length=31)
    taxable_code: str = Field(default='', max_length=3)
    exempt_code: str = Field(default='', max_length=3)


class PartMatches(BaseModel):
    confirm: StrictBool
    token: str = Field(min_length=64, max_length=64)
    item_run: str = Field(min_length=1, max_length=32)
    item_ids: list[str] = Field(min_length=1, max_length=152)


@router.post('/posting/{kind}/{number}/part-matches')
def remember_part_matches(kind: DocumentKind, number: str, payload: PartMatches, request: Request):
    return JSONResponse(posting.remember_parts(request, kind, number, payload), headers=PRIVATE)


@router.get('/posting/{kind}/{number}')
def review_posting(kind: DocumentKind, number: str, request: Request):
    return JSONResponse(posting.review(request,kind,number), headers=PRIVATE)


@router.post('/posting/{kind}/{number}')
def queue_posting(kind: DocumentKind, number: str, payload: PostingRequest, request: Request):
    return JSONResponse(posting.enqueue(request,kind,number,payload), headers=PRIVATE)


class RejectedXmlRetry(NumberSelection):
    post_id: str = Field(min_length=32, max_length=32)
    confirmed_parse_rejection: Literal[True]


@router.post('/posting/{kind}/{number}/retry')
def retry_posting(kind: DocumentKind, number: str, payload: RejectedXmlRetry, request: Request):
    return JSONResponse(posting.retry_rejected_xml(request, kind, number, payload), headers=PRIVATE)


@router.post('/posting/{kind}/{number}/cancel')
def cancel_posting(kind: DocumentKind, number: str, payload: NumberSelection, request: Request):
    return JSONResponse(posting.cancel(request,kind,number,payload.check_id), headers=PRIVATE)

from app.services import pds_desktop_masters as masters

MasterKind = Literal['customers','vendors','suppliers','parts']


class MasterRequest(BaseModel):
    kind: MasterKind
    revision: str = Field(pattern=r'^[a-f0-9]{64}$')
    local: str = Field(min_length=1,max_length=160)
    name: str = Field(min_length=1,max_length=160)
    income_account: str = Field(default='',max_length=159)
    expense_account: str = Field(default='',max_length=159)
    asset_account: str = Field(default='',max_length=159)
    inventory: StrictBool = False
    confirm: StrictBool


@router.get('/masters')
def masters_index(request: Request, kind: MasterKind='customers', term: str=''):
    return JSONResponse(masters.browse(request,kind,term[:160]), headers=PRIVATE)


class PartMatch(SelectedEntry):
    revision: str = Field(min_length=64, max_length=64)
    previous: str = Field(max_length=64)


@router.get('/parts/{local}/match')
def find_part_match(local: str, request: Request, term: str = ''):
    with directory.profile(request, require_catalog=False) as (_, record), directory.connection(request) as db:
        value = masters.source(request, 'parts', local)
        run = items.status(record).get('run')
        if not run:
            raise HTTPException(409, 'Read the Desktop item list first.')
        previous = directory.link_row(db, directory.company_scope(record), 'parts', local)
        result = dict(run=run, previous=previous, revision=masters.source_revision(value))
    result['items'] = items.search(request, term[:160], 'line', run)
    return JSONResponse(result, headers=PRIVATE)


@router.post('/parts/link')
def link_part(payload: PartMatch, request: Request):
    with directory.profile(request, require_catalog=False) as (_, record), directory.connection(request) as db:
        value = masters.source(request, 'parts', payload.local)
        if items.status(record).get('run') != payload.run or masters.source_revision(value) != payload.revision:
            raise HTTPException(409, 'The part or Desktop list changed. Review the match again.')
        row = db.execute("SELECT id,name FROM desktop_items WHERE run=? AND id=? AND category='line'",
                         (payload.run, payload.remote)).fetchone()
        if not row:
            raise HTTPException(409, 'Choose an active QuickBooks item.')
        saved = directory.save_link(request, db, record, 'parts', payload.local, row, payload.previous)
    return JSONResponse(saved, headers=PRIVATE)


@router.post('/masters')
def master_add(request: Request, payload: MasterRequest):
    if not payload.confirm:
        raise HTTPException(422, 'Review and approve the record first.')
    return JSONResponse(masters.enqueue(request, **payload.model_dump(exclude={'confirm'})), headers=PRIVATE)


class PortalInvoice(BaseModel):
    number: str = Field(min_length=1,max_length=48)
    pay_url: str = Field(default='',max_length=2048)
    confirm: StrictBool


@router.post('/portal-invoice')
def portal_payment(request: Request, payload: PortalInvoice):
    if not payload.confirm:
        raise HTTPException(422,'Confirm the customer, invoice and payment link first.')
    return JSONResponse(masters.setup_invoice(request,payload.number,payload.pay_url),headers=PRIVATE)

class MasterPolicy(BaseModel):
    kind: MasterKind
    enabled: StrictBool
    inventory: StrictBool=False
    income_account: str=Field(default='',max_length=159)
    expense_account: str=Field(default='',max_length=159)
    asset_account: str=Field(default='',max_length=159)
    previous: str=Field(default='',max_length=64)
    confirm: StrictBool


@router.post('/master-policy')
def automatic_master_setup(request: Request,payload: MasterPolicy):
    if not payload.confirm:
        raise HTTPException(422,'Confirm the future-record setup first.')
    return JSONResponse(masters.save_policy(request,**payload.model_dump(exclude={'confirm'})),headers=PRIVATE)

from app.services import pds_lead_customer as lead_customer


class LeadCustomer(BaseModel):
    revision: str=Field(pattern=r'^[a-f0-9]{64}$')
    customer_id: str=Field(default='',max_length=160)
    create: StrictBool
    account_name: str=Field(min_length=1,max_length=255)
    qb_name: str=Field(min_length=1,max_length=41)
    shared_billing: StrictBool = False
    desktop_id: str=Field(default='',max_length=64)
    directory_run: str=Field(default='',max_length=32)
    billing_email: str=Field(default='',max_length=254)
    billing_address: str=Field(default='',max_length=500)
    phone: str=Field(default='',max_length=40)
    confirm: StrictBool


@router.get('/lead-customer/{job_id}')
def lead_customer_preview(request: Request,job_id: str):
    return JSONResponse(lead_customer.view(request,job_id),headers=PRIVATE)


@router.get('/lead-customer/{job_id}/directory')
def ticket_customer_search(request: Request, job_id: str, term: str = ''):
    if len(term) > 200:
        raise HTTPException(422, 'Search is too long.')
    return JSONResponse(lead_customer.search_desktop(request, job_id, term), headers=PRIVATE)


@router.post('/lead-customer/{job_id}/directory/read')
def ticket_directory_read(request: Request, job_id: str, payload: Confirmation):
    if not payload.confirm:
        raise HTTPException(422, 'Confirm the directory refresh.')
    return JSONResponse(lead_customer.refresh_desktop(request, job_id), headers=PRIVATE)


@router.post('/lead-customer/{job_id}')
def lead_customer_setup(request: Request,job_id: str,payload: LeadCustomer):
    if not payload.confirm:
        raise HTTPException(422,'Review and confirm the billing customer first.')
    return JSONResponse(lead_customer.promote(request,job_id,payload),headers=PRIVATE)


class BillingPreview(BaseModel):
    source: Literal["desktop", "csv"] = "desktop"
    include_names: StrictBool = False
    csv_text: str = Field(default="", max_length=2_000_000)


class BillingApply(BillingPreview):
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    selected: list[str] = Field(min_length=1, max_length=10000)
    replace: list[str] = Field(default_factory=list, max_length=10000)


@router.post("/billing/preview")
def preview_billing(request: Request, payload: BillingPreview):
    return JSONResponse(pds_billing_import.batch(request, payload), headers=PRIVATE)


@router.post("/billing/apply")
def apply_billing(request: Request, payload: BillingApply):
    return JSONResponse(pds_billing_import.batch(request, payload, commit=True), headers=PRIVATE)
