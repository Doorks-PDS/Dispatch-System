from typing import Literal
from xml.etree.ElementTree import ParseError

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from pydantic import BaseModel, Field, StrictBool
from starlette.concurrency import run_in_threadpool
from starlette.background import BackgroundTask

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
    # Let Desktop continue polling immediately. Retry only after a complete AP snapshot.
    task = None
    scope = getattr(request.state, 'completed_purchase_scope', None)
    if scope:
        from app.services.pds_shipment_inbox import retry_after_sync
        task = BackgroundTask(retry_after_sync, request, scope)
    return Response(xml, media_type='text/xml', headers=PRIVATE, background=task)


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


class InvoiceTermsChange(BaseModel):
    qb_number: str = Field(min_length=1, max_length=11)
    terms: str = Field(min_length=1, max_length=31)
    due_date: str = Field(min_length=10, max_length=10)
    confirm: StrictBool


@router.post('/invoice-terms/{number}/queue')
def queue_invoice_terms(number: str, payload: InvoiceTermsChange, request: Request):
    from app.services import pds_desktop_invoice_terms
    if not payload.confirm:
        raise HTTPException(409, "Confirm the saved invoice terms and due date.")
    result = pds_desktop_invoice_terms.queue(request, number, expected_terms=payload.terms,
                                              expected_due=payload.due_date, expected_qb_number=payload.qb_number)
    return JSONResponse(result, headers=PRIVATE)


@router.post('/invoice-terms/{number}/stop')
def stop_invoice_terms(number: str, payload: NumberSelection, request: Request):
    from app.services import pds_desktop_invoice_terms
    return JSONResponse(pds_desktop_invoice_terms.stop(request, number, payload.check_id), headers=PRIVATE)


@router.post('/numbers/{kind}/{number}/check')
def check_number(kind: DocumentKind, number: str, payload: NumberCheck, request: Request):
    return JSONResponse(numbers.enqueue(request, kind, number, payload.reference), headers=PRIVATE)


@router.post('/numbers/{kind}/{number}/confirm')
def confirm_number(kind: DocumentKind, number: str, payload: NumberSelection, request: Request):
    return JSONResponse(numbers.confirm(request, kind, number, payload.check_id), headers=PRIVATE)



class PostingRequest(BaseModel):
    master_requests: list[str] = Field(default_factory=list, max_length=152)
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


class QueueReady(BaseModel):
    company_scope: str = Field(pattern=r"^[a-f0-9]{64}$")
    fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")


class LineMatch(BaseModel):
    token: str = Field(min_length=64, max_length=64)
    item_run: str = Field(min_length=1, max_length=32)
    index: int = Field(ge=0, lt=152)
    item_id: str = Field(min_length=1, max_length=64)
    previous: str = Field(default='', max_length=64)


class CreateLineItem(BaseModel):
    include_receipt: StrictBool = False
    token: str = Field(min_length=64, max_length=64)
    item_run: str = Field(min_length=1, max_length=32)
    index: int = Field(ge=0, lt=152)
    item_type: Literal["part", "service", "quote"]
    name: str = Field(min_length=1, max_length=31)
    income_account: str = Field(min_length=1, max_length=159)
    expense_account: str = Field(default="", max_length=159)
    inventory: bool = False
    asset_account: str = Field(default="", max_length=159)
    confirm: Literal[True]


@router.post('/posting/{kind}/{number}/create-item')
def create_line_item(kind: DocumentKind, number: str, payload: CreateLineItem, request: Request):
    return JSONResponse(posting.create_line_item(request, kind, number, payload), headers=PRIVATE)


@router.post('/posting/{kind}/{number}/line-match')
def remember_line_match(kind: DocumentKind, number: str, payload: LineMatch, request: Request):
    return JSONResponse(posting.remember_line(request,kind,number,payload),headers=PRIVATE)


@router.post('/posting/{kind}/{number}/part-matches')
def remember_part_matches(kind: DocumentKind, number: str, payload: PartMatches, request: Request):
    return JSONResponse(posting.remember_parts(request, kind, number, payload), headers=PRIVATE)


@router.get('/posting/{kind}/{number}')
def review_posting(kind: DocumentKind, number: str, request: Request):
    return JSONResponse(posting.review(request,kind,number), headers=PRIVATE)


@router.post('/posting/{kind}/{number}')
def queue_posting(kind: DocumentKind, number: str, payload: PostingRequest, request: Request):
    return JSONResponse(posting.enqueue(request,kind,number,payload), headers=PRIVATE)


@router.post('/posting/{kind}/{number}/queue-ready')
def queue_ready(kind: DocumentKind, number: str, payload: QueueReady, request: Request):
    from app.services import pds_desktop_auto
    result = pds_desktop_auto.queue_ready(request, kind, number, payload.company_scope, payload.fingerprint)
    return JSONResponse(result, headers=PRIVATE)


@router.post('/posting/{kind}/{number}/stop-matching')
def stop_matching(kind: DocumentKind, number: str, payload: NumberSelection, request: Request):
    from app.services import pds_desktop_waiting
    return JSONResponse(pds_desktop_waiting.stop(request,kind,number,payload.check_id),headers=PRIVATE)


class OtherInvoiceReview(BaseModel):
    post_id: str = Field(min_length=32,max_length=32)
    txn: str = Field(default="",max_length=128)


@router.post('/posting/invoice/{number}/other-invoice')
def review_other_invoice(number: str, payload: OtherInvoiceReview, request: Request):
    return JSONResponse(posting.review_other_invoice(request,number,payload),headers=PRIVATE)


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
def masters_index(request: Request, kind: MasterKind='customers', term: str='', history_only: bool=False):
    return JSONResponse(masters.browse(request,kind,term[:160],history_only=history_only), headers=PRIVATE)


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


class TrackerSetting(BaseModel):
    company_scope: str = Field(min_length=64,max_length=64)
    feature: Literal['reminders','receiving','invoice']
    enabled: StrictBool
    number: str = Field(default='',max_length=40)


@router.get('/receivables-tax')
def receivables_tax(request: Request):
    from app.routers.accounting import require_office
    from app.services import pds_billed_tax
    from app.services.pds_quickbooks_bridge import accounting_invoice_register

    require_office(request)
    register = accounting_invoice_register(request)
    return JSONResponse({"invoices": register, "billed_tax": pds_billed_tax.rows(request, register)}, headers=PRIVATE)


@router.get('/estimates')
def estimate_headers(request: Request):
    from app.services import pds_desktop_references as refs, pds_native_estimates as estimates
    from app.routers.accounting import require_office
    require_office(request, pin=False)
    return JSONResponse({"items":estimates.snapshot(request,refs.profile(request))},headers=PRIVATE)


@router.get('/tracker')
def tracker(request: Request):
    from app.services import pds_desktop_references as references, pds_invoice_tracker as invoices
    from app.services import pds_quickbooks_bridge as qb
    qb._admin(request)
    record=references.profile(request)
    result=invoices.status(request,record)
    result["desktop_invoices"]=invoices.imported_rows(request,record)
    if result["desktop_invoices"] or result["invoices"]:
        result["billing_customers"]=[{"id":c["id"],"name":c.get("company_name") or c["id"],"address":c.get("address") or ""} for c in request.app.state.crm_store.list_customers()]
    scope=directory.company_scope(record) if record else ''
    from app.routers.pds_purchase_orders import list_receiving
    from app.services import pds_quickbooks_numbering as numbering
    rows=[]
    if record:
        refs=numbering._references(request)
        synced={r['number']:r for r in record.get('po_receipt_tracking',{}).values() if r.get('scope')==scope and r.get('eligible')}
        receipts=list_receiving('pds',request)
        by_id={}
        for event in receipts['events']:
            by_id.setdefault(event['po_id'],[]).append({k:event.get(k) for k in ('reference','quantity','created_at')})
        for po in receipts['orders']:
            number=po['po_number']
            ref=refs.get('supplier_po:'+str(number),{})
            if ref.get('quickbooks_company_id')!=scope or not ref.get('quickbooks_number'):
                continue
            remote=synced.get(number,{})
            local=po['status'].replace('_',' ').replace('-',' ')
            eligible=local in ('ordered','shipped','en route','delivered','received')
            complete=po['receiving_status']=='Received' or local=='received' or remote.get('status') in ('Received','Item receipt created')
            rows.append(dict(po,number=number,reference=ref['quickbooks_number'],local=local,
                             status=remote.get('status','Awaiting sync'),closed=complete or not eligible,
                             checked=remote.get('checked',''),history=by_id.get(po['po_id'],[])))
    result.update(company_scope=scope,receiving=bool(scope and record.get('receipt_post_scope')==scope),orders=rows)
    return JSONResponse(result,headers=PRIVATE)


@router.post('/tracker/{number}/reminder-draft')
def reminder_draft(number: str, request: Request):
    from uuid import uuid4
    from app.services import pds_business_mail as mail, pds_desktop_numbers as numbers
    from app.services import pds_invoice_tracker as invoices, pds_desktop_references as references
    from app.services import pds_quickbooks_bridge as qb

    qb._admin(request, mutation=True)
    if number.startswith('QB-'):
        record = references.profile(request)
        row = invoices.imported_invoice(request, number, record)
        invoices.check_manual_reminder(row)
        subject, body = invoices.reminder_copy(row)
        draft = mail.Draft(to='; '.join(row['to']), cc='; '.join(row['cc']), subject=subject, body=body)
        return {'id':mail.save(request, uuid4().hex, draft, reminder={
            'number':number, 'scope':directory.company_scope(record), 'reference':row['qb_number'],
            'snapshot':invoices.reminder_snapshot(row)})['id']}
    if not qb.INVOICE_RE.fullmatch(number):
        raise HTTPException(404, 'Invoice unavailable.')
    record = references.profile(request)
    rows = invoices.status(request, record)['invoices']
    row = next((item for item in rows if item['number'] == number), None)
    if not row:
        raise HTTPException(409, 'Refresh Accounts Receivable before creating a reminder.')
    invoices.check_manual_reminder(row)
    filename = number + '.pdf'
    path, reference = numbers.invoice_attachment(request, filename)
    if reference != row['qb_number'] or not path.is_file():
        raise HTTPException(409, 'Review the linked invoice PDF.')
    if path.stat().st_size > mail.INVOICE_LIMIT:
        raise HTTPException(413, 'The verified invoice exceeds the 10 MB document limit.')
    ident = uuid4().hex
    file = mail.files.save(request, ident, filename, path.read_bytes())
    subject, body = invoices.reminder_copy(row)
    draft = mail.Draft(to='; '.join(row['to']), cc='; '.join(row['cc']),
                       subject=subject, body=body, attachment_ids=[file['id']])
    return {'id': mail.save(request, ident, draft, reminder={
        'number': number, 'reference': reference, 'scope': directory.company_scope(record),
        'invoice_file': file['id'], 'snapshot': invoices.reminder_snapshot(row)
    })['id']}


@router.post('/tracker')
def configure_tracker(payload: TrackerSetting,request: Request):
    from app.services import pds_invoice_tracker as invoices
    from app.services import pds_quickbooks_bridge as qb
    with directory.profile(request,require_catalog=False) as (path,record):
        if directory.company_scope(record)!=payload.company_scope:
            raise HTTPException(409,'The connected company changed. Refresh the tracker.')
        if payload.feature=='receiving':
            record['receipt_post_scope']=payload.company_scope if payload.enabled else ''
            desktop._store(path,record)
        else:
            if payload.feature=='invoice' and not qb.INVOICE_RE.fullmatch(payload.number):
                raise HTTPException(422,'Select a saved invoice.')
            if payload.feature=='invoice':
                invoices.pause_invoice(request,payload.number,not payload.enabled)
            else:
                invoices.configure(request,record,payload.enabled)
    return {'saved':True}

class CustomerReminderChoice(BaseModel):
    enabled: StrictBool


@router.get('/reminder-customers/{customer_id}')
def customer_reminders(request: Request,customer_id: str):
    from app.services import pds_invoice_tracker as invoices,pds_quickbooks_bridge as qb
    qb._admin(request)
    return JSONResponse({'enabled':invoices.customer_policy(request,customer_id)},headers=PRIVATE)


@router.put('/reminder-customers/{customer_id}')
def update_customer_reminders(request: Request,customer_id: str,payload: CustomerReminderChoice):
    from app.services import pds_invoice_tracker as invoices,pds_quickbooks_bridge as qb
    qb._admin(request,mutation=True)
    return {'enabled':invoices.customer_policy(request,customer_id,payload.enabled)}


@router.get('/reminder-invoices/{number}')
def invoice_reminder_controls(request: Request,number: str):
    from app.services import pds_invoice_tracker as invoices,pds_quickbooks_bridge as qb,pds_desktop_references as references
    qb._admin(request)
    if not qb.INVOICE_RE.fullmatch(number):
        raise HTTPException(404,'Invoice unavailable.')
    doc=request.app.state.documents_store.get_document(number+'.pdf') or {}
    if doc.get('type')!='invoice':
        raise HTTPException(404,'Invoice unavailable.')
    record=references.profile(request)
    scope=directory.company_scope(record) if record else ''
    data=qb._load(invoices.ledger(request))['items']
    customer_id=doc.get('customer_id') or ''
    return JSONResponse(dict(customer_id=customer_id,customer=doc.get('customer',''),company_scope=scope,
                        customer_enabled=data.get('customer_opt_ins',{}).get(customer_id) is True,
                        paused=number in data.get('paused_invoices',[]) or number in data.get(scope,{}).get('paused',[]),number=number),headers=PRIVATE)

@router.put('/reminder-invoices/{number}')
def pause_invoice_reminders(request: Request,number: str,payload: CustomerReminderChoice):
    from app.services import pds_invoice_tracker as invoices,pds_quickbooks_bridge as qb
    qb._admin(request,mutation=True)
    if number.startswith('QB-'):
        invoices.imported_invoice(request,number)
    elif not qb.INVOICE_RE.fullmatch(number) or not request.app.state.documents_store.get_document(number+'.pdf'):
        raise HTTPException(404,'Invoice unavailable.')
    invoices.pause_invoice(request,number,not payload.enabled)
    return {'paused':not payload.enabled}

class TrackerBillingCustomer(BaseModel):
    customer_id: str = Field(min_length=1,max_length=200)


@router.put('/tracker/{number}/billing-customer')
def tracker_billing_customer(number: str,payload: TrackerBillingCustomer,request: Request):
    from app.services import pds_invoice_tracker as invoices, pds_quickbooks_bridge as qb, pds_desktop_references
    qb._admin(request,mutation=True)
    record=pds_desktop_references.profile(request)
    if not record:
        raise HTTPException(409,'Connect the QuickBooks company first.')
    if number.startswith('QB-'):
        invoices.imported_invoice(request,number,record)
    elif not qb.INVOICE_RE.fullmatch(number) or not any(
        row['number']==number for row in invoices.status(request,record)['invoices']
    ):
        raise HTTPException(404,'Select a current receivables ticket.')
    directory.source_row(request,'customers',payload.customer_id)
    path=invoices.ledger(request)
    with qb._lock(path):
        data=qb._load(path)
        config=data['items'].setdefault(directory.company_scope(record),{})
        config.setdefault('invoice_customers',{})[number]=payload.customer_id
        qb._save(path,data)
    return {'customer_id':payload.customer_id}


class OfficePaymentMark(BaseModel):
    paid: StrictBool


@router.put('/tracker/office-payment/{number}')
def office_payment(request: Request,number: str,payload: OfficePaymentMark):
    from app.services import pds_invoice_tracker as invoices,pds_quickbooks_bridge as qb
    qb._admin(request,mutation=True)
    invoices.mark_paid(request,number,payload.paid)
    return {'paid':payload.paid}


class ReviewedHandoff(BaseModel):
    previous: str = Field(pattern=r'^[a-f0-9]{64}$')
    version: str = Field(pattern=r'^[a-f0-9]{64}$')
    confirm: StrictBool


@router.post('/handoffs/{kind}/{number}/review')
def review_changed_handoff(kind: Literal['invoice','supplier_po'], number: str, payload: ReviewedHandoff, request: Request):
    from app.services import pds_quickbooks_bridge as qb
    from app.services import pds_quickbooks_purchase_orders as po
    from app.services import pds_quickbooks_numbering as numbering

    if not payload.confirm:
        raise HTTPException(422, 'Confirm the reviewed document first.')
    invoice = kind == 'invoice'
    if not (qb.INVOICE_RE if invoice else po.PO_RE).fullmatch(number):
        raise HTTPException(422, 'Select a saved document.')
    key = kind + ':' + number
    ledger_path = qb._ledger_path(request) if invoice else po._path(request)
    with directory.profile(request, require_catalog=False) as (_, record), qb._lock(ledger_path):
        post = qb._load(posting.journal(request))['items'].get(key)
        preflight_only = post and post.get('state') in ('blocked','cancelled') and not post.get('submitted_at')
        if (key in numbering._references(request) or (post and not preflight_only)
                or record.get('number_checks', {}).get(key, {}).get('state') in ('queued','matched','confirmed')):
            raise HTTPException(409, 'This document has a Desktop posting or number check. Review that transaction in QuickBooks before changing its handoff.')
        ledger = qb._load(ledger_path)
        previous = ledger['items'].get(number) or {}
        row = (qb if invoice else po)._rows(request, handoffs=ledger['items']).get(number)
        if not row or previous.get('fingerprint') != payload.previous:
            raise HTTPException(409, 'The handoff changed. Refresh this ticket.')
        manual = not row['ready'] and row.get('can_prepare_without_email')
        version = row['document_version'] if invoice and manual else row['fingerprint']
        if version != payload.version or version == payload.previous:
            raise HTTPException(409, 'Refresh and review the latest document.')
        if not (row['ready'] or manual):
            raise HTTPException(409, ' · '.join(row['needs_review']))
        entry = qb.prepared_entry(request, version) if invoice else po.prepared_entry(request,row)
        if manual:
            entry['basis'] = 'office_review_without_email' if invoice else 'office_confirmed_order'
        entry['previous_reviews'] = [*previous.get('previous_reviews', []),
                                     {k:v for k,v in previous.items() if k != 'previous_reviews'}]
        ledger['items'][number] = entry
        qb._save(ledger_path,ledger)
    return {'state':'prepared_for_review'}


class InvoiceCorrection(BaseModel):
    action: Literal['check', 'confirm', 'remove']
    version: str = Field(min_length=64, max_length=64)
    reference: str = Field(default='', max_length=11)
    confirm: StrictBool


@router.get('/invoices/{number}/recovery')
def review_invoice_link(request: Request, number: str):
    from app.services.pds_invoice_recovery import reconcile
    return JSONResponse(reconcile(request, number), headers=PRIVATE)


@router.post('/invoices/{number}/recovery')
def correct_invoice_link(request: Request, number: str, payload: InvoiceCorrection):
    from app.services.pds_invoice_recovery import reconcile
    return JSONResponse(reconcile(request, number, payload), headers=PRIVATE)
