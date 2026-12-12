from itertools import product
from types import SimpleNamespace

import pytest
from app.routers import workspaces
from app.services import sdc_inquiry_review as review, sdc_mail_intake as inbox
from test_sdc_atlas_inbox_772 import req
from test_pds_conversation_615 import ctx


def inquiry(subject, body, sender='buyer@example.test', kind='Inquiry', **fields):
    return dict(subject=subject,body=body,sender=sender,original_sender=fields.pop('original_sender',sender),
                kind=kind,fields=fields,attachments=[])


@pytest.fixture
def orders(req):
    for name, records in {
        'customers': [dict(id='a',name='Studio North',email='buyer@example.test'),
                      dict(id='b',name='Studio South',email='south@example.test')],
        'orders': [dict(id='one',ref='SD-77',customer_id='a',status='Shipped',tracking_number='OWN-12345'),
                   dict(id='two',ref='SD-177',customer_id='b',status='Shipped',tracking_number='OTHER-9988')]
    }.items():
        workspaces.save(workspaces.location(req,'sdc',name),records)
    return req


@pytest.mark.parametrize('who,reference,order_id',[
    ('buyer@example.test','SD-77','one'),('BUYER@example.test','SD-77','one'),('south@example.test','SD-177','two'),
    ('buyer@example.test','SD-177',''),('buyer@example.test','SD-777',''),('outsider@example.test','SD-77',''),
    ('buyer@example.test','SD-77 and order SD-177',''),('buyer@example.test','SD-77 and SD-177',''),
])
def test_verified_reply_only_uses_own_order(orders,who,reference,order_id):
    row=inquiry('Shipment update','What is the status of order '+reference+'?',sender=who)
    result=review.preview(orders,row)
    assert result['order_id']==order_id
    if not order_id:
        assert 'confirm your order number' in result['body'] and 'tracking number is' not in result['body']


def test_quoted_contact_and_private_values_do_not_become_customer_evidence(orders):
    row=inquiry('Fwd: status','Please take a look\nFrom: Buyer <buyer@example.test>\nSubject: status\nWhere is order SD-77?\n'
                'On Monday, South wrote:\nOur order SD-177 went to the wrong office.',
                sender='Office <office@example.test>',original_sender='Buyer <buyer@example.test>')
    result=review.preview(orders,row)
    assert result['order_id']=='one' and 'OTHER' not in result['body']
    assert 'OWN-12345' not in review.preview(orders,row,True)['body']


def test_ambiguous_customer_orders_and_unrecorded_status(orders):
    path=workspaces.location(orders,'sdc','orders')
    rows=workspaces.load(path)
    rows.append(dict(id='three',ref='SD-88',customer_id='a',status='Private factory hold; wholesale cost $120'))
    workspaces.save(path,rows)
    assert not review.preview(orders,inquiry('Status','Can I get an update?'))['order_id']
    result=review.preview(orders,inquiry('Status','Any update on order SD-88?'))
    assert result['order_id']=='three' and 'wholesale' not in result['body'] and '$120' not in result['evidence']


@pytest.mark.parametrize('dims,material,zipcode',list(product(['','32 x 80'],['','rattan'],['','deliver to 92025'])))
def test_quote_asks_only_for_missing_specifications(req,dims,material,zipcode):
    result=review.preview(req,inquiry('Can you quote this?',f'Please price a door. {dims} {material} {zipcode}'))
    answer=result['body']
    assert ('the opening dimensions' in answer)==(not dims)
    assert ('your preferred material or finish' in answer)==(not material)
    assert ('the delivery ZIP code' in answer)==(not zipcode)


@pytest.mark.parametrize('subject,text,word',[
    ('Price for delivery','Can you price a pair of walnut doors?','opening dimensions'),
    ('My order was damaged','One panel arrived damaged','photo'),
    ('SD-77 payment','How do I pay for order SD-77?','billing details'),
    ('Customer request','Hello there','received your message'),
    ('Quote 45678','Please quote 32 x 80 in oak','delivery ZIP code'),
    ('Quote','Can I get a price for a slab 34 by 80 inches in rattan shipped to 92025?','put together a quote'),
])
def test_inquiries_use_requested_next_step(orders,subject,text,word):
    assert word in review.preview(orders,inquiry(subject,text))['body']


def test_no_unapproved_writes_during_financial_followup(req):
    state=req.state
    state.atlas_finance_active=False
    assert not inbox.chat(req,SimpleNamespace(message='Actually, last year'))
    answer=inbox.chat(req,SimpleNamespace(message='How much did we spend in 2026-01?'))
    assert answer['read_only'] and answer['navigation'][0]['filters']==dict(period='month',month='2026-01')
    state.atlas_finance_active=True
    assert inbox.chat(req,SimpleNamespace(message='I meant 2025 instead'))['navigation'][0]['filters']==dict(period='year',year='2025')


def test_paid_email_companion_invoice_links_once_and_keeps_files(req):
    from io import BytesIO
    from reportlab.pdfgen.canvas import Canvas
    from app.routers import sdc_accounting as routes
    from test_sdc_atlas_inbox_772 import make, review as decide
    def pdf(lines):
        data=BytesIO()
        page=Canvas(data); para=page.beginText(20,650)
        for line in lines:para.textLine(line)
        page.drawText(para);page.save()
        return data.getvalue()
    message='Studio Supply\nReceipt from Studio Supply\n$34.50\nPaid on October 19, 2026\nReceipt #AB-4523\nAmount paid\n$34.50\nCloud hosting'
    attachments=[('Invoice-SD45-0012.pdf',pdf(['Studio Supply','Invoice number SD45-0012','Invoice total $34.50'])),
                 ('Receipt-AB-4523.pdf',pdf(['Studio Supply','Receipt # AB-4523','Invoice number SD45-0012','Total paid: $34.50']))]
    make(req,message,'Fwd: Your receipt from Studio Supply #AB-4523',files=attachments,source='qa:one')
    rows=inbox.listing(req)['items']
    active,=[r for r in rows if r['state']=='Review']
    archived,=[r for r in rows if r['state']=='Supporting copy']
    row=routes.mail_ticket(req,active['id'])
    assert routes.mail_ticket(req,archived['id'])['record_id']==active['id']
    assert row['kind']=='Expense receipt' and [row['fields'][k] for k in ('reference','vendor','amount','date','category')]==[
        'AB-4523','Studio Supply','34.50','2026-10-19','Software / Subscriptions']
    assert {a['name'] for a in row['attachments']}=={a[0] for a in attachments}
    assert len(inbox.listing(req)['items'])==2
    path=workspaces.location(req,'sdc','expenses')
    workspaces.save(path,[dict(id='historical',vendor='Studio Supply Inc.',reference='AB-4523',date='2026-10-22',amount='34.50',category='Materials')])
    match,=routes.mail_ticket(req,active['id'])['expense_matches'];assert match['exact'] and match['date']=='2026-10-22'
    linked=decide(req,active['id'],'link_existing',existing_id=match['id'])
    assert linked['state']=='Linked expense' and len(workspaces.load(path))==1


def test_funding_and_recurring_charge_use_original_transaction_date(req):
    from app.services.sdc_paid_receipts import payment
    def source(sender,body):
        return 'From: '+sender+'\n\nSent: Tuesday, 17 November 2026 19:29:34\nSubject: Charge\n\n'+body
    result=payment('Fwd: Your account has been funded',source('PhoneCo <notify@phoneco.test>',
        'We charged the service account credit card (masked) $50.00\nto bring the balance to $75.00.'),'Office')
    assert (result['amount'],result['date'],result['category'])==('50.00','2026-11-17','Prepaid services')
    body=source('Jane Example <notice@m.example.test>','[Example]\nYour Plus subscription is active\nCharged today: $49 to card ending in ****\nNext renewal: December 17')
    result=payment('Fw: Subscription receipt',body,'Office')
    assert (result['vendor'],result['amount'],result['date'],result['category'])==('Example','49.00','2026-11-17','Software / Subscriptions')
    assert not payment('Fwd: Payment failed',body.replace('Charged today','Payment failed. Charged today'),'Office')


def test_possible_duplicate_requires_comparison_and_survives_reforward(req):
    from fastapi import HTTPException
    from app.routers import sdc_accounting as routes
    from test_sdc_atlas_inbox_772 import make, review as decide
    ident=make(req,'Receipt from Example Studio\nPaid October 2, 2026\nAmount paid\n$59.00',
               'Fwd: Your receipt from Example Studio')
    path=workspaces.location(req,'sdc','expenses')
    workspaces.save(path,[dict(id='prior',vendor='Example Studio, Inc.',reference='INV-85',date='2026-10-02',amount='59.00')])
    match,=routes.mail_ticket(req,ident)['expense_matches']
    assert not match['exact']
    with pytest.raises(HTTPException) as conflict:decide(req,ident,'file',paid=True)
    assert conflict.value.status_code==409
    assert decide(req,ident,'link_existing',existing_id=match['id'])['state']=='Linked expense'
    assert len(workspaces.load(path))==1


def test_edited_inquiry_is_never_reclassified_by_source_refresh(req):
    from app.routers import sdc_accounting as routes
    from test_sdc_atlas_inbox_772 import make
    ident=make(req,'Receipt from Example\nPaid on October 1, 2026\nAmount paid\n$25.00')
    with inbox.database(req) as db:
        db.execute("UPDATE tickets SET version=3,kind='Statement' WHERE id=?",(ident,))
    assert routes.mail_ticket(req,ident)['kind']=='Statement'


@pytest.mark.parametrize('body',[
    'Amount paid $20.00\nRemaining balance $180.00', 'Amount paid $20.00 CAD', 'Payment reversed. Amount paid $20.00',
])
def test_partial_foreign_and_reversed_charges_cannot_reclassify_a_bill(body):
    from app.services.sdc_paid_receipts import payment
    assert payment('Partial supplier payment',body,'billing@example.test')=={}
