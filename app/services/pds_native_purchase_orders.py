"""Read verified Desktop purchase orders into the Payables order list."""
import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import date
from decimal import Decimal
from pathlib import Path
from uuid import uuid4
from xml.etree import ElementTree as ET

from app.services import pds_desktop_directory as directory, pds_native_receivables as ar, pds_qbxml


def location(request):
    return Path(request.app.state.data_dir) / "pds_desktop_purchase_orders.sqlite3"


def start(session):
    session.update(stage="ap_ready", ap_run=uuid4().hex, ap_page=1, ap_cursor="")


def query(session):
    root = ET.Element("QBXML")
    messages = ET.SubElement(root, "QBXMLMsgsRq", onError="stopOnError")
    cursor = session["ap_cursor"]
    rq = ET.SubElement(messages, "PurchaseOrderQueryRq", requestID=f'ap-{session["ap_page"]}',
                       iterator="Continue" if cursor else "Start")
    if cursor:
        rq.set("iteratorID", cursor)
    ET.SubElement(rq, "MaxReturned").text = "20"
    if not cursor:
        ET.SubElement(ET.SubElement(rq, "TxnDateRangeFilter"), "FromTxnDate").text = ar.START.isoformat()
    ET.SubElement(rq, "IncludeLineItems").text = "true"
    session["stage"] = "ap_requested"
    return pds_qbxml.serialize(root)


def parse(node, scope):
    txn = node.findtext("TxnID")
    day = node.findtext("TxnDate") or ""
    if not txn or date.fromisoformat(day) < ar.START:
        raise ValueError("Invalid purchase order identity or date")
    total = Decimal(node.findtext("TotalAmount") or "")
    if not total.is_finite():
        raise ValueError("Invalid order total")
    grouped = set(node.findall("PurchaseOrderLineGroupRet/PurchaseOrderLineRet"))
    lines = []
    for line in node.iter("PurchaseOrderLineRet"):
        lines.append(dict(**({"grouped":True} if line in grouped else {}),
                          **({"closed":True} if line.findtext("IsManuallyClosed")=="true" else {}),
                          **({"unit":line.findtext("UnitOfMeasure")} if line.findtext("UnitOfMeasure") else {}),
                          item=line.findtext("ItemRef/FullName") or "", description=line.findtext("Desc") or "",
                          item_id=line.findtext("ItemRef/ListID") or "", rate=line.findtext("Rate") or "",
                          quantity=line.findtext("Quantity") or "", received=line.findtext("ReceivedQuantity") or "",
                          amount=line.findtext("Amount") or ""))
    closed = node.findtext("IsManuallyClosed") == "true"
    received = node.findtext("IsFullyReceived") == "true"
    partial = any(Decimal(line['received'] or '0') > 0 for line in lines)
    ident = hashlib.sha256((scope+'|'+txn).encode()).hexdigest()
    return dict(id="qbpo-"+ident, txn=txn, po_number=node.findtext("RefNumber") or "",
                vendor_id=node.findtext("VendorRef/ListID") or "",
                supplier=node.findtext("VendorRef/FullName") or "", po_date=day, total=str(total),
                status="Closed" if closed else "Received" if received else "Partially received" if partial else "On order",
                memo=node.findtext("Memo") or "", ship_to=", ".join(child.text for child in node.findall("ShipAddress/*") if child.text and child.tag != "Note"),
                expected_date=node.findtext("ExpectedDate") or "", lines=lines)


def consume(request, record, session, root):
    rs = root.find("./QBXMLMsgsRs/PurchaseOrderQueryRs")
    if rs is None or rs.get("requestID") != f'ap-{session["ap_page"]}' or rs.get("statusCode") not in ("0","1"):
        raise ValueError("Invalid purchase order response")
    scope = directory.company_scope(record)
    rows = [parse(node, scope) for node in rs.findall("PurchaseOrderRet")]
    remaining = int(rs.get("iteratorRemainingCount","0"))
    cursor = rs.get("iteratorID","")
    if remaining < 0 or remaining and (not cursor or not rows):
        raise ValueError("Invalid order iterator")
    previous = snapshot(request,record) if not remaining else []
    ar.store_page(location(request),scope,session["ap_run"],session["ap_page"],rows,remaining)
    if remaining:
        session.update(stage="ap_ready",ap_cursor=cursor,ap_page=session["ap_page"]+1)
        return "99"
    from app.services import pds_desktop_stock
    try:
        pds_desktop_stock.sync(request,record,previous,snapshot(request,record))
        record.pop('stock_sync_error',None)
    except Exception:
        # Never block Payables or repeat Desktop writes on a local stock error.
        import logging
        logging.getLogger(__name__).exception("Desktop receiving needs inventory review")
        record['stock_sync_error']='Verify the receiving journal and company before counting stock.'
    session["stage"] = "verified"
    return "100"


def snapshot(request, record):
    if not record or not location(request).is_file():
        return []
    with closing(sqlite3.connect(location(request))) as db:
        rows=db.execute("SELECT i.data,a.synced FROM invoices i JOIN active a ON a.scope=i.scope AND a.run=i.run WHERE i.scope=?",
                        (directory.company_scope(record),))
        return [dict(json.loads(data), synced=at) for data,at in rows]


def payable_orders(request, orders, *, include_external=True):
    from app.services import pds_desktop_references as references, pds_quickbooks_numbering as numbering
    record=references.profile(request)
    imported=snapshot(request,record)
    if not record or not location(request).is_file():
        return orders
    with closing(sqlite3.connect(location(request))) as db:
        seen={r[0] for r in db.execute("SELECT txn FROM seen WHERE scope=?",(directory.company_scope(record),))} if db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='seen'").fetchone() else set()
    scope=directory.company_scope(record)
    links={k:r.get('txn') for k,r in references.receipts(request,record).items()}
    links.update({k:r['quickbooks_record_id'] for k,r in numbering._references(request).items()
                  if r.get('quickbooks_company_id')==scope and r.get('quickbooks_record_id')})
    by_txn={r['txn']:r for r in imported}
    combined=[]
    for order in orders:
        remote=by_txn.pop(links.get('supplier_po:'+order.get('po_number','')),None)
        if remote:
            combined.append(dict(order,desktop_order=remote))
        elif links.get('supplier_po:'+order.get('po_number','')) in seen:
            combined.append(dict(order,desktop_order_missing=True))
        else:
            combined.append(order)
    if not include_external:
        return combined
    combined.extend(dict(r,desktop_order=r) for r in by_txn.values())
    def sort_key(order):
        source=order.get('desktop_order') or order
        return source.get('po_date') or source.get('date') or '', order.get('po_number') or ''
    return sorted(combined,key=sort_key,reverse=True)
