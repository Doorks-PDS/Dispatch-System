import json
import pytest
from fastapi import HTTPException
from app.routers import pds_moses_center as center
from app.services import pds_receipt_register, pds_proposal_scope
from test_moses_office_662 import ctx, desk


def test_updated_work_order_attaches_to_existing_job(desk):
    req,_=desk
    job=req.app.state.calendar_store.create_job(dict(customer='Example Site',address='42 Sample Way',status='Scheduled',date='2026-12-10',office_notes='Customer work order WO-2345'))
    source=center.Input(subject='Updated work order WO-2345',body='Already approved. Updated building access instructions.',sender='operations@example.test')
    ident=center.store(req,source,'qa-work-update')
    with center.database(req) as db:
        row=json.loads(db.execute('SELECT data FROM cases WHERE id=?',(ident,)).fetchone()[0])
        row.update(kind='Work order correspondence',routing_pending=False,customer='Example Site',work_order_reference='WO-2345',scope='Use the north loading entrance.')
        db.execute('UPDATE cases SET data=? WHERE id=?',(json.dumps(row),ident))
    before=len(req.app.state.calendar_store.list_jobs())
    for selected in ['', 'different-id']:
        with pytest.raises(HTTPException):
            center.review(req,ident,center.Decision(**row,action='Approve job',link_work_job_id=selected))
    saved=center.review(req,ident,center.Decision(**row,action='Approve job',link_work_job_id=job['id']))
    assert saved['job_id']==job['id'] and saved['state']=='Approved'
    updated=req.app.state.calendar_store.get_job(job['id'])
    assert updated['status']=='Scheduled' and updated['work_order_cases']==[ident]
    assert 'Use the north loading entrance.' in updated['office_notes']
    assert len(req.app.state.calendar_store.list_jobs())==before


def test_packing_slip_with_secondary_tracking_and_conflicts(desk):
    req,_=desk
    job=req.app.state.calendar_store.create_job(dict(customer='Warehouse',address='15 Park Way',status='Parts on Order',date='2026-12-12'))
    orders=[dict(id='po1',po_number='PO-12',job_id=job['id'],tracking_number='PRI111',shipment_notices={'ALT222':{}}),
            dict(id='po2',po_number='PO-25',tracking_number='OTHER333')]
    folder=req.app.state.data_dir/'pds_purchase_orders'
    folder.mkdir(exist_ok=True)
    path=folder/'records.json'
    path.write_text(json.dumps(orders))
    def match(**fields):
        slip={'document_type':'Packing Slip','tracking_number':'ALT222',**fields}
        pds_receipt_register.link_order(req,slip)
        return slip
    assert match()['job_id']==job['id']
    assert match(tracking_number='PRI111')['po_number']=='PO-12'
    assert 'po_id' not in match(po_number='PO-25')
    assert 'po_id' not in match(customer='Another Warehouse')
    assert 'po_id' not in match(document_type='Receipt')
    orders[1]['tracking_number']='ALT222'
    path.write_text(json.dumps(orders))
    assert 'po_id' not in match()


@pytest.mark.parametrize('source',[
    'Replace two overhead concealed closers.', 'Replace an overhead concealed closer provided by the customer.',
    'Replace an overhead concealed closer only if the unit cannot be repaired.',
    'Inspect the automatic door and replace the leaking operator.',
    'Service an automatic door at the east entry after hours.', 'Repair the closet in the office.',
    'Replace the overhead concealed closer with a model X450 on the patio door.',
    'Service the automatic door. Replace the rollers on the rear door.'
])
def test_specific_requests_keep_original_details(source):
    assert pds_proposal_scope.service_plan(source) is None


@pytest.mark.parametrize('subject,body,kind',[
    ('Fwd: 54321','This quote has been approved for $450. Any invoice over that amount will not be accepted. Please reply with ETA/STATUS.\nWork Order Number: 54321\nOrder tracking portal.', 'Work order correspondence'),
    ('RE: Estimate #RE99999','Please see updated work order and NTE. The parts should arrive by Wednesday. Can we schedule the install for Thursday or Friday?', 'Work order correspondence'),
    ('Shipping confirmation','Your order has shipped. Tracking number: 999888777666\nOn Monday Pat wrote:\nThis quote has been approved for $450. Work Order Number: 54321','Shipment'),
    ('Shipping confirmation','Your order has shipped. Tracking number: 999888777666.\n> This quote is approved for work order number 54321.','Shipment'),
    ('Shipping confirmation','Your order has shipped. If the quote is approved for work order number 54321, let us know.','Shipment'),
    ('Shipping confirmation','Your order has shipped. Tracking number: 999888777666. The quote is pending approval for work order number 54321.','Shipment'),
])
def test_current_customer_decision_and_carrier_notices(subject,body,kind):
    message=center.Input(subject=subject,body=body,sender='Customer <office@example.test>')
    result=center.classify(message,'')
    assert result['kind']==kind
    if 'Thursday' in body:
        assert center.inbox_reply_action({**message.model_dump(),**result})=='Review requested installation dates'


def test_correct_unreviewed_provider_approval_once(desk):
    req,_=desk
    body='This quote has been approved for $450. Work Order Number: 54321. Please reply with ETA. Visit the tracking portal.'
    ident=center.store(req,center.Input(subject='54321',body=body,sender='ops@example.test'),'legacy-work-order',auto_route=True)
    with center.database(req) as db:
        row=json.loads(db.execute('SELECT data FROM cases WHERE id=?',(ident,)).fetchone()[0])
        row.update(kind='Shipment',lane='Parts & shipping')
        db.execute('UPDATE cases SET data=? WHERE id=?',(json.dumps(row),ident))
    saved=next(row for row in center.index(req)['items'] if row['id']==ident)
    assert (saved['kind'],saved['lane'],saved['work_order_reference'])==('Work order correspondence','Reception','54321')
    assert saved['routing_pending'] and not saved['job_id']
    assert next(r for r in center.index(req)['items'] if r['id']==ident)['version']==saved['version']
