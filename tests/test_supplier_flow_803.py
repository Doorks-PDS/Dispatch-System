"""Exercise verified inbound mail and complete Desktop snapshots using fictional suppliers."""
from uuid import uuid4
import json

import pytest

from app.services import pds_native_supplier_bills as bills, pds_native_receivables as native
from app.services import pds_desktop_references as refs
from app.routers import accounting_ledger as ledger
from test_inbox_evidence_801 import (center, orders, ctx, req, desktop, deliver, stored, refresh, numbers, numbering)
from test_sdc_atlas_inbox_772 import BILL


def supplier(number='70001'):
    return BILL.replace('PO-201',number).replace('Valley Lumber','Example vendor')


def local(req):
    return ledger.load(ledger.path(req,'pds','bills'))


@pytest.mark.parametrize('subject,text,kind',[
    ('Order confirmation PO #70001','We have received your order.','Order confirmation'),
    ('Will call PO #70001','Your order is ready for pickup.','Will-call pickup'),
    ('Supplier invoice',supplier(),'Supplier bill')])
def test_late_desktop_order(req,desktop,monkeypatch,subject,text,kind):
    row=deliver(req,monkeypatch,subject,text)
    assert row['kind']==kind and row.get('waiting_company')==desktop,row
    assert not local(req)
    refresh(req)
    linked=stored(req,row['id'])
    assert linked['state']=='Approved' and not linked.get('waiting_company'),linked
    if kind=='Supplier bill':
        assert len(local(req))==1 and local(req)[0]['po_id'].startswith('qbpo-')
        assert local(req)[0]['po_number']=='70001'
    else:
        assert linked['auto_notice'] and linked['order_id'].startswith('qbpo-')
    assert not orders._paths(req,create=False)[0].exists()


def test_old_order_lookup_does_not_override_office(req,desktop,monkeypatch):
    row=deliver(req,monkeypatch,'Supplier invoice',supplier())
    with center.database(req) as db:
        row['owner']='Office'
        db.execute('UPDATE cases SET data=? WHERE id=?',(json.dumps(row),row['id']))
    refresh(req)
    assert stored(req,row['id'])['state']=='Review'
    assert not local(req)


@pytest.mark.parametrize('issue',['different supplier','duplicate number','question','dispute','paid','multiple'])
def test_supplier_review(req,desktop,monkeypatch,issue):
    refresh(req,('70001','70001') if issue=='duplicate number' else ('70001',))
    text=supplier()
    if issue=='different supplier':text=text.replace('Example vendor','Other vendor')
    elif issue=='question':text+='\nPlease confirm the quantity.'
    elif issue=='dispute':text+='\nDisputed invoice'
    elif issue=='paid':text+='\nPaid in full'
    elif issue=='multiple':text+='\nPO #70002'
    row=deliver(req,monkeypatch,'Supplier invoice',text)
    assert row['state']=='Review' and not local(req),row


def test_bill_after_full_receipt(req,desktop,monkeypatch):
    refresh(req,closed=True)
    row=deliver(req,monkeypatch,'Supplier invoice',supplier())
    assert row.get('auto_filing',{}).get('created'),row
    copy=deliver(req,monkeypatch,'Supplier invoice',supplier())
    assert not copy['auto_filing']['created']
    assert len(local(req))==1
    assert not ledger.load(ledger.path(req,'pds','payments'))


def test_bill_uses_local_order_id_for_verified_alias(req,desktop,monkeypatch):
    order=dict(id='order',po_number='PO-00008',vendor='Example vendor',status='Ordered',supplier_id='supp')
    orders._write(orders._paths(req)[0],[order])
    refresh(req)
    numbering._store_verified_reference(req,kind='supplier_po',doorks_number=order['po_number'],company_id=desktop,
        quickbooks_id='txn0',quickbooks_number='70001',checked_against_provider=True,
        source_details=dict(source_hash=numbers.source_hash('supplier_po',order)))
    row=deliver(req,monkeypatch,'Supplier invoice',supplier())
    assert row['state']=='Approved',row
    saved,=local(req)
    assert saved['po_id']=='order' and saved['po_number']=='PO-00008'


def test_forwarded_service_bill_without_po(req,monkeypatch):
    req.session['active_platform']='pds'
    text=BILL.replace('PO # PO-201','')
    assert not deliver(req,monkeypatch,'Supplier invoice',text,auth='fail').get('auto_filing')
    assert not deliver(req,monkeypatch,'Supplier invoice',text+'\nPO # unreadable').get('auto_filing')
    assert not local(req)
    row=deliver(req,monkeypatch,'Supplier invoice',text)
    assert row['state']=='Approved',row
    assert len(local(req))==1 and not local(req)[0].get('po_id')


def sync(req,scope,**changes):
    remote=dict(txn='qb1',bill_number='VL-402',supplier='Example vendor',bill_date='2026-12-02',
                amount='140.52',balance='27.25',payment_status='Partially paid',orders=['txn0'])
    native.store_page(bills.location(req),scope,uuid4().hex,1,[{**remote,**changes}],0)


def test_already_in_desktop_bill_attaches_evidence_only(req,desktop,monkeypatch):
    refresh(req)
    sync(req,desktop)
    row=deliver(req,monkeypatch,'Supplier invoice',supplier())
    assert row['auto_filing']['created'] is False and row['bill_id'].startswith('qbbill-'),row
    assert not local(req)


@pytest.mark.parametrize('issue',['','date','amount','po','payment'])
def test_bills_count_once_after_late_sync(req,desktop,monkeypatch,issue):
    refresh(req)
    incoming=deliver(req,monkeypatch,'Supplier invoice',supplier())
    assert incoming['state']=='Approved',incoming
    changes={'date':dict(bill_date='2026-12-03'),'amount':dict(amount='100.52'),'po':dict(orders=['other'])}
    sync(req,desktop,**changes.get(issue,{}))
    payment=dict(direction='sent',reference_id='VL-402',party='Example vendor',amount='10')
    rows=ledger.bill_balances(local(req),[payment] if issue=='payment' else [])
    view=bills.combined(req,refs.company_profile(req),rows)
    if issue:
        assert not view['items'] and len(view['review'])==1
    else:
        merged,=view['items']
        assert not view['review'] and merged['source']=='both' and merged['balance']=='27.25'
        assert merged['paid_amount']=='113.27'
        assert rows[0]['balance']=='140.52'


def test_conflicting_vendor_notice_stays_in_review(req, desktop, monkeypatch):
    refresh(req)
    row=deliver(req,monkeypatch,'Order confirmation PO #70001','Vendor: Someone else\nWe have received your order.')
    assert row['state']=='Review' and not row.get('order_id')
