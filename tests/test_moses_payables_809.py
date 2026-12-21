"""Exercise fictional supplier messages through the actual Payables and period reporting views."""
import json

import pytest
from fastapi import HTTPException

from app.routers import receipts
from app.services import pds_period_activity
from test_supplier_flow_803 import (
    ctx, req, desktop, deliver, supplier, refresh, sync, local, numbers, numbering,
    refs, bills, orders, ledger,
)


@pytest.fixture
def books(req,desktop):
    req.session['accounting_pin_user']=req.state.auth_user['id']
    return req,desktop


def report(req):
    return pds_period_activity.report(req,'2026-12-01','2027-01-31')


def purchases(req):
    return [e['amount'] for e in report(req)['entries'] if e['metric']=='purchases']


def combined(req):
    return ledger.desktop_supplier_bills(req)['combined']


def alias(req,scope):
    order=dict(id='pds-1',po_number='PO-00008',vendor='Example vendor',status='Ordered',
               supplier_id='supp',work_order_number='JOB-012',received_status='Not received')
    orders._write(orders._paths(req)[0],[order])
    numbering._store_verified_reference(req,kind='supplier_po',doorks_number=order['po_number'],company_id=scope,
        quickbooks_id='txn0',quickbooks_number='70001',checked_against_provider=True,
        source_details=dict(source_hash=numbers.source_hash('supplier_po',order)))
    return order


@pytest.mark.parametrize('mirror', [False,True])
def test_delivery_is_not_a_receipt_bill_or_payment(books,monkeypatch,mirror):
    req,scope=books
    if mirror:
        alias(req,scope)
    refresh(req)
    acknowledgement=deliver(req,monkeypatch,'Order confirmation PO #70001','We have received your order.')
    shipping=deliver(req,monkeypatch,'Shipping confirmation PO #70001','FedEx tracking #220000123123')
    po,=orders.list_orders(req,payables=True)['items']
    assert po['id']==acknowledgement['order_id']==shipping['order_id']
    assert [u['kind'] for u in po['shipping_updates']]==['Shipment','Order confirmation']
    assert po['desktop_order']['status']=='On order'
    if mirror:
        assert po['received_status']=='Not received'
    assert not combined(req)['items'] and not report(req)['entries']


@pytest.mark.parametrize('received,paid',[(True,False),(False,True),(True,True)])
def test_late_desktop_bill_after_duplicate_moses_mail(books,monkeypatch,received,paid):
    req,scope=books
    refresh(req,closed=received)
    first=deliver(req,monkeypatch,'Supplier invoice',supplier())
    copy=deliver(req,monkeypatch,'Supplier invoice',supplier())
    assert first['bill_id']==copy['bill_id']==local(req)[0]['id']
    assert combined(req)['items'][0]['payment_status']=='Unpaid'
    sync(req,scope,balance='0' if paid else '140.52',payment_status='Paid' if paid else 'Unpaid')
    bill,=combined(req)['items']
    assert bill['source']=='both' and bill['payment_status']==('Paid' if paid else 'Unpaid')
    order,=orders.list_orders(req,payables=True)['items']
    assert (order['desktop_order']['status']=='Received')==received
    assert len(local(req))==1 and not ledger.load(ledger.path(req,'pds','payments'))
    assert purchases(req)==[14052]


@pytest.mark.parametrize('source',['Desktop','Doorks','verified alias'])
def test_bill_and_later_authorized_receipt_same_order_are_one_purchase(books,monkeypatch,source):
    req,scope=books
    if source!='Desktop':
        alias(req,scope)
    refresh(req)
    if source=='verified alias':
        assert deliver(req,monkeypatch,'Supplier invoice',supplier()).get('bill_id')
    sync(req,scope)
    if source!='verified alias':
        row=deliver(req,monkeypatch,'Supplier invoice',supplier())
        assert row['bill_id'].startswith('qbbill-') and not local(req)
    (order,)=orders.list_orders(req,payables=True)['items']
    target=order['desktop_order'] if source=='verified alias' else order
    receipt=dict(id='R-1',receipt_number='receipt-a',date='2027-01-06',vendor='Example vendor',
                 authorization_status='Authorized',amount='140.52',category='Parts',
                 po_number=target['po_number'],po_id=target['id'])
    path=receipts._paths(req)[1]
    path.write_text(json.dumps([receipt]))
    assert purchases(req)==[14052]
    assert any('duplicate' in f['reason'].lower() for f in report(req)['flags'])
    assert path.read_text()==json.dumps([receipt])


def test_cross_account_guard_and_mixed_snapshot(books,monkeypatch):
    req,scope=books
    refresh(req)
    sync(req,scope)
    profile=refs.profile(req)
    wrong=dict(profile,file='other.qbw')
    supplied=bills.snapshot(req,profile)
    assert supplied['items'] and not bills.snapshot(req,wrong)['items']
    assert not bills.combined(req,wrong,[],remote=supplied)['items']
    req.session['active_platform']='sdc'
    for read in (combined,report,lambda r:orders.list_orders(r,payables=True)):
        with pytest.raises(HTTPException) as exc:
            read(req)
        assert exc.value.status_code==403


def test_local_bill_and_other_company_po_cannot_auto_merge(books,monkeypatch):
    req,scope=books
    refresh(req)
    assert deliver(req,monkeypatch,'Supplier invoice',supplier()).get('bill_id')
    sync(req,scope)
    orphan=dict(local(req)[0],po_id='qbpo-'+('0'*64))
    result=bills.combined(req,refs.profile(req),ledger.bill_balances([orphan],[]))
    assert not result['items'] and result['review']


@pytest.mark.parametrize('change',['pin','other-user','role'])
def test_accounting_data_stays_behind_office_access(books,change):
    req,scope=books
    refresh(req)
    sync(req,scope)
    if change=='pin':
        req.session.pop('accounting_pin_user')
    elif change=='other-user':
        req.session['accounting_pin_user']='another-admin'
    else:
        req.state.auth_role='tech'
    for read in (combined,report,lambda r:orders.list_orders(r,payables=True)):
        with pytest.raises(HTTPException) as exc:
            read(req)
        assert exc.value.status_code==403


@pytest.mark.parametrize('change',['hash','deleted','duplicate','cancelled'])
def test_stale_local_alias_does_not_hide_a_purchase(books,change):
    req,scope=books
    order=alias(req,scope)
    refresh(req)
    sync(req,scope)
    bill,=combined(req)['items']
    assert order['id'] in {r['po_id'] for r in bill['po_aliases']}
    edited={'hash':[dict(order,description='Revised')],'deleted':[dict(order,deleted_at='2026-12-12')],
            'cancelled':[dict(order,status='Cancelled')], 'duplicate':[order,dict(order,id='duplicate')]}[change]
    orders._write(orders._paths(req)[0],edited)
    after,=combined(req)['items']
    assert [r['po_id'] for r in after['po_aliases']]==[bill['po_id']]


def test_explicit_link_and_matching_payment_stay_separate_from_purchases(books,monkeypatch):
    req,scope=books
    refresh(req)
    incoming=deliver(req,monkeypatch,'Supplier invoice',supplier())
    sync(req,scope,payment_status='Paid',balance='0')
    ledger.link_desktop_bill(req,ledger.DesktopBillLink(scope=scope,local_id=incoming['bill_id'],txn='qb1'))
    payment=dict(direction='sent',date='2026-12-04',party='Example vendor',reference_id='VL-402',
                 payment_reference='check-43',amount='140.52')
    ledger.write(ledger.path(req,'pds','payments'),[payment])
    bill,=combined(req)['items']
    assert bill['source']=='both' and bill['payment_status']=='Paid' and float(bill['balance'])==0
    assert sorted((r['metric'],r['amount']) for r in report(req)['entries'])==[('purchases',14052),('sent',14052)]
    assert not ledger.load(ledger.path(req,'sdc','bills')) and not ledger.load(ledger.path(req,'sdc','payments'))
