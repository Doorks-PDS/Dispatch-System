"""Read-only estimate headers from the verified QuickBooks Desktop company."""
from contextlib import closing
from datetime import date
from decimal import Decimal
import json
from pathlib import Path
import sqlite3
from uuid import uuid4
from xml.etree import ElementTree as ET

from app.services import pds_desktop_directory as directory, pds_native_receivables as ar, pds_qbxml


def location(request):
    return Path(request.app.state.data_dir) / "pds_desktop_estimates.sqlite3"


def start(session):
    session.update(stage="estimate_ready", estimate_run=uuid4().hex, estimate_page=1, estimate_cursor="")


def query(session):
    root = ET.Element("QBXML")
    msgs = ET.SubElement(root, "QBXMLMsgsRq", onError="stopOnError")
    cursor = session["estimate_cursor"]
    rq = ET.SubElement(msgs, "EstimateQueryRq", requestID=f'estimate-{session["estimate_page"]}',
                       iterator="Continue" if cursor else "Start")
    if cursor:
        rq.set("iteratorID", cursor)
    ET.SubElement(rq, "MaxReturned").text = "10"
    if not cursor:
        ET.SubElement(ET.SubElement(rq, "TxnDateRangeFilter"), "FromTxnDate").text = ar.START.isoformat()
    ET.SubElement(rq, "IncludeLineItems").text = "true"
    session["stage"] = "estimate_requested"
    return pds_qbxml.serialize(root)


def consume(request, record, session, root):
    rs = root.find("./QBXMLMsgsRs/EstimateQueryRs")
    if rs is None or rs.get("requestID") != f'estimate-{session["estimate_page"]}' or rs.get("statusCode") not in ("0","1"):
        raise ValueError("Invalid estimate response")
    rows = []
    for node in rs.findall("EstimateRet"):
        day = node.findtext("TxnDate") or ""
        txn = node.findtext("TxnID")
        if not txn or date.fromisoformat(day) < ar.START:
            raise ValueError("Invalid estimate identity or date")
        total = node.findtext("TotalAmount")
        if total is None and node.findtext("Subtotal") is not None:
            total = str(Decimal(node.findtext("Subtotal")) + Decimal(node.findtext("SalesTaxTotal") or "0"))
        if total is not None and not Decimal(total).is_finite():
            raise ValueError("Invalid estimate total")
        def address(tag):
            addr = node.find(tag)
            if addr is None:
                return ""
            return ", ".join(child.text for child in addr if child.text and child.tag != "Note")
        lines = [dict(item=line.findtext("ItemRef/FullName") or "",
                      description=line.findtext("Desc") or "", quantity=line.findtext("Quantity") or "",
                      amount=line.findtext("Amount") or "") for line in node.iter("EstimateLineRet")]
        rows.append(dict(txn=txn, date=day, number=node.findtext("RefNumber") or "",
                         billing_address=address("BillAddress"), jobsite=address("ShipAddress"),
                         memo=node.findtext("Memo") or "", lines=lines, customer=node.findtext("CustomerRef/FullName") or "", total=total))
    remaining = int(rs.get("iteratorRemainingCount","0"))
    cursor = rs.get("iteratorID","")
    if remaining < 0 or remaining and not (cursor and rows):
        raise ValueError("Invalid estimate iterator")
    ar.store_page(location(request),directory.company_scope(record),session["estimate_run"],session["estimate_page"],rows,remaining)
    if remaining:
        session.update(stage="estimate_ready", estimate_cursor=cursor, estimate_page=session["estimate_page"]+1)
        return "99"
    session["stage"] = "verified"
    return "100"


def snapshot(request, record):
    path = location(request)
    if not record or not path.is_file():
        return []
    with closing(sqlite3.connect(path)) as db:
        rows = db.execute("SELECT data FROM invoices JOIN active USING(scope,run) WHERE scope=?", (directory.company_scope(record),))
        return sorted((json.loads(raw) for raw, in rows), key=lambda row:(row["date"],row["number"]), reverse=True)
