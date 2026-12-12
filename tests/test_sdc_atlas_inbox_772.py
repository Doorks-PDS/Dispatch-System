from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from types import SimpleNamespace
from uuid import uuid4
import json

import pytest
from fastapi import HTTPException
from app.routers import pds_moses_center as center, sdc_accounting as routes
from app.services import sdc_mail_intake as inbox, sdc_atlas_delivery as delivery, pds_mail_routing
from test_pds_conversation_615 import ctx

BILL='Vendor: Valley Lumber\nInvoice # VL-402\nInvoice date: 12/02/2026\nDue date: 01/01/2027\nPO # PO-201\nInvoice total: $140.52'
PAID='Merchant: Main Supply\nTransaction date: 2026-12-05\nYour receipt # R-35\nPlywood $78.30\nTotal paid: $78.30\nVisa ending 6978'
BASE_SUBJECT='Fwd: Invoice attached'


@pytest.fixture
def req(ctx,monkeypatch):
    request,_=ctx
    request.session['active_platform']='sdc'
    monkeypatch.setenv('PDS_INBOUND_MOSES','moses@team.resend.app')
    monkeypatch.setenv('PDS_INBOUND_WEBHOOK_SECRET','test-secret')
    monkeypatch.setenv('RESEND_API_KEY','test')
    monkeypatch.setenv('SDC_ATLAS_FROM','atlas@example.test')
    return request


def make(req,body=BILL,subject=BASE_SUBJECT,files=(),source=None):
    message=center.Input(subject=subject,body='---------- Forwarded message ----------\nFrom: Valley Supply <orders@example.test>\nTo: Owner\n\n'+body,sender='Owner <owner@example.test>')
    return inbox.ingest(req,source or str(uuid4()),message,files,[])


def review(req,ident,action,**changes):
    row=routes.mail_ticket(req,ident)
    data={**row['fields'],'kind':row['kind'],'version':row['version'],'action':action,**changes}
    return inbox.review(req,ident,routes.MailReview(**data))


@pytest.mark.parametrize(('subject','message','kind'),[
    ('Vendor invoice',BILL,'Supplier bill'),('Receipt',PAID,'Expense receipt'),
    ('Monthly card statement','Total $505.00','Statement'),('Can I pay by card?','Can I pay our invoice?','Inquiry'),
    ('Quote request','What would a set of doors cost?','Inquiry'),('Remittance advice','We paid your invoice','Inquiry')])
def test_classify(subject,message,kind):
    assert inbox.draft(subject,message,'Test Vendor <demo@example.test>','')[1]==kind


def test_signed_receiver_routing_and_repeat(req,monkeypatch):
    source=str(uuid4())
    event={'type':'email.received','data':{'email_id':source,'to':['atlas@team.resend.app']}}
    calls=[]
    def provider(key):
        calls.append(key)
        return {'from':'Vendor <v@example.test>','subject':'Your invoice','text':BILL}
    monkeypatch.setattr(center,'provider',provider)
    a=center.receive(req,event)
    assert center.receive(req,event)==a and calls==[source]
    assert not (req.app.state.data_dir/'moses_center.sqlite').exists()
    assert inbox.listing(req)['items'][0]['id']==a['id']
    for dest in ['atlas@unrelated.resend.app','unmapped@example.test']:
        assert center.receive(req,{**event,'data':{**event['data'],'to':[dest]}})=={'tracked':False}
    req.session['active_platform']='pds'
    with pytest.raises(HTTPException):routes.mail_ticket(req,a['id'])
    assert all(r['id']!=a['id'] for r in center.index(req)['items'])


def test_multiple_real_documents(req):
    from reportlab.pdfgen.canvas import Canvas
    def pdf(value):
        out=BytesIO();page=Canvas(out);text=page.beginText(45,705)
        for ln in value.splitlines():text.textLine(ln)
        page.drawText(text);page.save();return out.getvalue()
    first=make(req,'Invoices attached',files=[('inv1.pdf',pdf(BILL)),('inv2.pdf',pdf(BILL.replace('VL-402','VL-410').replace('140.52','225.10')))])
    rows=inbox.listing(req)['items']
    assert sorted(x['amount'] for x in rows)==['140.52','225.10']
    assert routes.mail_ticket(req,first)['original_sender']=='Valley Supply <orders@example.test>'
    assert routes.mail_original(req,first,0).body.startswith(b'%PDF')
    assert len(routes.mail_ticket(req,first)['attachments'])==1


def test_draft_bill_and_retry(req):
    ident=make(req)
    draft=review(req,ident,'save',notes='Doors PO')
    assert (draft['fields']['amount'],draft['fields']['reference'],draft['fields']['date'],draft['fields']['due_date'])==('140.52','VL-402','2026-12-02','2027-01-01')
    with pytest.raises(HTTPException) as e:review(req,ident,'file',version=1)
    assert e.value.status_code==409
    with ThreadPoolExecutor(2) as pool:
        rows=list(pool.map(lambda _:review(req,ident,'file'),range(2)))
    assert rows[0]['record_id']==rows[1]['record_id']
    path=req.app.state.data_dir/'accounting_ledger/sdc/bills.json'
    assert len(json.loads(path.read_text()))==1 and json.loads(path.read_text())[0]['atlas_ticket_id']==ident
    with pytest.raises(HTTPException):review(req,make(req),'file')
    assert not (req.app.state.data_dir/'accounting_ledger/pds/bills.json').exists()


def test_paid_receipt_requires_approval(req):
    ident=make(req,PAID,'Fwd: Your receipt')
    with pytest.raises(HTTPException):review(req,ident,'file')
    rec=review(req,ident,'file',paid=True)
    other=review(req,make(req,PAID,'Fwd: Your receipt'),'file',paid=True)
    entries=json.loads((req.app.state.data_dir/'business_workspaces/sdc/expenses.json').read_text())
    assert rec['record_id']==other['record_id'] and len(entries)==1 and entries[0]['atlas_ticket_id']==ident
    assert entries[0]['category']=='Materials'
    req.state.auth_role='tech'
    with pytest.raises(HTTPException):inbox.listing(req)


def test_saved_then_approved_reply(req,monkeypatch):
    ident=make(req);sent=[]
    draft=dict(to='orders@example.test',subject='Re: invoice',body='Thanks, we have your invoice.',version=1)
    def send(data,key):
        sent.append(data)
        return str(uuid4())
    monkeypatch.setattr(delivery,'submit',send)
    with pytest.raises(HTTPException):delivery.reply(req,ident,routes.AtlasReply(**draft,action='send'))
    saved=delivery.reply(req,ident,routes.AtlasReply(**draft,action='save'))
    draft['version']=saved['version']
    with pytest.raises(HTTPException):delivery.reply(req,ident,routes.AtlasReply(**{**draft,'body':'Different'},action='send'))
    for _ in range(2):delivery.reply(req,ident,routes.AtlasReply(**draft,action='send'))
    assert len(sent)==1 and sent[0]['reply_to']=='atlas@team.resend.app' and 'atlas@example.test' in sent[0]['from'] and 'cc' not in sent[0]


def test_chat_followup(req):
    a=make(req)
    def ask(t):return inbox.chat(req,SimpleNamespace(message=t))
    r=ask('Show me forwarded bills from Valley')
    assert r['atlas_mail_links'][0]['case_id']==a
    req.state.atlas_mail_links=r['atlas_mail_links']
    assert '$140.52' in ask('Open the first one')['answer']
    assert ask('Open accounting hub')['navigation'][0]['target']=='sdc_accounting'
    assert 'atlas@team.resend.app' in ask('Where should I forward bills?')['answer']
    assert ask('Open PDS accounting hub') is None


def test_reminder_has_exact_internal_recipients():
    assert pds_mail_routing.reminder_copies(['customer@example.test'])==['invoice@prioritydoors.com','office@prioritydoors.com']
    assert pds_mail_routing.reminder_copies(['INVOICE@prioritydoors.com'])==['office@prioritydoors.com']


def test_manual_reminder_cleans_saved_copies_before_transport(ctx,monkeypatch):
    from app.services import pds_business_mail as mail, pds_invoice_tracker as tracker
    req,_=ctx
    captured=[]
    monkeypatch.setattr(mail,'settings',lambda req:{'from':pds_mail_routing.MOSES,'reply_to':pds_mail_routing.MOSES})
    monkeypatch.setattr(mail.transport,'ready',lambda *args:None)
    monkeypatch.setattr(mail.transport,'send_resend',lambda d,**kw:captured.append(d) or 'provider-id')
    monkeypatch.setattr(mail.transport,'delivery_receipt',lambda _:dict(provider_message_id='provider-id'))
    monkeypatch.setattr(tracker,'record_manual',lambda *args:None)
    ident=uuid4().hex;data=dict(to='cust@example.test',cc='reception@prioritydoors.com; estimates@prioritydoors.com; owner@example.test',subject='Invoice reminder',body='Please see invoice.')
    row=mail.save(req,ident,mail.Draft(**data),reminder={'number':'DEMO1'})
    assert row['cc']==list(pds_mail_routing.REMINDER_COPIES)
    # Simulate a draft prepared on the previous release.
    path=mail.path_for(req,ident)
    row['cc']=['estimates@prioritydoors.com']
    mail.persist(path,row)
    mail.submit(req,ident,row['version'])
    assert captured[0]['to']==['cust@example.test'] and captured[0]['cc']==list(pds_mail_routing.REMINDER_COPIES)


def test_nonzero_remaining_balance_is_not_fully_paid():
    subject='Supplier invoice'
    text=BILL+'\nAmount paid: $140.00\nBalance due: $0.52'
    assert inbox.draft(subject,text,'Vendor <v@example.test>','')[1]=='Supplier bill'


def test_mailbox_check_runs_only_once(req,monkeypatch):
    sent=[]
    monkeypatch.setattr(delivery,'submit',lambda p,k:sent.append(p) or str(uuid4()))
    monkeypatch.delenv('SDC_ATLAS_MAIL_CHECK',raising=False)
    delivery.verify_once(req.app)
    assert not sent
    monkeypatch.setenv('SDC_ATLAS_MAIL_CHECK',str(uuid4()))
    with ThreadPoolExecutor(2) as pool:list(pool.map(lambda _:delivery.verify_once(req.app),range(2)))
    assert len(sent)==1 and sent[0]['to']==['atlas@team.resend.app']
