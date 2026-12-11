import json
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.routers import pds_moses_center as center
from app.services import pds_business_mail as mail
from test_pds_conversation_615 import ctx


def row(req,source='manual',**fields):
    data=dict(sender='Supplier <sales@example.test>',subject='Request',body='Need help at 18 Test Way.')
    data.update(fields)
    ident=center.store(req,center.Input(**data),source)
    return next(r for r in center.index(req)['items'] if r['id']==ident)


def decide(req,r,action,**fields):
    return center.review(req,r['id'],center.Decision(**{**r,**fields,'action':action}))


def test_review_role_rules_draft_and_duplicates(ctx):
    req,_=ctx
    req.state.auth_role='office_admin'
    req.session['active_platform']='pds'
    r=row(req)
    assert row(req)['id']==r['id']
    saved=decide(req,r,'Draft reply',note='Private instruction',sender_rule=True)
    assert 'Thanks for letting us know' in mail.load(req,saved['reply_id'])['body'] and 'Private instruction' not in mail.load(req,saved['reply_id'])['body']
    assert row(req,'second')['acceptance']
    with pytest.raises(HTTPException) as stale:decide(req,r,'Approve job')
    assert stale.value.status_code==409
    approved=decide(req,saved,'Approve job',acceptance=True)
    job=req.app.state.calendar_store.get_job(approved['job_id'])
    assert job['date']=='' and 'acceptance' in job['office_notes']
    req.state.auth_role='office'
    with pytest.raises(HTTPException) as denied:center.index(req)
    assert denied.value.status_code==403


def test_routed_delivery(ctx,monkeypatch):
    req,_=ctx
    req.state.auth_role='office_admin'
    req.session['active_platform']='pds'
    monkeypatch.setenv('PDS_INBOUND_RECEPTION','desk@example.test')
    monkeypatch.setenv('PDS_INBOUND_ACCOUNTING','ap@example.test')
    event={'type':'email.received','data':{'email_id':str(uuid4()),'to':['ap@example.test']}}
    calls=[]
    def provider(ident):
        calls.append(ident)
        return {'subject':'Supplier invoice #B123','text':'Invoice date 12/09/2026. Due 01/08/2027. Total due $55.00. PO-00123','from':'billing@example.test'}
    monkeypatch.setattr(center,'provider',provider)
    center.receive(req,event)
    center.receive(req,event)
    r=center.index(req)['items'][0]
    assert len(calls)==1 and (r['lane'],r['bill_number'],r['amount'],r['due_date'])==('Accounting','B123','55.00','2027-01-08')
    assert r['bill_date']=='2026-12-09'
    event['data']['to']=['unrelated@example.test']
    assert not center.receive(req,event)['tracked']
    path=req.app.state.data_dir/'pds_purchase_orders'
    path.mkdir(exist_ok=True)
    orders=path/'records.json'
    orders.write_text(json.dumps([dict(id='local',po_number='PO-00123',vendor='Supplier',total=50,status='Ordered')]))
    req.session['accounting_pin_user']=req.state.auth_user['id']
    assert r['routing_pending']
    routed=decide(req,r,'Approve routing')
    bill=center.BillReview(version=routed['version'],order_id='local',bill_number='B123',amount='55',due_date=r['due_date'],bill_date=r['bill_date'])
    assert center.record_bill(req,r['id'],bill)['bill_id']
    with pytest.raises(HTTPException):center.record_bill(req,r['id'],bill)
    shipment=row(req,'tracking',subject='Shipped',body='Tracking #ABC12345678 PO-00123')
    assert center.record_tracking(req,shipment['id'],center.TrackingReview(version=1,order_id='local',tracking=shipment['tracking']))['state']=='Approved'
    order=json.loads(orders.read_text())[0]
    assert order['tracking_number']=='ABC12345678' and order['status']=='Ordered'


@pytest.mark.parametrize(("subject","kind","lane"), [
    ("Attached supplier invoice #123","Supplier bill","Accounting"),
    ("When will invoice #123 be paid?","Payment inquiry","Accounting"),
    ("Repair our broken door","Service request","Reception"),
    ("Please quote a closer","Estimate request","Estimates"),
])
def test_unified_mailbox(ctx,monkeypatch,subject,kind,lane):
    req,_=ctx
    req.state.auth_role="office_admin"
    req.session["active_platform"]="pds"
    monkeypatch.setenv("PDS_INBOUND_MOSES","moses@example.test")
    monkeypatch.setattr(center,"provider",lambda ident: {"subject":subject,"from":"office@example.test"})
    event={"type":"email.received","data":{"email_id":str(uuid4()),"to":["moses@example.test"]}}
    center.receive(req,event)
    center.receive(req,event)
    rows=center.index(req)["items"]
    assert [(r["kind"],r["lane"]) for r in rows]==[(kind,lane)]
