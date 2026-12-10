"""Read supplier bill balances from the verified QuickBooks company."""
from contextlib import closing
from decimal import Decimal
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
    for field in ("TxnID","RefNumber","TxnDate","DueDate","VendorRef","AmountDue","IsPaid","OpenAmount","LinkedTxn"):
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


def snapshot(request,record):
    if not record or not location(request).is_file():
        return {"synced":None,"items":[]}
    scope=directory.company_scope(record)
    with closing(sqlite3.connect(location(request))) as db:
        active=db.execute("SELECT run,synced FROM active WHERE scope=?",(scope,)).fetchone()
        if not active:
            return {"synced":None,"items":[]}
        rows=db.execute("SELECT data FROM invoices WHERE scope=? AND run=?",(scope,active[0]))
        return {"synced":active[1],"items":sorted((json.loads(raw) for raw, in rows),key=lambda r:r["bill_date"],reverse=True)}
