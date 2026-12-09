"""Read-only invoice headers from the verified PDS Desktop company file."""
import json
import sqlite3
from contextlib import closing
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from uuid import uuid4
from xml.etree import ElementTree as ET
from zoneinfo import ZoneInfo

from app.services import pds_desktop_directory as directory, pds_qbxml

START = date(2026, 12, 9)
PACIFIC = ZoneInfo("America/Los_Angeles")
FIELDS = ("TxnID","TimeCreated","RefNumber","TxnDate","CustomerRef","ShipAddress","BillAddress",
          "DueDate","Subtotal","SalesTaxTotal","BalanceRemaining")


def start(record, session):
    if session.get("ar_skip") or session.get("ar_run") or not record.get("verified_at"):
        return False
    session.update(stage="ar_ready",ar_run=uuid4().hex,ar_page=1,ar_cursor="")
    return True


def query(session):
    root=ET.Element("QBXML")
    messages=ET.SubElement(root,"QBXMLMsgsRq",onError="stopOnError")
    cursor=session["ar_cursor"]
    rq=ET.SubElement(messages,"InvoiceQueryRq",requestID=f'ar-{session["ar_page"]}',iterator="Continue" if cursor else "Start")
    if cursor:
        rq.set("iteratorID",cursor)
    ET.SubElement(rq,"MaxReturned").text="100"
    if not cursor:
        ET.SubElement(ET.SubElement(rq,"ModifiedDateRangeFilter"),"FromModifiedDate").text=START.isoformat()+"T00:00:00"
    for field in FIELDS:
        ET.SubElement(rq,"IncludeRetElement").text=field
    session["stage"]="ar_requested"
    return pds_qbxml.serialize(root)


def location(request):
    return Path(request.app.state.data_dir)/"pds_desktop_receivables.sqlite3"


def header(node):
    created=datetime.fromisoformat(node.findtext("TimeCreated") or "")
    if (created.astimezone(PACIFIC) if created.tzinfo else created).date()<START:
        return None
    txn=node.findtext("TxnID")
    if not txn:
        raise ValueError("Missing Desktop transaction ID")
    def address(key):
        return ", ".join(value for field in ("Addr1","Addr2","Addr3","Addr4","Addr5","City","State","PostalCode","Country")
                         if (value:=node.findtext(key+"/"+field)))
    def amount(key,default=None):
        n=Decimal(node.findtext(key) or default or "")
        if not n.is_finite():
            raise ValueError("Invalid invoice amount")
        return n
    tax=amount("SalesTaxTotal","0")
    return dict(txn=txn,qb_number=node.findtext("RefNumber") or "",customer=node.findtext("CustomerRef/FullName") or "",
                jobsite=address("ShipAddress") or address("BillAddress"),due=node.findtext("DueDate") or "",
                invoice_date=node.findtext("TxnDate") or "",total=str(amount("Subtotal")+tax),tax=str(tax),
                balance=str(amount("BalanceRemaining")))


def consume(request,record,session,root):
    response=root.find("./QBXMLMsgsRs/InvoiceQueryRs")
    if response is None or response.get("requestID")!=f'ar-{session["ar_page"]}' or response.get("statusCode") not in ("0","1"):
        raise ValueError("Invalid receivables response")
    rows=[header(row) for row in response.findall("InvoiceRet")]
    remaining=int(response.get("iteratorRemainingCount","0"))
    cursor=response.get("iteratorID","")
    if remaining<0 or (remaining and (not cursor or not rows)):
        raise ValueError("Invalid invoice iterator")
    scope=directory.company_scope(record)
    run=session["ar_run"]
    with closing(sqlite3.connect(location(request))) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS invoices(scope TEXT, run TEXT, txn TEXT, data TEXT, PRIMARY KEY(scope,run,txn))")
        db.execute("CREATE TABLE IF NOT EXISTS active(scope TEXT PRIMARY KEY, run TEXT, synced TEXT)")
        if session["ar_page"]==1:
            db.execute("DELETE FROM invoices WHERE scope=? AND run NOT IN (SELECT run FROM active WHERE scope=?)",(scope,scope))
        db.executemany("INSERT OR REPLACE INTO invoices VALUES(?,?,?,?)",[(scope,run,r["txn"],json.dumps(r)) for r in rows if r])
        if not remaining:
            db.execute("INSERT OR REPLACE INTO active VALUES(?,?,?)",(scope,run,datetime.now(timezone.utc).isoformat()))
            db.execute("DELETE FROM invoices WHERE scope=? AND run<>?",(scope,run))
    if remaining:
        session.update(stage="ar_ready",ar_cursor=cursor,ar_page=session["ar_page"]+1)
        return "95"
    session["stage"]="verified"
    return "100"


def tickets(request,record):
    if not record or not location(request).exists():
        return []
    from app.services.pds_quickbooks_numbering import _references
    scope=directory.company_scope(record)
    linked={ref.get("quickbooks_record_id") for key,ref in _references(request).items()
            if key.startswith("invoice:") and ref.get("quickbooks_company_id")==scope}
    from app.services.pds_desktop_references import receipts
    linked.update(row["txn"] for key,row in receipts(request,record).items() if key.startswith("invoice:"))
    with closing(sqlite3.connect(location(request))) as db:
        rows=db.execute("SELECT i.txn,i.data,a.synced FROM invoices i JOIN active a ON a.scope=i.scope AND a.run=i.run WHERE i.scope=?",(scope,))
        return [dict(json.loads(data),as_of=synced) for txn,data,synced in rows if txn not in linked]
