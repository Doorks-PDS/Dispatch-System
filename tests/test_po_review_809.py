"""Adversarial manual purchase-order reviews, with no customer or provider dependencies."""
import json
import pytest
from fastapi import HTTPException
from app.routers import pds_purchase_orders as po, pds_moses_center as center
from test_moses_center_741 import row
from test_inbox_evidence_801 import req,desktop,refresh
from test_pds_conversation_615 import ctx


def pending(ctx):
    req,job=ctx
    req.session['accounting_pin_user']=req.state.auth_user['id']
    folder=req.app.state.data_dir/'pds_purchase_orders'
    folder.mkdir(exist_ok=True)
    records=folder/'records.json'
    order=dict(id='one',po_number='PO-113',vendor='Test Supply',status='Ordered',job_id=job['id'],date='2026-12-01')
    records.write_text(json.dumps([order]))
    case=row(req,'delivery-notice',subject='Shipping confirmation',body='Tracking #SKU999944444')
    return req,order,case,records


def link(req,case,**kw):
    return center.record_tracking(req,case['id'],center.TrackingReview(
        version=case['version'],order_id='one',tracking='SKU999944444',**kw))


@pytest.mark.parametrize('wrong',[
    dict(status='Cancelled'),dict(status='VOID'),dict(status='Archived'),dict(status='Closed'),dict(platform='sdc'),dict(desktop_order_missing=True),
])
def test_unavailable_order_never_gains_tracking(ctx,wrong):
    req,order,case,records=pending(ctx)
    before=json.dumps([{**order,**wrong}])
    records.write_text(before)
    with pytest.raises(HTTPException) as exc:
        link(req,case)
    assert exc.value.status_code==409 and records.read_text()==before


def test_other_order_with_same_tracking_requires_review(ctx):
    req,order,case,records=pending(ctx)
    records.write_text(json.dumps([order,dict(order,id='another',po_number='PO-114',tracking_number='sku-9999 44444')]))
    with pytest.raises(HTTPException,match='tracking'):
        link(req,case)
    assert not json.loads(records.read_text())[0].get('tracking_number')


def test_manual_selection_cannot_target_changed_order_or_unrelated_account(ctx):
    req,order,case,records=pending(ctx)
    def candidates():
        return po.list_orders(req,payables=True,case_link=True)['items']
    found,=candidates()
    assert found['link_review']['job_number']==ctx[1]['job_number']
    assert 'link_review' not in po.list_orders(req)['items'][0]
    records.write_text(json.dumps([dict(order,vendor='Different supplier')]))
    with pytest.raises(HTTPException,match='changed'):
        link(req,case,order_version=found['link_review']['version'])
    assert not json.loads(records.read_text())[0].get('tracking_number')
    req.session.pop('accounting_pin_user')
    with pytest.raises(HTTPException) as denied:
        candidates()
    assert denied.value.status_code==403


def test_manual_link_for_desktop_only_order_uses_the_existing_snapshot(req,desktop):
    req.session['accounting_pin_user']=req.state.auth_user['id']
    refresh(req)
    case=row(req,'desktop-notice',subject='Shipping confirmation',body='Tracking #SKU999944444')
    chosen,=po.list_orders(req,payables=True,case_link=True)['items']
    assert chosen['id'].startswith('qbpo-') and not chosen['link_review']['blocked']
    saved=center.record_tracking(req,case['id'],center.TrackingReview(
        version=case['version'],order_id=chosen['id'],tracking='SKU999944444',order_version=chosen['link_review']['version']))
    assert saved['order_id']==chosen['id'] and saved['po_number']=='70001'
    assert not po._paths(req,create=False)[0].exists()


def test_duplicate_identifier_is_not_a_safe_fallback(ctx):
    req,order,case,records=pending(ctx)
    records.write_text(json.dumps([order,dict(order,po_number='PO-114',vendor='Wrong supplier')]))
    options=po.list_orders(req,payables=True,case_link=True)['items']
    assert all(o['link_review']['blocked'] for o in options)
    with pytest.raises(HTTPException) as exc:
        link(req,case)
    assert exc.value.status_code==409


def test_stale_bill_link_keeps_case_pending(ctx):
    req,order,shipment,records=pending(ctx)
    bill=row(req,'vendor-invoice',subject='Supplier invoice',body='Invoice #B-9999. Bill total $65.')
    assert bill['kind']=='Supplier bill'
    chosen,=po.list_orders(req,payables=True,case_link=True)['items']
    records.write_text(json.dumps([dict(order,ship_to='New jobsite')]))
    with pytest.raises(HTTPException,match='changed'):
        center.record_bill(req,bill['id'],center.BillReview(version=bill['version'],order_id=order['id'],
            bill_number='B-9999',amount='65.00',bill_date='2026-12-12',order_version=chosen['link_review']['version']))
    saved=next(r for r in center.index(req)['items'] if r['id']==bill['id'])
    assert saved['state']=='Review' and not saved.get('bill_id')
