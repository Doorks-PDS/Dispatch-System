"""Read supplier bill balances from the verified QuickBooks company."""
from contextlib import closing
from decimal import Decimal, InvalidOperation
import json
import sqlite3
from uuid import uuid4
from xml.etree import ElementTree as ET

from app.services import pds_native_receivables as ar, pds_desktop_directory as directory, pds_qbxml


def start(session):
    session.update(stage="bill_ready", bill_run=uuid4().hex, bill_page=1, bill_cursor="")


def query(session):
    root = ET.Element("QBXML")
    msgs = ET.SubElement(root, "QBXMLMsgsRq", onError="stopOnError")
    cursor = session["bill_cursor"]
    rq = ET.SubElement(msgs, "BillQueryRq", requestID=f'bill-{session["bill_page"]}',
                       iterator="Continue" if cursor else "Start")
    if cursor:
        rq.set("iteratorID", cursor)
    ET.SubElement(rq, "MaxReturned").text = "40"
    if not cursor:
        ET.SubElement(ET.SubElement(rq, "ModifiedDateRangeFilter"), "FromModifiedDate").text = ar.START.isoformat()+"T00:00:00"
    ET.SubElement(rq, "IncludeLinkedTxns").text = "true"
    for field in ("TxnID","RefNumber","TxnDate","DueDate","VendorRef","TermsRef","Memo","AmountDue","IsPaid","OpenAmount","LinkedTxn"):
        ET.SubElement(rq, "IncludeRetElement").text = field
    session["stage"] = "bill_requested"
    return pds_qbxml.serialize(root)


def location(request):
    return ar.location(request).with_name("pds_desktop_supplier_bills.sqlite3")


def consume(request,record,session,root):
    rs=root.find("./QBXMLMsgsRs/BillQueryRs")
    if rs is None or rs.get("requestID")!=f'bill-{session["bill_page"]}' or rs.get("statusCode") not in ("0","1"):
        raise ValueError("Invalid bill response")
    rows=[]
    for bill in rs.findall("BillRet"):
        txn=bill.findtext("TxnID")
        amount=Decimal(bill.findtext("AmountDue") or "")
        raw=bill.findtext("OpenAmount")
        balance=Decimal(raw) if raw else Decimal(0) if bill.findtext("IsPaid")=="true" else None
        if not txn or not amount.is_finite() or (balance is not None and not balance.is_finite()):
            raise ValueError("Invalid bill balance")
        status=("Balance unavailable" if balance is None else "Paid" if balance==0 else
                "Partially paid" if 0<balance<amount else "Unpaid")
        rows.append(dict(txn=txn,bill_number=bill.findtext("RefNumber") or "",supplier=bill.findtext("VendorRef/FullName") or "",
                         terms=bill.findtext("TermsRef/FullName") or "",memo=bill.findtext("Memo") or "",
                         bill_date=bill.findtext("TxnDate") or "",due_date=bill.findtext("DueDate") or "",amount=str(amount),
                         balance=str(balance) if balance is not None else None,payment_status=status,
                         orders=[link.findtext("TxnID") for link in bill.findall("LinkedTxn") if link.findtext("TxnType")=="PurchaseOrder" and link.findtext("TxnID")]))
    remaining=int(rs.get("iteratorRemainingCount","0"))
    cursor=rs.get("iteratorID","")
    if remaining<0 or remaining and not (cursor and rows):
        raise ValueError("Invalid bill iterator")
    ar.store_page(location(request),directory.company_scope(record),session["bill_run"],session["bill_page"],rows,remaining)
    if remaining:
        session.update(stage="bill_ready",bill_cursor=cursor,bill_page=session["bill_page"]+1)
        return "99"
    session["stage"]="verified"
    return "100"


def same_bill(local, remote):
    for field in ("supplier", "bill_number"):
        left = str(local.get(field) or "").strip().casefold()
        if not left or left != str(remote.get(field) or "").strip().casefold():
            return False
    try:
        return local.get("status") != "Voided" and Decimal(str(local["amount"])) == Decimal(str(remote["amount"]))
    except (InvalidOperation, KeyError):
        return False


def link(request, record, scope, local, txn):
    if not record or scope != directory.company_scope(record) or not location(request).is_file():
        raise ValueError("QuickBooks company changed. Reopen Payables.")
    with closing(sqlite3.connect(location(request))) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT i.data FROM invoices i JOIN active a USING(scope,run) "
                         "WHERE i.scope=? AND i.txn=?", (scope, txn)).fetchone()
        if not row or not same_bill(local, json.loads(row[0])):
            raise ValueError("Supplier, bill number and amount must match the current QuickBooks bill.")
        db.execute("CREATE TABLE IF NOT EXISTS bill_links(scope TEXT, local TEXT, txn TEXT, "
                   "PRIMARY KEY(scope,local), UNIQUE(scope,txn))")
        try:
            db.execute("INSERT INTO bill_links VALUES(?,?,?) ON CONFLICT(scope,local) DO NOTHING",
                       (scope, local["id"], txn))
        except sqlite3.IntegrityError as exc:
            raise ValueError("This QuickBooks bill is already linked.") from exc
        if db.execute("SELECT txn FROM bill_links WHERE scope=? AND local=?", (scope,local["id"])).fetchone() != (txn,):
            raise ValueError("This Doorks bill is already linked.")


def snapshot(request,record):
    if not record or not location(request).is_file():
        return {"synced":None,"items":[]}
    scope=directory.company_scope(record)
    with closing(sqlite3.connect(location(request))) as db:
        db.execute("BEGIN")
        active=db.execute("SELECT run,synced FROM active WHERE scope=?",(scope,)).fetchone()
        if not active:
            return {"synced":None,"items":[]}
        links = {}
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='bill_links'").fetchone():
            links = dict(db.execute("SELECT txn,local FROM bill_links WHERE scope=?", (scope,)))
        rows=db.execute("SELECT txn,data FROM invoices WHERE scope=? AND run=?",(scope,active[0]))
        items = [dict(json.loads(raw), local_id=links.get(txn)) for txn, raw in rows]
        return {"scope":scope,"synced":active[1],"items":sorted(items,key=lambda r:r["bill_date"],reverse=True)}


def combined(request, record, local_rows, *, remote=None):
    """A read-only, one-bill-per-invoice view. An ambiguous pair is never two payables."""
    from collections import defaultdict
    from app.services import pds_native_purchase_orders, pds_desktop_references, pds_quickbooks_numbering
    from app.services.sdc_paid_receipts import merchant_key
    remote = snapshot(request, record) if remote is None else remote
    scope = remote.get('scope')
    grouped = defaultdict(lambda: ([], []))
    local_index = {r['id']: r for r in local_rows}
    by_local = {r['local_id']: r for r in remote['items'] if r.get('local_id')}
    known = {}
    po_txns = {}
    if scope and record and location(request).is_file():
        with closing(sqlite3.connect(location(request))) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='bill_links'").fetchone():
                known = dict(db.execute("SELECT local,txn FROM bill_links WHERE scope=?", (scope,)))
        for order in pds_native_purchase_orders.snapshot(request, record):
            po_txns[order['id']] = order['txn']
        if any(r.get('po_number') for r in local_rows):
            po_txns.update({key:r['txn'] for key,r in pds_desktop_references.receipts(request,record).items()})
            po_txns.update({k:r.get('quickbooks_record_id') for k,r in pds_quickbooks_numbering._references(request).items()
                            if r.get('quickbooks_company_id')==scope})
    for side, rows in enumerate((local_rows, remote['items'])):
        for row in rows:
            supplier = merchant_key(row.get('supplier'))
            number = str(row.get('bill_number') or '').strip().casefold()
            # Blank numbers are not a shared identity.
            key = (supplier, number) if supplier and number else (side, row['txn' if side else 'id'])
            grouped[key][side].append(row)
    items, review = [], []
    for local, desktop in grouped.values():
        first = (local or desktop)[0]
        def hold(reason):
            review.append(dict(supplier=first.get('supplier',''), bill_number=first.get('bill_number',''),
                               bill_date=first.get('bill_date',''), reason=reason,
                               local_ids=[r['id'] for r in local], txns=[r['txn'] for r in desktop]))
        if len(local)>1 or len(desktop)>1:
            hold('Multiple bills have the same supplier and reference.')
            continue
        if local and local[0].get('status')=='Voided':
            if desktop:
                hold('A voided Doorks bill still appears in QuickBooks.')
            continue
        if local and (local[0]['id'] in known or local[0]['id'] in by_local) and (
                not desktop or desktop[0].get('local_id')!=local[0]['id']):
            hold('The linked QuickBooks bill is missing or changed.')
            continue
        if not desktop:
            items.append(dict(first,source='doorks'))
            continue
        bill = desktop[0]
        if bill.get('local_id') and (not local or local_index.get(bill['local_id'])!=first):
            hold('The linked Doorks bill is missing or changed.')
            continue
        if not local:
            items.append(dict(bill,source='quickbooks',desktop_bill=bill))
            continue
        exact = same_bill(first,bill) and (bill.get('local_id') or
                    first.get('bill_date') and first['bill_date']==bill.get('bill_date'))
        txn = po_txns.get(first.get('po_id')) or po_txns.get('supplier_po:'+str(first.get('po_number') or ''))
        if not exact or (txn and bill.get('orders') and set(bill['orders'])!={txn}):
            hold('Compare supplier, bill date, amount and PO in both systems.')
            continue
        if Decimal(str(first.get('paid_amount') or '0')) and (bill.get('balance') is None or
                Decimal(str(first['balance']))!=Decimal(str(bill['balance']))):
            hold('The payment records disagree. Check the open balance.')
            continue
        items.append(dict(first,source='both',desktop_bill=bill,balance=bill.get('balance'),
                          payment_status=bill['payment_status'],
                          paid_amount=str(Decimal(str(bill['amount']))-Decimal(str(bill['balance'])))
                          if bill.get('balance') is not None else None))
    items.sort(key=lambda r:r.get('bill_date') or '', reverse=True)
    return dict(items=items,review=review,synced=remote.get('synced'),scope=scope)
