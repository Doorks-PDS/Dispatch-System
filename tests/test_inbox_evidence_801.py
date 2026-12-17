"""Production-style intake and Desktop query receipts against an isolated company."""
import asyncio
import json
import time
from types import SimpleNamespace
from uuid import uuid4
from xml.etree import ElementTree as ET

import pytest

from app.routers import pds_moses_center as center, pds_purchase_orders as orders, pds_qbwc as service
from app.services import pds_desktop_directory as directory, pds_desktop_numbers as numbers
from app.services import pds_qbwc as connector, pds_quickbooks_numbering as numbering
from app.services import moses_mail_actions as actions, pds_shipment_inbox as shipping
from app.services import pds_billing_replies as billing
from test_inbound_actions_798 import req, deliver, ctx

SUBJECT='Fwd: PO #70001 has shipped'
BODY='FedEx tracking #999999991234. Expected delivery December 18, 2026'


def stored(req, ident):
    with center.database(req) as db:
        return json.loads(db.execute('SELECT data FROM cases WHERE id=?',(ident,)).fetchone()[0])


@pytest.mark.parametrize('subject,body,emails,terms,kind', [
    ('Re: Invoice #777', 'Please send all future invoices to invoices@example.test.\nThanks,\nmanager@example.test',
     ['invoices@example.test'],[], 'Invoice correspondence'),
    ('Fwd: Re: Invoice #777','From: Nancy <nancy@example.test>\nTo: owner@example.test\nSubject: Re: Invoice #777\n\n'
     'Our billing email is ap@example.test. Our terms are Net-45.\nFrom: sender@example.test\nPrevious terms Net 15.',
     ['ap@example.test'],['Net 45'],'Invoice correspondence'),
    ('Re: Invoice #12342','Payment terms are 45 days from invoice date.',[],['45 days from invoice'],'Invoice correspondence'),
    ('Payment terms','Can you confirm our payment terms?',[],[],'Payment inquiry'),
    ('Re: Invoice #12342','Please send all future invoices to me directly.\nRegards,\npersonal@example.test',[],[],'Invoice correspondence'),
    ('Re: Invoice #12342','Are our terms Net 30 or Net 60?',[],['Net 30','Net 60'],'Invoice correspondence'),
    ('Re: Payment reminder · QuickBooks invoice #31001','Our terms are Net 60.',[],['Net 60'],'Invoice correspondence'),
])
def test_invoice_reply(req,monkeypatch,subject,body,emails,terms,kind):
    row=deliver(req,monkeypatch,subject,body)
    assert row['kind']==kind
    assert not row['routing_pending'] and row['state']=='Review'
    assert not row.get('auto_intake') and not row.get('auto_filing')
    assert row['contact'] not in emails
    view=center.read_case(req,row)
    assert view['billing_review']['emails']==emails
    assert view['billing_review']['terms']==terms
    if len(terms)>1:
        assert view['billing_review']['ambiguous']
    assert 'billing_review' not in stored(req,row['id'])


@pytest.mark.parametrize('subject,body', [
    ('Invoice #12','Invoice date 12/01\nPayment terms Net 30\nInvoice total: $750.00'),
    ('Re: Invoice #12','Thanks!\nFrom: Previous <previous@example.test>\nPlease send invoices to old@example.test.'),
    ('Re: Invoice #12','Received it.\n> Send invoice to ap@example.test.\n> Payment terms Net 60'),
    ('Re: Invoice #12','Please install at the new address.\nRegards'),
    ('New account setup','Please send access to access@example.test.'),
])
def test_ignored_text(subject,body):
    assert not billing.assess(subject,body,'customer@example.test')


def test_legacy_does_not_override_reviewed_cases(req):
    data=center.Input(subject='Re: Invoice #31001',body='Please submit invoices to ap@example.test.',sender='owner@example.test')
    ident=center.store(req,data,'legacy')
    with center.database(req) as db:
        for i,extra in enumerate(({},dict(owner='staff'),dict(history=[{'action':'Save review'}]),dict(inbox_folder='Reviewed'))):
            row=stored(req,ident)
            row.update(id='r'+str(i),kind='Supplier bill',lane='Accounting',routing_pending=True,**extra)
            db.execute('INSERT INTO cases VALUES (?,?,?)',(row['id'],'original'+str(i),json.dumps(row)))
        center.prepare_existing_inquiries(db,req)
        center.prepare_existing_inquiries(db,req)
    assert stored(req,'r0')['kind']=='Invoice correspondence'
    assert all(stored(req,'r'+str(i))['kind']=='Supplier bill' for i in range(1,4))


@pytest.fixture
def desktop(req,monkeypatch):
    req.session['active_platform']='pds'
    monkeypatch.setenv('PDS_QUICKBOOKS_EDITION','desktop')
    monkeypatch.setenv('PDS_QBWC_PUBLIC_URL','https://fixture.example.test')
    monkeypatch.setenv('DOORKS_SESSION_SECRET',uuid4().hex)
    session=dict(stage='ap_requested',ap_page=1,ap_run=uuid4().hex,expires=time.time()+100,
                 token=connector._digest('ticket'))
    record=dict(company='Example',username='fixture',file='fixture.qbw',session=session,
                origin=connector._origin(),verified_at=directory.now())
    connector._store(connector._path(req),record)
    return directory.company_scope(record)


def refresh(req,numbers=('70001',),closed=False):
    # Simulate an actual SOAP response using a fresh request-scoped cache.
    request=SimpleNamespace(app=req.app,state=SimpleNamespace())
    env=ET.Element('{'+connector.SOAP+'}Envelope')
    method=ET.SubElement(ET.SubElement(env,'{'+connector.SOAP+'}Body'),'{'+connector.INTUIT+'}receiveResponseXML')
    ET.SubElement(method,'ticket').text='ticket'
    root=ET.Element('QBXML')
    rs=ET.SubElement(ET.SubElement(root,'QBXMLMsgsRs'),'PurchaseOrderQueryRs',
                     requestID='ap-1',statusCode='0',iteratorRemainingCount='0')
    for i,number in enumerate(numbers):
        po=ET.SubElement(rs,'PurchaseOrderRet')
        for name,value in dict(TxnID='txn'+str(i),RefNumber=number,TxnDate='2026-12-16',
                              TotalAmount='200.00',IsFullyReceived=str(closed).lower()).items():
            ET.SubElement(po,name).text=value
        ET.SubElement(ET.SubElement(po,'VendorRef'),'FullName').text='Example vendor'
    ET.SubElement(method,'response').text=ET.tostring(root,encoding='unicode')
    async def stream():
        yield ET.tostring(env)
    request.stream=stream
    result=asyncio.run(service.service(request))
    assert b'>99<' in result.body,result.body
    assert result.background
    asyncio.run(result.background())


def test_wait_for_exact_quickbooks_po_and_undo(req,desktop,monkeypatch):
    row=deliver(req,monkeypatch,SUBJECT,BODY)
    assert row['waiting_company']==desktop
    assert center.read_case(req,row)['shipment_review']['status']=='waiting'
    assert not orders._paths(req,create=False)[0].exists()
    refresh(req)
    linked=stored(req,row['id'])
    assert linked['order_id'].startswith('qbpo-') and linked['state']=='Approved'
    assert linked['auto_shipment']['desktop_only']
    assert linked['tracking']=='999999991234'
    assert not orders._paths(req,create=False)[0].exists()
    shipping.retry_after_sync(req,desktop)
    assert stored(req,row['id'])==linked
    actions.undo(req,row['id'],linked['version'],'staff')
    shipping.retry_after_sync(req,desktop)
    after=stored(req,row['id'])
    assert not after['order_id'] and after['state']=='Review'


def test_link_reuses_verified_local_order(req,desktop,monkeypatch):
    order=dict(id='order',po_number='PO-00008',vendor='Example vendor',status='Ordered',supplier_id='supp')
    path=orders._paths(req)[0]
    orders._write(path,[order])
    row=deliver(req,monkeypatch,SUBJECT,BODY)
    numbering._store_verified_reference(req,kind='supplier_po',doorks_number=order['po_number'],company_id=desktop,
        quickbooks_id='txn0',quickbooks_number='70001',checked_against_provider=True,
        source_details=dict(source_hash=numbers.source_hash('supplier_po',order)))
    refresh(req)
    linked=stored(req,row['id'])
    assert linked['order_id']=='order' and linked['state']=='Approved'
    assert orders._read(path,[])[0]['tracking_number']=='999999991234'
    actions.undo(req,row['id'],linked['version'],'staff')
    assert orders._read(path,[])==[order]


@pytest.mark.parametrize('situation',['untrusted','ambiguous','closed','hold','reviewed','other_company','absent'])
def test_no_unsafe_or_stale_updates(req,desktop,monkeypatch,situation):
    row=deliver(req,monkeypatch,SUBJECT,BODY+(' Do not file.' if situation=='hold' else ''),
                auth='fail' if situation=='untrusted' else 'pass')
    if situation in ('other_company','reviewed'):
        changed=dict(waiting_company='other') if situation=='other_company' else dict(inbox_folder='Reviewed')
        with center.database(req) as db:
            db.execute('UPDATE cases SET data=? WHERE id=?',(json.dumps({**row,**changed}),row['id']))
    refresh(req,() if situation=='absent' else ('70001','70001') if situation=='ambiguous' else ('70001',),situation=='closed')
    after=stored(req,row['id'])
    assert not after.get('order_id') and after['state']=='Review'
    if situation=='absent':
        assert after==row

PICKUP_SUBJECT='FW: PO #70001 has shipped from Sample Supply'
PICKUP_BODY="""From: Sales <supplier@example.test>
Subject: PO #70001 has shipped from Sample Supply
Sample Supply Shipment Notification
Your purchase order 70001, or a portion of the order, has been shipped by Sample Supply.
Sales order number EX1234.
Delivery Address:
WILL CALL
Items Shipped:
Shipped: 2
Tracking Information: PERSON.ABC123
Carrier: WILL CALL/PICK UP
Date: December 17, 2026"""


def test_will_call_is_a_method_not_a_carrier_or_ready_event(req,desktop,monkeypatch):
    row=deliver(req,monkeypatch,PICKUP_SUBJECT,PICKUP_BODY)
    assert row['kind']=='Will-call pickup' and row['pickup_pending']
    assert row['tracking']=='' and row['carrier']=='Will call' and row['vendor_order_number']=='EX1234'
    assert not row.get('auto_notice') and not row.get('auto_shipment')
    assert 'is ready' not in center.suggested_reply(row)
    view=center.read_case(req,row)
    assert view['shipment_review']['status']=='waiting'
    with center.database(req) as db:
        brief=center._morning_queues(req,db)
    assert brief['inquiries']==brief['awaiting_review']==0
    assert not brief['review_brief']['actions']
    refresh(req)
    # A new HTTP request gets the complete new snapshot, never a partial page.
    fresh=SimpleNamespace(app=req.app,state=SimpleNamespace())
    view=center.read_case(fresh,stored(req,row['id']))
    assert view['shipment_review']['status']=='linked'
    assert view['state']=='Review' and view['pickup_pending']
    assert 'tracking' not in view['next_step'].lower()


def test_will_call_preserves_explicit_readiness():
    data=center.Input(subject='Order pickup PO-00003',sender='a@example.test',
                     body='Your order is ready for pickup.\nCarrier: WILL CALL/PICK UP')
    row=center.classify(data,'')
    assert row['kind']=='Will-call pickup' and not row.get('pickup_pending')


def test_update_invoice_bill_to_separate_from_jobsite(req,monkeypatch):
    requested='Example Health LLC\nAttn: Accounts Payable\n111 Sample Rd\nSample City, CA 90000-1234'
    body=('Thank you for the invoice, however the vendor account is set up with Payment Terms of Net 45, '
          'so it will be paid next month.\nPlease update Bill To so future invoices are accurate:\n'
          'Bill to:\n'+requested+'\nRegards,\nAlex\nAccounts Payable\nap@example.test')
    row=deliver(req,monkeypatch,'Re: Invoice #70002',body)
    assert row['kind']=='Invoice correspondence' and row['address']==''
    review=center.read_case(req,row)['billing_review']
    assert review['emails']==[] and review['terms']==['Net 45']
    assert review['bill_to']==requested and 'Bill To' in review['summary']
    assert not row.get('auto_intake') and not row.get('bill_id')
    row=deliver(req,monkeypatch,'Re: Invoice #70003',
        'Good morning, all invoices go to ap@example.test.\nThanks,\nOwner\nowner@example.test')
    review=center.read_case(req,row)['billing_review']
    assert review['emails']==['ap@example.test'] and review['bill_to']==''


def test_existing_will_call_pending_is_reclassified_once(req,desktop):
    data=center.Input(subject=PICKUP_SUBJECT,body=PICKUP_BODY,sender='staff@example.test')
    ident=center.store(req,data,'saved',auto_route=True)
    row=stored(req,ident)
    row.pop('pickup_pending')
    row.update(kind='Shipment',carrier='',tracking='PERSON.ABC123',routing_pending=True,auto_reason='Check tracking.')
    with center.database(req) as db:
        db.execute('UPDATE cases SET data=? WHERE id=?',(json.dumps(row),ident))
        center.prepare_existing_inquiries(db,req)
        center.prepare_existing_inquiries(db,req)
    revised=stored(req,ident)
    assert revised['kind']=='Will-call pickup' and revised['pickup_pending'] and not revised['tracking']
    assert not revised.get('auto_reason') and not revised.get('auto_notice')
    assert revised['version']==row['version']+1


def test_live_update_shows_waiting_without_changing_old_pickup_or_review(req,desktop,monkeypatch):
    row=deliver(req,monkeypatch,PICKUP_SUBJECT,PICKUP_BODY)
    row.pop('pickup_pending')
    row.update(kind='Shipment',carrier='',tracking='PERSON.ABC123',auto_reason='Check tracking.')
    with center.database(req) as db:
        db.execute('UPDATE cases SET data=? WHERE id=?',(json.dumps(row),row['id']))
    result=center.morning_update(req)
    assert [item['id'] for item in result['waiting_for_sync']]==[row['id']]
    item=result['received']['items'][0]
    assert item['kind']=='Will-call pickup' and item['status']=='Awaiting PO sync'
    assert not item.get('reason') and stored(req,row['id'])==row
    with center.database(req) as db:
        row.update(inbox_folder='Reviewed')
        db.execute('UPDATE cases SET data=? WHERE id=?',(json.dumps(row),row['id']))
    result=center.morning_update(req)
    assert not result.get('waiting_for_sync')
    item=result['received']['items'][0]
    assert item['kind']=='Shipment' and item['status']=='Reviewed'
