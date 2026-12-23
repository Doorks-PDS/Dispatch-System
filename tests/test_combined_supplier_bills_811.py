"""Consolidated vendor invoices and later card receipts in an isolated Desktop company."""
import json
from xml.etree import ElementTree as ET

import pytest
from app.routers import receipts
from test_moses_payables_809 import (
    alias, bills, books, combined, ctx, deliver, desktop, ledger, local, orders,
    purchases, refresh, refs, report, req, supplier,
)


def consolidated_bill(req, balance):
    session = {}
    bills.start(session)
    query = ET.fromstring(bills.query(session)).find('./QBXMLMsgsRq/BillQueryRq')
    assert query.findtext('IncludeLinkedTxns') == 'true'
    root = ET.fromstring(f"""<QBXML><QBXMLMsgsRs>
        <BillQueryRs requestID="{query.get('requestID')}" statusCode="0">
        <BillRet><TxnID>combined</TxnID><RefNumber>VL-402</RefNumber>
        <VendorRef><FullName>Example vendor</FullName></VendorRef>
        <TxnDate>2026-12-02</TxnDate><AmountDue>140.52</AmountDue>
        <OpenAmount>{balance}</OpenAmount>
        <LinkedTxn><TxnID>txn0</TxnID><TxnType>PurchaseOrder</TxnType></LinkedTxn>
        <LinkedTxn><TxnID>txn1</TxnID><TxnType>PurchaseOrder</TxnType></LinkedTxn>
        <LinkedTxn><TxnID>txn0</TxnID><TxnType>PurchaseOrder</TxnType></LinkedTxn>
        <LinkedTxn><TxnID>txn2</TxnID><TxnType>BillPaymentCheck</TxnType></LinkedTxn>
        </BillRet></BillQueryRs></QBXMLMsgsRs></QBXML>""")
    assert bills.consume(req, refs.profile(req), session, root) == '100'


@pytest.mark.parametrize('source', ['desktop', 'matched'])
@pytest.mark.parametrize('receipt_order', ['PO-00008', '70001', '70002'])
def test_consolidated_bill_with_payment_receipt_next_month(books, monkeypatch, source, receipt_order):
    req, scope = books
    alias(req, scope)
    refresh(req, ('70001', '70002', '70003'))
    if source == 'matched':
        body = supplier().replace('PO # 70001', '')
        assert deliver(req, monkeypatch, 'Supplier invoice', body)['bill_id']
        assert not local(req)[0].get('po_id')
    original = local(req)
    rows = orders.list_orders(req, payables=True)['items']
    by_number = {o['po_number']: o for row in rows for o in (row, row['desktop_order'])}
    order = by_number[receipt_order]
    receipt = dict(id='receipt', receipt_number='Card-1', date='2027-01-06', vendor='Example vendor',
                   authorization_status='Authorized', amount='140.52', category='Parts',
                   po_number=receipt_order, po_id=order['id'])
    path = receipts._paths(req)[1]
    path.write_text(json.dumps([receipt]))
    for balance, status in [('45.52', 'Partially paid'), ('0', 'Paid'), ('0', 'Paid')]:
        consolidated_bill(req, balance)
        bill, = combined(req)['items']
        assert bill['source'] == ('both' if source == 'matched' else 'quickbooks')
        assert bill['payment_status'] == status and bill['balance'] == balance
        assert not bill.get('po_number') and not bill.get('po_id')
        assert [link['po_number'] for link in bill['po_aliases']] == ['70001', 'PO-00008', '70002']
        assert purchases(req) == [14052]
        flag, = report(req)['flags']
        assert flag['reference'] == 'Card-1' and 'duplicate' in flag['reason'].lower()
    assert local(req) == original
    assert path.read_text() == json.dumps([receipt])
    assert not ledger.load(ledger.path(req, 'pds', 'payments'))


@pytest.mark.parametrize('change', [dict(order='70003'), dict(vendor='Other supplier'), dict(amount='140.53')])
def test_consolidated_bill_preserves_distinct_purchases(books, change):
    req, _ = books
    refresh(req, ('70001', '70002', '70003'))
    consolidated_bill(req, '0')
    rows = orders.list_orders(req, payables=True)['items']
    order = next(o for o in rows if o['po_number'] == change.get('order', '70002'))
    receipt = dict(id='receipt', receipt_number='Card-2', date='2027-01-06',
                   vendor=change.get('vendor', 'Example vendor'), authorization_status='Authorized',
                   amount=change.get('amount', '140.52'), category='Parts',
                   po_number=order['po_number'], po_id=order['id'])
    receipts._paths(req)[1].write_text(json.dumps([receipt]))
    assert sorted(purchases(req)) == [14052, 14053 if 'amount' in change else 14052]
    assert not report(req)['flags']


@pytest.mark.parametrize('txn,count', [('txn1', 1), ('txn2', 2)])
def test_reused_po_number_needs_exact_order_identity(books, txn, count):
    req, _ = books
    refresh(req, ('70001', '70002', '70002'))
    consolidated_bill(req, '0')
    rows = orders.list_orders(req, payables=True)['items']
    order = next(o for o in rows if o['desktop_order']['txn'] == txn)
    receipt = dict(id='receipt', receipt_number='Card-3', date='2027-01-06', vendor='Example vendor',
                   authorization_status='Authorized', amount='140.52', category='Parts',
                   po_number=order['po_number'], po_id=order['id'])
    receipts._paths(req)[1].write_text(json.dumps([receipt]))
    assert purchases(req) == [14052] * count
    assert len(report(req)['flags']) == 2 - count


def test_consolidated_bill_never_reassigns_single_order_from_moses(books, monkeypatch):
    req, _ = books
    refresh(req, ('70001', '70002'))
    assert deliver(req, monkeypatch, 'Supplier invoice', supplier())['bill_id']
    original = local(req)
    consolidated_bill(req, '0')
    view = combined(req)
    assert not view['items'] and len(view['review']) == 1
    assert local(req) == original and not purchases(req)
