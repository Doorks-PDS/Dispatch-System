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


def _purchase_links(request,record):
    """Project only verified local aliases for this company's currently visible Desktop POs."""
    from collections import Counter, defaultdict
    from app.routers import pds_purchase_orders as orders
    from app.services import pds_native_purchase_orders, pds_desktop_references, pds_quickbooks_numbering
    from app.services.pds_desktop_numbers import source_hash
    from app.services.pds_supplier_notices import billable_order

    by_id, aliases = {}, {}
    if not record:
        return by_id, aliases
    remote={row['txn']:row for row in pds_native_purchase_orders.snapshot(request,record)}
    if not remote:
        return by_id, aliases
    for txn,row in remote.items():
        by_id[row['id']]=txn
        aliases[txn]=[dict(po_id=row['id'],po_number=row['po_number'])]
    scope=directory.company_scope(record)
    references={key:ref for key,ref in pds_quickbooks_numbering._references(request).items()
                if key.startswith('supplier_po:') and ref.get('quickbooks_company_id')==scope}
    receipts=pds_desktop_references.receipts(request,record)
    if not references and not receipts:
        return by_id, aliases
    local=orders._read(orders._paths(request,create=False)[0],[])
    counts=Counter(o.get('po_number') for o in local)
    ids=Counter(o.get('id') for o in local)
    matches=defaultdict(list)
    for order in local:
        number=order.get('po_number')
        if (not number or counts[number]!=1 or not billable_order(order)
                or ids[order['id']]!=1 or order['id'] in by_id):
            continue
        key='supplier_po:'+number
        ref=references.get(key,{})
        receipt=receipts.get(key,{})
        txn=ref.get('quickbooks_record_id') or receipt.get('txn')
        if txn not in remote or (receipt and receipt.get('txn')!=txn):
            continue
        printed=ref.get('quickbooks_number') or receipt.get('reference')
        fingerprint=ref.get('source_hash') or (receipt.get('check') or {}).get('source_hash')
        if printed==remote[txn]['po_number'] and fingerprint==source_hash('supplier_po',order):
            matches[txn].append(dict(po_id=order['id'],po_number=number))
    for txn,rows in matches.items():
        if len(rows)==1:
            aliases[txn].append(rows[0])
            by_id[rows[0]['po_id']]=txn
    return by_id, aliases


def combined(request, record, local_rows, *, remote=None):
    """A read-only, one-bill-per-invoice view. An ambiguous pair is never two payables."""
    from collections import Counter, defaultdict
    from app.services.sdc_paid_receipts import merchant_key
    if not record or remote is None or remote.get('scope')!=directory.company_scope(record):
        remote = snapshot(request, record)
    scope = remote.get('scope')
    grouped = defaultdict(lambda: ([], []))
    local_index = {r['id']: r for r in local_rows}
    by_local = {r['local_id']: r for r in remote['items'] if r.get('local_id')}
    known = {}
    has_orders = any(b.get('po_id') for b in local_rows) or any(b.get('orders') for b in remote['items'])
    po_txns, aliases = _purchase_links(request,record) if has_orders else ({},{})
    if scope and record and location(request).is_file():
        with closing(sqlite3.connect(location(request))) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='bill_links'").fetchone():
                known = dict(db.execute("SELECT local,txn FROM bill_links WHERE scope=?", (scope,)))

    def printed(link):
        return str(link.get('po_number') or '').strip().casefold()

    number_counts=Counter(printed(link) for group in aliases.values() for link in group)

    def evidence(item,txns):
        # A consolidated bill can cover several orders. Keep all verified PO
        # identities for receipt review, without choosing a primary PO for it.
        links=[link for txn in txns for link in aliases.get(txn,())]
        if links:
            if len(txns)>1:
                # A reused printed number is insufficient evidence on its own.
                links=[link if number_counts[printed(link)]==1
                       else dict(link,po_number='') for link in links]
            if len(txns)==1 and not item.get('po_number') and not item.get('po_id'):
                item.update(links[0])
            item['po_aliases']=links
        return item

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
            items.append(evidence(dict(first,source='doorks'),(po_txns.get(first.get('po_id')),)))
            continue
        bill = desktop[0]
        if bill.get('local_id') and (not local or local_index.get(bill['local_id'])!=first):
            hold('The linked Doorks bill is missing or changed.')
            continue
        orders=tuple(dict.fromkeys(bill.get('orders') or []))
        order_txn=orders[0] if len(orders)==1 else None
        if not local:
            items.append(evidence(dict(bill,source='quickbooks',desktop_bill=bill),orders))
            continue
        exact = same_bill(first,bill) and (bill.get('local_id') or
                    first.get('bill_date') and first['bill_date']==bill.get('bill_date'))
        txn = po_txns.get(first.get('po_id'))
        has_po = first.get('po_id') or first.get('po_number')
        if (not exact or (has_po and orders and (not txn or txn!=order_txn))
                or (str(first.get('po_id') or '').startswith('qbpo-') and not txn)):
            hold('Compare supplier, bill date, amount and PO in both systems.')
            continue
        if Decimal(str(first.get('paid_amount') or '0')) and (bill.get('balance') is None or
                Decimal(str(first['balance']))!=Decimal(str(bill['balance']))):
            hold('The payment records disagree. Check the open balance.')
            continue
        items.append(evidence(dict(first,source='both',desktop_bill=bill,balance=bill.get('balance'),
                          payment_status=bill['payment_status'],
                          paid_amount=str(Decimal(str(bill['amount']))-Decimal(str(bill['balance'])))
                          if bill.get('balance') is not None else None),orders or (txn,)))
    items.sort(key=lambda r:r.get('bill_date') or '', reverse=True)
    return dict(items=items,review=review,synced=remote.get('synced'),scope=scope)
