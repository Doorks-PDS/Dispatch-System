"""Admin-only SDC Accounting Hub, spending and explicit reviewed expense entry."""
from fastapi import APIRouter, Request
from pydantic import BaseModel

from app.services import sdc_accounting_overview, sdc_spending

router = APIRouter(prefix='/sdc/accounting', tags=['sdc-accounting'])


class ExpensePayload(BaseModel):
    data: dict


@router.get('/overview')
def accounting_overview(request: Request, period: str = 'month', month: str = '', year: str = '',
                        from_date: str = '', to_date: str = ''):
    return sdc_accounting_overview.overview(request, period=period, month=month, year=year,
                                           from_date=from_date, to_date=to_date)


@router.get('/statements/{ident}/reconciliation')
def statement_reconciliation(ident: str, request: Request):
    from app.services.statement_review import sdc_report
    return sdc_report(request,ident)


@router.get('/spending')
def spending(request: Request, period: str = 'month', month: str = '', year: str = '',
             from_date: str = '', to_date: str = '', person: str = 'all', scope: str = 'all'):
    return sdc_spending.overview(request, period=period, month=month, year=year,
                                 from_date=from_date, to_date=to_date, person=person, scope=scope)


@router.post('/expenses')
def create_expense(request: Request, payload: ExpensePayload):
    return sdc_spending.save_expense(request, payload.data)


@router.patch('/expenses/{record_id}')
def update_expense(record_id: str, request: Request, payload: ExpensePayload):
    return sdc_spending.save_expense(request, payload.data, record_id)


from typing import Literal
from urllib.parse import quote
from fastapi import HTTPException, Response
from pydantic import Field
from app.services import sdc_mail_intake as inbox, atlas_forwarders


class MailReview(BaseModel):
    version: int = Field(ge=1)
    action: Literal['save','file','complete','link_existing']
    kind: Literal['Supplier bill','Expense receipt','Statement','Inquiry','Payment notice']
    vendor: str = Field('',max_length=300)
    date: str = Field('',max_length=20)
    due_date: str = Field('',max_length=20)
    amount: str = Field('',max_length=40)
    reference: str = Field('',max_length=200)
    category: str = Field('',max_length=200)
    po_number: str = Field('',max_length=200)
    notes: str = Field('',max_length=4000)
    payment_method: str = Field('',max_length=120)
    paid: bool = False
    existing_id: str = Field('',max_length=500)
    separate_expense: bool = False


@router.get('/inbox')
def mail_inbox(request: Request):
    return inbox.listing(request)


@router.get('/inbox/{ident}')
def mail_ticket(request: Request, ident: str):
    sdc_spending.guard(request)
    from app.services import sdc_purchase_mail, sdc_order_mail
    with inbox.database(request) as db:
        inbox.sdc_paid_receipts.refresh_pending(request,db)
        index=sdc_purchase_mail.refresh(request,db)
        row=inbox.ticket(db,ident)
        row.update(atlas_forwarders.option(request,db,ident))
        checks = {}
        suggestion = inbox.meta_ad_receipts.suggestions(db, ident, checks=checks,app=request.app).get(ident)
        if suggestion:
            row['kind'] = 'Expense receipt'
            row['fields'].update(suggestion)
        elif ident in checks:
            row['meta_check'] = checks[ident]
        elif row['state']=='Review' and row['fields'].get('meta_ad_receipt'):
            row['fields'].update(meta_missing=inbox.meta_ad_receipts.missing_fields(row['fields']),
                                 meta_review_ready=False)
    customer_order=sdc_order_mail.linked_order(request,row)
    if customer_order:
        row['customer_order']=customer_order
    if row['fields'].get('purchase_link') and row['inbox_folder']!='Trash':
        link=index.match(row['fields'])
        if link==row['fields']['purchase_link']:
            row['purchase_order']=link
            if row['fields'].get('purchase_notice') and row['state']=='Review':
                row['state']='Linked PO'
        else:
            row['fields']['auto_reason']='The linked PO changed. Check the order.'
    if row['kind']=='Expense receipt' and row['state']=='Review':
        entries=sdc_spending.overview(request,period='all')['items']
        row['expense_matches']=inbox.sdc_paid_receipts.matches(request,row['fields'],entries)
        if row['fields'].get('category') in ('','Other'):
            key=inbox.sdc_paid_receipts.merchant_key(row['fields'].get('vendor'))
            prior={e['category'] for e in entries if key and inbox.sdc_paid_receipts.merchant_key(e['vendor'])==key}
            if len(prior)==1 and 'Uncategorized' not in prior:
                row['fields']['category']=prior.pop()
    return row


class ForwarderDecision(BaseModel):
    sender: str = Field(min_length=3, max_length=320)
    version: int = Field(ge=1)


@router.post('/inbox/{ident}/trust-forwarder')
def trust_forwarder(request: Request, ident: str, payload: ForwarderDecision):
    atlas_forwarders.decide(request,ident,payload,True)
    return mail_ticket(request,ident)


@router.post('/inbox/{ident}/untrust-forwarder')
def untrust_forwarder(request: Request, ident: str, payload: ForwarderDecision):
    atlas_forwarders.decide(request,ident,payload,False)
    return mail_ticket(request,ident)


class PurchaseSelection(BaseModel):
    version: int = Field(ge=1)
    order_id: str = Field(min_length=1,max_length=200)
    stamp: str = Field(pattern=r"^[0-9a-f]{64}$")


@router.get('/inbox/{ident}/purchases')
def purchase_options(request: Request, ident: str, q: str=''):
    from app.services import sdc_purchase_mail
    sdc_spending.guard(request)
    with inbox.database(request) as db:
        row=inbox.ticket(db,ident)
    if row['inbox_folder']=='Trash' or row['kind']!='Inquiry' or not row['fields'].get('purchase_notice'):
        raise HTTPException(409,'Open the current PO notice.')
    return sdc_purchase_mail.candidates(request,row['fields'],q[:200])


@router.post('/inbox/{ident}/purchases')
def purchase_link(request: Request, ident: str, payload: PurchaseSelection):
    from app.services import sdc_purchase_mail
    from app.routers import workspaces
    sdc_spending.guard(request)
    with inbox.database(request) as db:
        db.execute('BEGIN IMMEDIATE')
        row=inbox.ticket(db,ident)
        with workspaces._lock:
            sdc_purchase_mail.choose(request,db,row,payload)
    return mail_ticket(request,ident)


class MailFolder(BaseModel):
    folder: Literal['Inbox','Reviewed','Trash']
    version: int = Field(ge=1)


@router.post('/inbox/{ident}/filing')
def file_ticket(request: Request, ident: str, payload: MailFolder):
    return inbox.file_ticket(request, ident, payload.folder, payload.version)


@router.get('/inbox/{ident}/reply-preview')
def mail_reply_preview(ident: str, request: Request, omit_tracking: bool = False):
    from app.services.sdc_inquiry_review import preview
    from app.services.office_email_writing import reply_copy
    ticket = mail_ticket(request,ident)
    facts = preview(request, ticket, omit_tracking)
    return {**facts, **reply_copy('sdc',ticket,facts['body'])}


@router.post('/inbox/{ident}')
def review_mail(request: Request, ident: str, payload: MailReview):
    return inbox.review(request,ident,payload)


@router.get('/inbox/{ident}/files/{index}')
def mail_original(request: Request, ident: str, index: int):
    sdc_spending.guard(request)
    with inbox.database(request) as db:
        row = db.execute('SELECT name,content FROM originals WHERE ticket=? AND idx=?',(ident,index)).fetchone()
    if not row:
        raise HTTPException(404,'Attachment unavailable')
    return Response(row['content'],media_type='application/octet-stream',headers={
        'Content-Disposition':"attachment; filename*=UTF-8''"+quote(row['name'],safe=''),
        'Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff'})


class AtlasReply(BaseModel):
    version: int = Field(ge=1)
    action: Literal['save','send']
    to: str = Field(min_length=3,max_length=254)
    subject: str = Field(min_length=1,max_length=350)
    body: str = Field(min_length=1,max_length=12000)


@router.post('/inbox/{ident}/reply')
def ticket_reply(request: Request, ident: str, payload: AtlasReply):
    from app.services import sdc_atlas_delivery
    return sdc_atlas_delivery.reply(request,ident,payload)



class FilingVersion(BaseModel):
    version: int


@router.post('/inbox/{ident}/retract')
def retract_filing(request: Request,ident: str,payload: FilingVersion):
    from app.services.mail_finance import retract
    sdc_spending.guard(request)
    return retract(request,'sdc',ident,payload.version,request.state.auth_user['id'])
