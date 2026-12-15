"""Cross-workspace identities, repeat imports, approvals and merchant corrections."""
import asyncio
from hashlib import sha256
from io import BytesIO
import json
from types import SimpleNamespace

from fastapi import HTTPException, UploadFile
import pytest

from app.routers import accounting, pds_moses_center as center
from app.services import sdc_spending, statement_review
from test_pds_conversation_615 import ctx
from test_sdc_atlas_inbox_772 import req
from test_statement_review_774 import upload
from test_amex_expenses_782 import HEADER


def charge(day, vendor, name, amount):
    return f'{day},{vendor},{name},-12345,{amount},{vendor},Merchandise & Supplies-Computer Supplies\n'.encode()


def test_sdc_review_survives_reimports_and_workspace_switches(req):
    root=req.app.state.data_dir
    original='JASON DANIEL BREWSTE'
    vendor='OPENAI* CHATGPT CRED'
    csv=HEADER+charge('11/10/2026',vendor,original,'90')+charge('11/11/2026','Shop','REESE BREWSTER','10')
    doc=upload(req,'statement','november.csv',csv)
    spending=lambda: sdc_spending.overview(req,period='all')
    data=spending()
    assert [(p['name'],p['active']) for p in data['people']]==[('Unassigned',True),('Jason Brewster',True),('Reese Brewster',True)]
    row=next(r for r in data['items'] if r['vendor']==vendor)
    assert (row['person_name'],row['category'])==('Jason Brewster','Software / Subscriptions')
    # Recreate the saved ID from before the workspace-only roster.
    old='cardholder:'+sha256(original.casefold().encode()).hexdigest()[:24]
    sdc_spending.save_expense(req,{'expense_scope':'personal','category':'Subscription tools'},row['record_id'])
    path=sdc_spending.paths(req)[0]
    historical=json.loads(path.read_text());historical[0].update(person_id=old,person_name=original)
    path.write_text(json.dumps(historical))
    before=path.read_bytes()
    req.app.state.users_store=SimpleNamespace(path=root/'invalid-pds-users.json')
    req.app.state.users_store.path.write_text('not valid json')
    assert upload(req,'statement','repeat.csv',csv)['id']==doc['id']
    upload(req,'statement','december.csv',HEADER+charge('12/02/2026','OPENAI* NEW PLAN',original,'55')+
           charge('12/03/2026','Hardware Shop','UNRELATED PERSON','8'))
    data=spending()
    assert path.read_bytes()==before
    new=next(r for r in data['items'] if r['amount']=='55.00')
    assert (new['person_id'],new['expense_scope'],new['category'])==('sdc:jason-brewster','personal','Subscription tools')
    unknown=next(r for r in data['items'] if r['amount']=='8.00')
    assert unknown['person_id']=='unassigned' and unknown['category']=='Merchandise & Supplies-Computer Supplies'
    assert data['summary']['net']=='163.00' and len(data['items'])==4
    assert sdc_spending.overview(req,period='all',person='self')['items']==[]
    for foreign in ('user:u1','employee:tech',old):
        with pytest.raises(HTTPException) as err:sdc_spending.save_expense(req,dict(person_id=foreign),new['record_id'])
        assert err.value.status_code==422
    sdc_spending.save_expense(req,{'person_id':'sdc:reese-brewster'},row['record_id'])
    first=statement_review.sdc_report(req,doc['id'])['items'][0]
    assert first['paid_by']=='Reese Brewster' and first['cardholder']==original
    from app.services import sdc_mail_intake
    report=sdc_mail_intake.chat(req,SimpleNamespace(message='How much did each person spend on my latest Amex statement?'))
    assert 'spending by person' in report['answer'] and report['navigation'][0]['target']=='sdc_statement'


def test_moses_emailed_workbook_approval_retains_original_and_cardholder(req):
    from amex_workbook_fixture import workbook
    raw=workbook()
    req.session['active_platform']='pds'
    req.session['accounting_pin_user']=req.state.auth_user['id']
    req.query_params={}
    case=center.store(req,center.Input(sender='finance@example.test',subject='Monthly card statement',body='Please see attached.'),
                      'case-statement-784',[('activity.xlsx',raw)])
    with center.database(req) as db:
        f=db.execute('SELECT id FROM files WHERE case_id=?',(case,)).fetchone()[0]
        row=json.loads(db.execute('SELECT data FROM cases WHERE id=?',(case,)).fetchone()[0])
    assert row['kind']=='Financial statement'
    preview=asyncio.run(center.preview_statement(req,case,f))
    lines=preview['fields']['transactions']
    assert [r['employee'] for r in lines]==['A Example','A Example','B Example']
    assert lines[1]['exclude_from_expenses'] and lines[0]['expense_scope']=='business'
    assert accounting.read(accounting.paths(req),'statements')==[]
    approved=center.StatementApproval(version=preview['version'],token=preview['token'])
    with pytest.raises(HTTPException):center.approve_statement(req,case,f,approved.model_copy(update={'token':'a'*64}))
    saved=center.approve_statement(req,case,f,approved)
    with pytest.raises(HTTPException):center.approve_statement(req,case,f,approved)
    assert saved['created']
    only,=accounting.read(accounting.paths(req),'statements')
    assert only['transactions']==lines and only['period_start']=='2026-12-02'
    assert (accounting.paths(req)/'attachments'/only['attachment']).read_bytes()==raw
    from app.services import mail_finance
    assert mail_finance.auto_statement(req,'pds','second-case',[('renamed.xlsx',raw)],'')==(only['id'],False)
    assert statement_review.chat_report(req,'pds')['navigation'][0]['statement_id']==only['id']
    assert 'A Example · $80.00' in statement_review.chat_report(req,'pds','person')['answer']
    req.session['active_platform']='sdc'
    with pytest.raises(HTTPException):asyncio.run(center.preview_statement(req,case,f))


def test_pds_roster_software_and_office_category_stay_separate(req):
    req.session['active_platform']='pds'
    req.session['accounting_pin_user']=req.state.auth_user['id']
    req.query_params={}
    path=req.app.state.data_dir/'roster.json'
    path.write_text(json.dumps({'items':[{'name':'Jason Brewster'},{'name':'Reese Brewster'},{'name':'PDS Person'}]}))
    req.app.state.employees_store=SimpleNamespace(path=path)
    csv=HEADER+charge('12/11/2026','OPENAI Monthly','JASON DANIEL BREWSTE','25')+charge('12/12/2026','Tools','PDS PERSON','12')
    def scan():
        return asyncio.run(accounting.extract('statements',req,UploadFile(BytesIO(csv),filename='activity.csv')))['fields']
    fields=scan(); first,second=fields['transactions']
    assert (first['employee'],first['category'],second['employee'])==('Jason Brewster','Software / Subscriptions','PDS Person')
    tested={**first,'date':'2026-11-10','category':'Office software','category_reviewed_at':'2026-12-01T08:00:00+00:00'}
    accounting.write(accounting.paths(req),'statements',[dict(id='prior',transactions=[tested])])
    assert scan()['transactions'][0]['category']=='Office software'


def test_pds_content_recognition_and_cross_period_overlap(req):
    from amex_workbook_fixture import workbook
    req.session['active_platform']='pds'
    raw=workbook()
    case=center.store(req,center.Input(sender='office@example.test',subject='FW: activity',body='See attachment.'),
                      'case-generic-784',[('activity.xlsx',raw)])
    with center.database(req) as db:
        row=json.loads(db.execute('SELECT data FROM cases WHERE id=?',(case,)).fetchone()[0])
    assert row['kind']=='Financial statement'
    line=dict(transaction_ref='REF-01',card_last4='2345',amount=10.0,date='2026-12-01')
    with pytest.raises(HTTPException) as err:accounting.check_statement_overlap({'transactions':[line]},[{'transactions':[line]}])
    assert err.value.status_code==409
    accounting.check_statement_overlap({'transactions':[line]},[{'transactions':[{**line,'card_last4':'7654'}]}])


def test_pdf_separate_card_headers_in_both_orders():
    from reportlab.pdfgen.canvas import Canvas
    buffer=BytesIO()
    pdf=Canvas(buffer)
    text=pdf.beginText(55,770)
    text.setFont('Courier',10)
    for line in ['American Express Credit Card Statement','Statement period: 11/01/26 - 11/30/26','New charges',
                 'Card member: JASON DANIEL BREWSTE','Account ending in 12345','11/03  OpenAI ChatGPT       90.00',
                 'Account ending in 45678','Card member: REESE BREWSTER','11/07  Shop                 10.00',
                 'Account ending in 49999','11/08  Shop                  8.00']:
        text.textLine(line)
    pdf.drawText(text);pdf.save()
    rows=statement_review.extract('activity.pdf',buffer.getvalue())
    assert [(row['cardholder'],row['card_last4'],row['amount']) for row in rows]==[
        ('JASON DANIEL BREWSTE','2345','90.00'),('REESE BREWSTER','5678','10.00'),('','9999','8.00')]


@pytest.mark.parametrize('vendor,expected',[('RENDER.COM SAN FRANCISCO CA','Software / Subscriptions'),
                                             ('Rendering Hardware','Computer Supplies')])
def test_hosting_descriptor_and_hardware_are_distinct(vendor,expected):
    from app.services.statement_categories import charge_category
    assert charge_category(dict(vendor=vendor,category='Computer Supplies'),[])==expected
