"""Source and approval boundaries shared by the phone, email, receipts and CRM screens."""
from concurrent.futures import ThreadPoolExecutor
import json
from types import SimpleNamespace
from uuid import uuid4
from xml.etree import ElementTree as ET

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.routers import pds_moses_center as center,receipts
from app.services import pds_center_intake as intake, pds_native_receivables as ar, pds_native_supplier_bills as ap
from test_pds_conversation_615 import ctx

receipt='Merchant: Demo Station\nTransaction date: 2026-12-07\nGasoline $35.12\nTotal paid: $35.12\nVisa ending in 4321\nReceipt # R-303'


@pytest.mark.parametrize('subject,body,kind',[
    ('Receipt',receipt,'Expense receipt'),
    ('Office supplies','Your receipt from Office Shop\nGrand total $19.84','Expense receipt'),
    ('Course registration confirmation','Your certification order has been received. Order #4412','Expense receipt'),
    ('Your invoice from Example Auto Repair is available online','Invoice Number Amount\n004421 158.40\nView payment link','Expense receipt'),
    ('Your invoice from Example Door Supplier is available online','Invoice Number Amount\n005123 217.23','Supplier bill'),
    ('Your invoice from Office Supplies','PO #1288\nSupplier invoice #447\nBalance due $29.00','Supplier bill'),
    ('Service request','Could you send a tech? The fire exit is blocked.','Service request'),
    ('RE: JS23457','We received your invoice. This mailbox is not monitored.','Invoice receipt confirmation'),
    ('Payment receipt for JS00925','We have paid your invoice. Amount paid: $89.00','Payment inquiry'),
    ('Payment question','How can I pay our invoice?','Payment inquiry'),
    ('Invitation to bid','Construction documents attached. Division 08: doors and hardware. Bids due January 7','Large-scale bid'),
    ('Shipping confirmation','Your order has shipped. Tracking number: 12345678','Shipment'),
    ('PO #1036','Your order is now ready for will call.','Will-call pickup'),
    ('Request for quote','Please provide a quote for a new rear door.','Estimate request'),
    ('W-9','Please send an updated W-9.','Document request'),
])
def test_varied_senders(subject,body,kind):
    row=center.classify(center.Input(subject=subject,body=body,sender='A new vendor <merchant@example.test>'),'')
    assert row['kind']==kind
    if '158.40' in body:assert (row['expense_review']['amount'],row['expense_review']['payment_evidence'])==('158.40','Confirm payment')


@pytest.mark.parametrize('text,level',[
    ('Customer says this is urgent.','Clarify urgency'),
    ('The only exit is blocked.','Immediate review'),
    ('People are trapped inside.','Immediate review'),
    ('We cannot secure the building tonight.','Priority callback'),
    ('No one is trapped, but the only exit is blocked.','Immediate review'),
    ('Not an emergency. Need an estimate.',''),
    ('No one is trapped. Normal wear.',''),
    ('The fire exit is clear. Can you quote a replacement?',''),
])
def test_priority_is_an_observation(text,level):
    assert intake.triage(text).get('level','')==level


def test_separate_expenses_retry_and_duplicates(ctx):
    req,_=ctx
    ident=center.store(req,center.Input(sender='Merchant <orders@example.test>',subject='Your receipt',body='See attached.'),'fixture-inbound',
                       files=[('purchase.txt',receipt.encode())],auto_route=True)
    row=center.index(req)['items'][0]
    assert row['id']==ident and row['kind']=='Expense receipt' and row['expense_review']['card_last4']=='4321'
    assert row['expense_review']['lines']==[{'description':'Gasoline','amount':'35.12'}]
    payload=dict(vendor='Demo Station',amount='35.12',category='Fuel',date='2026-12-07',receipt_number='R-303',card_last4='4321',payment_confirmed=True)
    with pytest.raises(ValidationError):center.ExpenseReview(**{**payload,'payment_confirmed':False},version=1)
    with pytest.raises(HTTPException) as e:center.expense_preview(req,ident)
    assert e.value.status_code==403
    req.session['accounting_pin_user']=req.state.auth_user['id']
    with pytest.raises(HTTPException) as e:center.record_expense(req,ident,center.ExpenseReview(**payload,version=1))
    assert e.value.status_code==409
    routed=center.review(req,ident,center.Decision(**row,action='Approve routing',assign_to_me=True))
    assert center.assigned_cases(req)['items'][0]['id']==ident
    review=center.ExpenseReview(**payload,version=routed['version'])
    with ThreadPoolExecutor(3) as pool:results=list(pool.map(lambda _:center.record_expense(req,ident,review),range(3)))
    assert len({r['expense_id'] for r in results})==1 and not center.assigned_cases(req)['items']
    records=receipts.list_receipts(req)['items']
    assert len(records)==1 and records[0]['authorization_status']=='Pending Authorization'
    req.query_params={}
    assert receipts.get_receipt_file(req,records[0]['id']).path.is_file()
    duplicate=center.store(req,center.Input(sender='other@example.test',subject='Fwd: Your receipt',body=receipt),'another-source',auto_route=True)
    row=next(r for r in center.index(req)['items'] if r['id']==duplicate)
    row=center.review(req,duplicate,center.Decision(**row,action='Approve routing'))
    with pytest.raises(HTTPException) as e:center.record_expense(req,duplicate,review.model_copy(update={'version':row['version']}))
    assert e.value.status_code==409 and len(receipts.list_receipts(req)['items'])==1


def test_phone_retries_and_correct_contact(ctx):
    req,_=ctx
    people=[dict(id='sam',customer_id='hotel',email='sam@example.test',phone_number='555-555-0199')]
    req.app.state.crm_store=SimpleNamespace(list_contacts=lambda:people,list_customers=lambda:[dict(id='hotel',company_name='Demo Hotel')])
    payload=center.PhoneNote(request_id=uuid4(),caller='Sam',callback='(555) 555-0199',company='Demo Hotel',message='Our only exit is blocked.')
    assert center.phone_note(req,payload)==center.phone_note(req,payload)
    phone=center.index(req)['items'][0]
    assert phone['channel']=='Phone' and phone['contact']=='' and phone['triage']['level']=='Immediate review'
    assert len(center.directory_activity(req,'contact','sam')['items'])==1
    people.append(dict(id='another',customer_id='hotel',phone_number='5555550199'))
    assert 'contact_id' not in intake.directory_links(intake.directory_index(req),phone)
    req.session.pop('pds_center_pin_user')
    with pytest.raises(HTTPException):center.directory_activity(req,'contact','sam')


def test_quickbooks_read_fields(ctx):
    req,_=ctx
    node=ET.fromstring('<InvoiceRet><TxnID>i1</TxnID><TimeCreated>2026-12-01T10:00:00</TimeCreated><PONumber>C300</PONumber><TermsRef><FullName>Net 30</FullName></TermsRef><Subtotal>19.00</Subtotal><BalanceRemaining>19.00</BalanceRemaining></InvoiceRet>')
    row=ar.header(node)
    assert (row['po_number'],row['terms'])==('C300','Net 30')
    record=dict(username='test',file='test.qbw',company='Example')
    for memo in ('Original memo','Revised memo'):
        session={}
        ap.start(session)
        assert '2026-12-01' in ap.query(session)
        response=ET.fromstring('<QBXML><QBXMLMsgsRs><BillQueryRs requestID="bill-1" statusCode="0"><BillRet><TxnID>b1</TxnID><AmountDue>40.00</AmountDue><TermsRef><FullName>Net 15</FullName></TermsRef><Memo>'+memo+'</Memo></BillRet></BillQueryRs></QBXMLMsgsRs></QBXML>')
        ap.consume(req,record,session,response)
        bills=ap.snapshot(req,record)['items']
        assert len(bills)==1 and (bills[0]['memo'],bills[0]['terms'])==(memo,'Net 15')


def test_expense_draft_retains_corrections_without_posting(ctx):
    req,_=ctx
    ident=center.store(req,center.Input(sender='training@example.test',subject='Training course order confirmation',
                                       body='Your order has been received.'),'training',auto_route=True)
    row=center.index(req)['items'][0]
    row=center.review(req,ident,center.Decision(**row,action='Approve routing'))
    req.session['accounting_pin_user']=req.state.auth_user['id']
    draft=center.ExpenseDraft(version=row['version'],category='Training',vendor='Demo Training',notes='Awaiting card statement')
    center.save_expense_draft(req,ident,draft)
    assert center.expense_preview(req,ident)['notes']=='Awaiting card statement'
    assert not receipts.list_receipts(req)['items']
    with pytest.raises(HTTPException) as e:center.save_expense_draft(req,ident,draft)
    assert e.value.status_code==409


def test_phone_and_expense_queues_in_chat(ctx):
    from test_inquiry_workbench_768 import Conversation,say
    req,_=ctx
    center.phone_case(req,'manual-source',dict(contact='Pat',phone='5555550123',message='We cannot secure the building.'))
    center.store(req,center.Input(subject='Your receipt',body=receipt,sender='New retailer <store@example.test>'),'email-source',auto_route=True)
    conversation=Conversation(req)
    for question,expected in [('Show me urgent calls in the inbox','Pat'),('Show me phone tickets in the inbox','Pat'),
                              ('Show me expense receipts in the inbox','receipt')]:
        result=say(conversation,question)
        assert len(result['navigation'])==1 and expected.lower() in result['answer'].lower()
    assert 'Demo Station' in say(conversation,'Give me a quick rundown')['answer']


def test_migrate_only_untouched_sources(ctx):
    req,_=ctx
    args=center.Input(sender='Training Center <training@example.test>',subject='Your certification order has been received',body='Order #1511 is being processed')
    keys=[center.store(req,args,str(i),auto_route=True) for i in range(2)]
    with center.database(req) as db:
        for idx,key in enumerate(keys):
            raw=db.execute('SELECT data FROM cases WHERE id=?',(key,)).fetchone()[0]
            r=json.loads(raw)
            r.update(kind='Order confirmation',lane='Parts & shipping',owner='Office reviewer' if idx else '')
            db.execute('UPDATE cases SET data=? WHERE id=?',(json.dumps(r),key))
    rows={r['id']:r for r in center.index(req)['items']}
    assert rows[keys[0]]['kind']=='Expense receipt' and rows[keys[1]]['kind']=='Order confirmation'
    assert [r['version'] for r in center.index(req)['items']]==[rows[k]['version'] for k in reversed(keys)]


def test_authorized_card_suggestion_is_ambiguous_with_two_people(ctx):
    req,_=ctx
    req.session['accounting_pin_user']=req.state.auth_user['id']
    ident=center.store(req,center.Input(sender='shop@example.test',subject='Your receipt',body=receipt),'card-look-up',auto_route=True)
    _,index=receipts._paths(req)
    previous={'employee':'Pat','authorization_status':'Authorized','card_last4':'4321'}
    index.write_text(json.dumps([previous,dict(previous,employee='Another employee',authorization_status='Pending Authorization')]))
    assert center.expense_preview(req,ident)['employee_hint']=='Pat'
    index.write_text(json.dumps([previous,dict(previous,employee='Carol')]))
    assert 'employee_hint' not in center.expense_preview(req,ident)


def test_phone_desk_and_center_resolve_together(ctx,monkeypatch):
    from app.routers import pds_phone_intake as phone
    req,_=ctx
    secret='fixture-only-'+uuid4().hex
    monkeypatch.setenv('PDS_PHONE_AGENT_ID','fixture')
    monkeypatch.setenv('PDS_PHONE_INTAKE_SECRET',secret)
    call=phone.MessageCall(call=dict(call_id='c123',agent_id='fixture'),args=dict(kind='inquiry',contact='Pat',phone='5555550166',message='When will our technician arrive?',confirmed=True))
    for _ in range(2):assert phone.leave_message(call,req,'Bearer '+secret)['saved']
    row=center.index(req)['items'][0]
    assert row['channel']=='Phone' and len(center.index(req)['items'])==1
    center.review(req,row['id'],center.Decision(**row,action='Resolve'))
    assert phone.read_messages(phone.message_path(req))[row['phone_message_id']]['handled']
    row=center.index(req)['items'][0]
    center.review(req,row['id'],center.Decision(**row,action='Reopen'))
    assert not phone.read_messages(phone.message_path(req))[row['phone_message_id']]['handled']
    phone.handle_message(row['phone_message_id'],req)
    assert center.index(req)['items'][0]['state']=='Resolved'
