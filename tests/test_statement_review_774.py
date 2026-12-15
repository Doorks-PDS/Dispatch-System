import asyncio
import json
from io import BytesIO

import pytest
from fastapi import HTTPException, UploadFile

from app.routers import document_vault as vault, pds_moses_center as center, sdc_accounting as routes
from app.services import statement_review as review, sdc_spending
from test_pds_conversation_615 import ctx
from test_sdc_atlas_inbox_772 import make, req

CSV = b'Date,Merchant,Debit,Credit,Card,PO\n12/01/26,Orbit Hosting,50.69,,3456,\n12/03/26,Wood Supply,75,,,PO-42\n12/08/26,Merchant refund,,8.00,,\n'
PAID = 'Merchant: Orbit Hosting\nTransaction date: 2026-12-01\nYour receipt # R-29\nTotal paid: $50.69\nVisa ending 3456'


def upload(req,kind,file_name,content,fields=None,vendor='',date=''):
    return asyncio.run(vault.create('sdc',req,kind,vendor,'',date,'','','',json.dumps(fields or {}),
        'accounting',UploadFile(BytesIO(content),filename=file_name),''))['item']


@pytest.mark.parametrize('before',[True, False])
def test_matching_atlas_evidence_in_both_orders_without_posting(req,before):
    def mail():
        return make(req,PAID,'Receipt from Orbit Hosting')
    ticket=mail() if before else None
    doc=upload(req,'statement','card.csv',CSV)
    def report():
        return routes.statement_reconciliation(doc['id'],req)['items']
    if not before:
        assert report()[0]['status']=='Missing receipt'
        ticket=mail()
    rows=report()
    assert [r['status'] for r in rows]==['Receipt matched','PO reference · review purchasing record','Credit or deposit']
    assert rows[0]['source']['id']==ticket
    assert not sdc_spending.overview(req,period='all')['items']
    assert upload(req,'statement','copy.csv',CSV)['id']==doc['id']
    assert len(vault.listing('sdc',req,'statement','accounting')['items'])==1
    req.session['active_platform']='pds'
    with pytest.raises(HTTPException) as error:
        report()
    assert error.value.status_code==403


def test_competing_receipts_and_overlapping_statements(req):
    fields={'amount':'50.69','currency':'USD','card_last4':'3456'}
    upload(req,'receipt','one.txt',b'receipt 1',fields,'Orbit Hosting','2026-12-01')
    first=upload(req,'statement','one.csv',CSV)
    second=upload(req,'statement','overlap.csv',CSV.splitlines(keepends=True)[0]+CSV.splitlines(keepends=True)[1])
    assert all(routes.statement_reconciliation(x['id'],req)['items'][0]['status']=='Possible receipts · review' for x in [first,second])
    upload(req,'receipt','two.txt',b'receipt 2',fields,'Orbit Hosting','2026-12-01')
    assert routes.statement_reconciliation(first['id'],req)['items'][0]['source'] is None


@pytest.mark.parametrize('changes,expected',[
    ({'vendor':'SQ *Store Inc'},True),({'date':'2026-12-05'},True),({'date':'2026-12-08'},False),
    ({'vendor':'Storehouse'},False),({'amount':'55.01'},False),({'card_last4':'0199'},False),
    ({'receipt_number':'B'},False),({'date':''},False),({'amount':'NaN'},False)])
def test_descriptor_matches_and_conflicts(changes,expected):
    charge=dict(date='2026-12-01',vendor='Store',amount='55.00',card_last4='1234',receipt_number='A')
    assert review.compatible(charge,{**charge,**changes}) is expected


@pytest.mark.parametrize('trx_type,amount,expected',[
    ('Sale','-20','20.00'),('Refund','20','-20.00'),('Debit','-15','15.00'),
    ('Payment','15','-15.00'),('Deposit','40','-40.00')])
def test_amount_direction_from_typed_exports(trx_type,amount,expected):
    line,=review.csv_rows('Date,Description,Type,Amount\n12/11/26,Test,'+trx_type+','+amount)
    assert line['amount']==expected and not line['direction_unknown']
    if trx_type=='Payment':
        assert review.excluded(line)=='Payment or transfer'


def test_amount_direction_requires_source_or_user_choice(req):
    data=b'Date,Description,Amount\n12/01/26,Store,-50.00\n'
    doc=upload(req,'statement','bank.csv',data)
    assert routes.statement_reconciliation(doc['id'],req)['items'][0]['status']=='Review debit or credit'
    confirmed=upload(req,'statement','bank.csv',data,{'sign_convention':'negative_purchases'})
    assert confirmed['id']==doc['id'] and confirmed['extracted']['transactions'][0]['amount']=='50.00'
    assert len(vault.listing('sdc',req,'statement','accounting')['items'])==1


@pytest.mark.parametrize('sender,expected',[
    ('Cards <notice@welcome.americanexpress.com>',True),('billing@americanexpress.com.example.test',False),
    ('Chase <notify@chase.com>',True),('fakechase.com <billing@fakechase.com>',False)])
def test_financial_statement_provider(req,sender,expected):
    subject='Your monthly statement is ready'
    message=center.Input(sender='office@example.test',subject='Fw: '+subject,
                         body='From: '+sender+'\nSubject: '+subject+'\n\nSign in to view your statement.')
    fields=center.classify(message,'')
    assert (fields['kind']=='Financial statement') is expected
    if expected:assert center.destination(fields['kind'])=='Accounting'
    assert bool(review.portal(sender,subject,''))==expected


def test_unreadable_upload_has_no_invented_transactions(req):
    doc=upload(req,'statement','notice.txt',b'Your statement is ready. Closing balance $105.31')
    assert routes.statement_reconciliation(doc['id'],req)=={'items':[],'counts':{}}


def test_verified_receipt_with_pdf_font_separator_archives_only_one_invoice(req,monkeypatch):
    from app.services import sdc_mail_intake as inbox, sdc_paid_receipts
    import sqlite3
    fields=json.dumps(dict(vendor='Example',amount='45.00',reference='1234-5678',date='2026-12-01'))
    with inbox.database(req) as db:
        for ident,state,kind,name in [('one','Linked expense','Expense receipt','Receipt-1234-5678.pdf'),
                                     ('one:1','Review','Supplier bill','Invoice-ABC9-0001.pdf')]:
            db.execute("""INSERT INTO tickets (id,source,subject,sender,body,fields,state,kind,warnings,original_sender)
                VALUES (?,?,?,?,?,?,?,?,?,?)""",(ident,ident,'Receipt · '+name,'Example','Paid',fields,state,kind,'[]','Example'))
            db.execute('INSERT INTO originals VALUES (?,?,?,?)',(ident,0,name,sqlite3.Binary(b'fixture')))
        monkeypatch.setattr(center,'read_attachment',lambda *args:('Invoice number ABC9\x000001\nAmount paid $45.00',''))
        sdc_paid_receipts.reconcile_companion_files(req,db)
        sdc_paid_receipts.reconcile_companion_files(req,db)
        assert inbox.ticket(db,'one:1')['state']=='Supporting copy'
        assert len(inbox.ticket(db,'one')['attachments'])==2


def test_statement_chat_and_duplicate_claims_are_read_only(req):
    from app.services import sdc_mail_intake as inbox
    from types import SimpleNamespace
    assert inbox.chat(req,SimpleNamespace(message='Which receipts are missing?'))['navigation'][0]['target']=='sdc_statement_upload'
    doc=upload(req,'statement','month.csv',CSV)
    answer=inbox.chat(req,SimpleNamespace(message='Check my latest card statement'))
    assert answer['navigation'][0]['statement_id']==doc['id'] and '1 missing receipt' in answer['answer']
    assert not sdc_spending.overview(req,period='all')['items']


def test_pds_pending_receipt_requires_center_access_and_unique_charge(req):
    from app.services import pds_center_access
    req.session['active_platform']='pds'
    tx={'vendor':'Orbit Hosting','date':'2026-12-01','amount':'50.69'}
    cell=dict(id='mail',state='Review',kind='Expense receipt',expense_review={**tx,'payment_evidence':'Payment shown'})
    with center.database(req) as db:
        db.execute('INSERT INTO cases VALUES (?,?,?)',('mail','fixture',json.dumps(cell)))
    statements=[dict(id='st',transactions=[tx])]
    assert review.pending_pds_receipts(req,statements)==[dict(statement_id='st',index=0,case_id='mail')]
    assert review.pending_pds_receipts(req,[*statements,dict(id='second',transactions=[tx])])==[]
    assert review.pending_pds_receipts(req,[dict(id='st',transactions=[{**tx,'po_number':'PO-123'}])])==[]
    del req.session[pds_center_access.SESSION_KEY]
    assert review.pending_pds_receipts(req,statements)==[dict(statement_id='st',index=0,case_id='mail')]
    req.state.auth_role='office'
    assert review.pending_pds_receipts(req,statements)==[]


def test_printed_checking_statement_crosses_year_and_keeps_deposits_separate():
    rows=review.printed_rows("""Business Checking
Statement period: 12/20/26 - 01/20/27
Deposits and credits
12/31  Deposit from customer  210.00
Withdrawals and debits
01/02  01/03  Shop AI  45.00
01/04  Wood Supply PO #12345  75.00
01/20  Closing balance  500.00""")
    assert [(r['date'],r['vendor'],r['amount']) for r in rows]==[
        ('2026-12-31','Deposit from customer','-210.00'),('2027-01-02','Shop AI','45.00'),('2027-01-04','Wood Supply PO #12345','75.00')]
    assert not any(r['direction_unknown'] for r in rows)
    assert rows[-1]['po_number']=='12345'


def test_unknown_printed_direction_or_year_requires_review():
    row,=review.printed_rows('01/12  Studio Hosting  50.00')
    assert row['date']=='' and review.excluded(row)=='Review debit or credit'
