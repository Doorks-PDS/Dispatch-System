"""End-to-end inbound supplier updates. All mail and records are synthetic."""
import json

import pytest

from app.routers import pds_moses_center as center, pds_purchase_orders as orders
from app.services import pds_shipment_inbox as shipping, moses_mail_actions as actions
from app.services import moses_pds_po_sources_613 as vendors, pds_shipment_tracking as tracking
from test_inbox_evidence_801 import ctx, req, deliver, desktop, refresh, stored, numbering, numbers

ORDER = dict(id='order', po_number='PO-00127', status='Ordered', supplier_id='sample',
             vendor='Sample Hardware, Inc.', job_id='abc', received_status='Not received')
CODE = '220000123123'
PARCEL = 'FedEx tracking #'+CODE

def seed(req,*items):
    path=orders._paths(req)[0]
    orders._write(path,list(items) or [ORDER])
    return path

@pytest.mark.parametrize('subject,body,kind',[
    ('Fwd: Order confirmation PO-00127','Order number: SO876','Order confirmation'),
    ('Order received','Your purchase order has been received. PO #00127','Order confirmation'),
    ('PO #127 update','Your order has shipped. Expected delivery December 23, 2026.','Shipment'),
    ('Shipment notification','P.O. Number: PO-00127\nYour order has shipped','Shipment'),
    ('Re: Purchase Order PO-00127','Your order has shipped!','Shipment'),
    ('Shipping notification: 712488','Your PO #: PO-00127\nShipped today, tracking information to follow.','Shipment'),
    ('Thanks for your order!','Our order #1245\nP.O. #00127\nYour order is being processed.','Order confirmation'),
    ('Order #1234 has been placed','Your purchase order number is 00127.','Order confirmation'),
    ('Your order is on its way!','PO #00127. Expected delivery Dec 23.','Shipment'),
    ('PO-00127','Order confirmation. Your order has been accepted.','Order confirmation'),
    ('Sales Order #2789','Your PO #00127. We received your order.','Order confirmation'),
    ('Your order has been confirmed','P.O. #00127','Order confirmation'),
    ('Purchase Order PO-00127','We have received your purchase order.','Order confirmation'),
    ('Order confirmation PO-00127','Thank you for your order!\nVendor: Sample Hardware\nhttps://example.test/view?key=1\nPlease do not reply to this email.','Order confirmation'),
    ('Order confirmation PO-00127','Order confirmed.\nShipping method: Ground','Order confirmation'),
])
def test_reference_only_goes_to_po_without_inventing_receipts(req, monkeypatch,subject,body,kind):
    path=seed(req)
    row=deliver(req,monkeypatch,subject,body)
    assert (row['kind'],row.get('order_id'),row['state'])==(kind,'order','Approved'), row.get('auto_reason')
    assert 'PO-00127' != row.get('vendor_order_number')
    assert not row.get('tracking') and not row.get('routing_pending')
    assert orders._read(path,[])==[ORDER]
    item={'id':'abc'}
    tracking.attach_to_jobs(req,[item])
    assert item['shipments'][0]['status']==('Shipment update' if kind=='Shipment' else 'Order confirmed')
    actions.undo(req,row['id'],row['version'],'office')
    assert not stored(req,row['id']).get('order_id')

@pytest.mark.parametrize('body',[
    'PO #127\n'+PARCEL,
    'Customer PO No.: 00127\n'+PARCEL,
    'P. O. # 00127\n'+PARCEL,
    'PO #PO-00127\n'+PARCEL,
    'Purchase order number is 00127\n'+PARCEL,
    'Purchase order #127\nFedEx tracking # 2200 0012 3123',
    'P.O. #00127\nFedEx tracking ID: 220000123123\nDo not reply to this email.',
    'PO-00127\nFedEx tracking: 220000123123. Sales order no. 338877991211',
])
def test_shipping_formats(req,monkeypatch,body):
    path=seed(req)
    row=deliver(req,monkeypatch,'Shipping confirmation',body)
    assert row.get('order_id')=='order',row.get('auto_reason')
    order=orders._read(path,[])[0]
    assert order['tracking_number']==CODE and order['received_status']=='Not received'
    assert set(order['shipment_notices'])=={CODE}

@pytest.mark.parametrize('detail',[
    'PO-00127 and PO-00299','PO-00127, 299','PO #00127 or 00128','PO-00127/299',
    'PO-00127\nSupplier: Different Hardware','PO-00127\nVendor: Someone Else',
    'PO-00127\nP.O. no: A-004','PO-00127\nPlease do not ship.',
    'PO-00127\nPut this on hold','PO-00127\nDo not link this.',
    'PO-00127\nPlease confirm the revised amount.','PO-00127\nWill this arrive Friday?',
    'PO-00127\nTracking #885555552222','PO-00127\nThis shipment has been canceled.',
    'PO-00127A','PO-00127-7','Order number: 00127','PO-00127\nPackage not shipped',
])
def test_no_false_matching(req,monkeypatch,detail):
    path=seed(req)
    row=deliver(req,monkeypatch,'Shipment update',detail+'\n'+PARCEL)
    assert row['state']=='Review' and not row.get('order_id'),detail
    assert orders._read(path,[])==[ORDER]

@pytest.mark.parametrize('other',[
    dict(ORDER,id='other',po_number='PO-127'), dict(ORDER,id='other'),
    dict(ORDER,id='other',po_number='PO-00128',tracking_number=CODE),
    dict(ORDER,po_number='PO-00129')])
def test_ambiguous_local_identity(req,monkeypatch,other):
    path=seed(req,ORDER,other)
    row=deliver(req,monkeypatch,'Shipment update PO-00127',PARCEL)
    assert row['state']=='Review' and orders._read(path,[])==[ORDER,other]

def test_collision_across_local_and_desktop(req,desktop,monkeypatch):
    path=seed(req)
    refresh(req,('00127',))
    row=deliver(req,monkeypatch,'Shipment update PO-00127',PARCEL)
    assert row['state']=='Review' and orders._read(path,[])==[ORDER]

def test_late_order_and_undo(req,monkeypatch):
    row=deliver(req,monkeypatch,'Shipment update PO-00127',PARCEL)
    assert center.read_case(req,row)['shipment_review']['status']=='missing'
    assert not row.get('order_id')
    path=seed(req)
    shipping.recheck(req)
    after=stored(req,row['id'])
    assert after['order_id']=='order' and orders._read(path,[])[0]['tracking_number']==CODE
    shipping.recheck(req)
    assert stored(req,row['id'])==after
    actions.undo(req,row['id'],after['version'],'office')
    shipping.recheck(req)
    assert orders._read(path,[])==[ORDER] and not stored(req,row['id'])['order_id']

def test_supplier_order_alone_requires_prior_verified_link(req,monkeypatch):
    path=seed(req)
    monkeypatch.setattr(vendors,'_suppliers',lambda _: [
        dict(id='sample',name='Sample Hardware',email='sales@supply.test',contact_emails='dispatch@supply.test'),
        dict(id='other',name='Other Hardware',email='news@other.test')])
    subject='Sales order #SO877 shipped'
    assert not deliver(req,monkeypatch,subject,PARCEL,'dispatch@supply.test').get('order_id')
    row=deliver(req,monkeypatch,'Order confirmation','Your order is confirmed. Sales order #SO877. PO-00127','sales@supply.test')
    assert row.get('order_id')=='order' and row.get('vendor_order_number')=='SO877'
    assert not deliver(req,monkeypatch,subject,PARCEL,'news@other.test').get('order_id')
    assert deliver(req,monkeypatch,subject,PARCEL,'dispatch@supply.test').get('order_id')=='order'
    assert orders._read(path,[])[0]['tracking_number']==CODE

@pytest.mark.parametrize('detail',[
    'Please call me about the order.',
    'Stop this order immediately',
    'I have a question about delivery.',
    'Do not proceed',
    'Can you move this to next week',
    'The order has not been confirmed',
    'This was sent in error.',
    'Our order #1234 and sales order #7894 are both active.',
    'Sales order #8823, 8824',
    'Our order #3317 is not yet ready',
])
def test_ack_subject_never_hides_exceptions(req,monkeypatch,detail):
    path=seed(req)
    row=deliver(req,monkeypatch,'Re: Order confirmation PO-00127',detail)
    assert row['state']=='Review' and not row.get('order_id')
    assert orders._read(path,[])==[ORDER]

@pytest.mark.parametrize('explicit,should_link',[
    ('',True), (PARCEL,True), ('FedEx tracking #772211339911',False)])
def test_parcel_link_must_agree_with_body(req,monkeypatch,explicit,should_link):
    path=seed(req)
    row=deliver(req,monkeypatch,'Shipment notification PO-00127',
                explicit+'\nFedEx https://www.fedex.com/fedextrack/?trknbr='+CODE)
    assert bool(row.get('order_id'))==should_link
    assert orders._read(path,[])[0].get('tracking_number')==(CODE if should_link else None)

def test_approved_desktop_tracking_number_reused_without_po(req,desktop,monkeypatch):
    refresh(req)
    row=deliver(req,monkeypatch,'Shipping confirmation PO #70001',PARCEL)
    assert row.get('order_id','').startswith('qbpo-')
    with center.database(req) as db:
        db.execute('UPDATE cases SET data=? WHERE id=?',(json.dumps({**row,'received_at':'2026-01-01T05:00:00Z'}),row['id']))
    known=deliver(req,monkeypatch,'Package delivered',PARCEL,'notify@fedex.com')
    assert known.get('order_id')==row['order_id'] and known['state']=='Approved'
    assert not orders._paths(req,create=False)[0].is_file()

def test_two_printed_numbers_same_verified_order(req,desktop,monkeypatch):
    path=seed(req)
    numbering._store_verified_reference(req,kind='supplier_po',doorks_number=ORDER['po_number'],company_id=desktop,
        quickbooks_id='txn0',quickbooks_number='70001',checked_against_provider=True,
        source_details=dict(source_hash=numbers.source_hash('supplier_po',ORDER)))
    refresh(req)
    row=deliver(req,monkeypatch,'Shipment notice PO-00127','QuickBooks PO #70001\n'+PARCEL)
    assert row.get('order_id')=='order'
    assert orders._read(path,[])[0]['tracking_number']==CODE

@pytest.mark.parametrize('change',[
    {'owner':'someone'}, {'state':'Dismissed'}, {'history':[{'action':'Ask supplier'}]},
    {'inbox_folder':'Reviewed'}, {'waiting_company':'different'}, {'created':'2024-01-01T00:00:00Z'},
    {'intake_reviewed':True}, {'job_id':'other'}, {'reply_id':'r-1'}, {'mail_trust':''},
])
def test_retry_respects_decisions_and_expiry(req,monkeypatch,change):
    row=deliver(req,monkeypatch,'Shipment update PO-00127',PARCEL)
    original={**row,**change}
    with center.database(req) as db:
        db.execute('UPDATE cases SET data=? WHERE id=?',(json.dumps(original),row['id']))
    path=seed(req)
    shipping.recheck(req)
    assert stored(req,row['id'])==original and orders._read(path,[])==[ORDER]

@pytest.mark.parametrize('detail,auth',[
    ('Can you change the shipping address?', 'pass'),
    ('', 'fail'),
])
def test_do_not_promise_auto_sync_when_help_is_needed(req,desktop,monkeypatch,detail,auth):
    row=deliver(req,monkeypatch,'Shipment update PO-00127',PARCEL+'\n'+detail,auth=auth)
    assert not row.get('waiting_company')
    view=center.read_case(req,row)
    assert view['shipment_review']['status']=='review'
