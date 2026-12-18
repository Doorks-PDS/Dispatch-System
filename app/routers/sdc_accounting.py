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
from app.services import sdc_mail_intake as inbox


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
    with inbox.database(request) as db:
        inbox.sdc_paid_receipts.refresh_pending(request,db)
        row=inbox.ticket(db,ident)
    if row['kind']=='Inquiry' and row['fields'].get('purchase_link') and row['inbox_folder']!='Trash':
        from app.services import sdc_purchase_mail
        link=sdc_purchase_mail.current(request,row['fields'])
        if link==row['fields']['purchase_link']:
            row['purchase_order']=link
        else:
            row['fields']['auto_reason']='The matching purchase order has changed. Check the reference.'
    if row['kind']=='Expense receipt' and row['state']=='Review':
        entries=sdc_spending.overview(request,period='all')['items']
        row['expense_matches']=inbox.sdc_paid_receipts.matches(request,row['fields'],entries)
        if row['fields'].get('category') in ('','Other'):
            key=inbox.sdc_paid_receipts.merchant_key(row['fields'].get('vendor'))
            prior={e['category'] for e in entries if key and inbox.sdc_paid_receipts.merchant_key(e['vendor'])==key}
            if len(prior)==1 and 'Uncategorized' not in prior:
                row['fields']['category']=prior.pop()
    return row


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
