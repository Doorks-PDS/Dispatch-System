"""Read-only invoice headers from the verified PDS Desktop company file."""
import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from uuid import uuid4
from xml.etree import ElementTree as ET
from zoneinfo import ZoneInfo

from app.services import pds_desktop_directory as directory, pds_qbxml

START = date(2026, 12, 1)
PACIFIC = ZoneInfo("America/Los_Angeles")
FIELDS = ("TxnID","TimeCreated","RefNumber","TxnDate","CustomerRef","ShipAddress","BillAddress",
          "PONumber","TermsRef","DueDate","Subtotal","SalesTaxTotal","BalanceRemaining","LinkedTxn")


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
    ET.SubElement(rq,"IncludeLinkedTxns").text="true"
    for field in FIELDS:
        ET.SubElement(rq,"IncludeRetElement").text=field
    session["stage"]="ar_requested"
    return pds_qbxml.serialize(root)


def location(request):
    return Path(request.app.state.data_dir)/"pds_desktop_receivables.sqlite3"


def applied_payments(node, total, balance):
    """Only dated receipts applied to this invoice. A credit or zero balance is not a receipt."""
    from app.services.pds_desktop_masters import money
    payments = {}
    for link in node.findall("LinkedTxn"):
        if link.findtext("TxnType") != "ReceivePayment":
            continue
        try:
            day = date.fromisoformat(link.findtext("TxnDate") or "").isoformat()
            value = money(abs(Decimal(link.findtext("Amount") or "")))
        except (InvalidOperation, ValueError):
            continue
        if value == "0.00":
            continue
        # A split payment can legitimately appear on several different invoices.
        # Within this one, repeated links identify a single applied amount.
        key = link.findtext("TxnID") or (day, value)
        entry = dict(date=day, amount=value)
        if payments.setdefault(key, entry) != entry:
            return []
    posted = sum(Decimal(p["amount"]) for p in payments.values())
    if posted > total - max(balance, Decimal(0)):
        return []
    return sorted(payments.values(), key=lambda p: p["date"], reverse=True)


def paid_in_full(row):
    return bool(row.get('payments') and Decimal(row['balance']) == 0 and
                sum(Decimal(p['amount']) for p in row['payments']) == Decimal(row['total']))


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
    total=amount("Subtotal")+tax
    balance=amount("BalanceRemaining")
    payments=applied_payments(node,total,balance)
    return dict(txn=txn,qb_number=node.findtext("RefNumber") or "",customer=node.findtext("CustomerRef/FullName") or "",
                po_number=node.findtext("PONumber") or "", terms=node.findtext("TermsRef/FullName") or "",
                ship_city=node.findtext("ShipAddress/City") or "", ship_address=address("ShipAddress"),
                customer_list_id=node.findtext("CustomerRef/ListID") or "",jobsite=address("ShipAddress") or address("BillAddress"),due=node.findtext("DueDate") or "",
                invoice_date=node.findtext("TxnDate") or "",total=str(total),tax=str(tax),
                balance=str(balance),payments=payments)


def consume(request,record,session,root):
    response=root.find("./QBXMLMsgsRs/InvoiceQueryRs")
    if response is None or response.get("requestID")!=f'ar-{session["ar_page"]}' or response.get("statusCode") not in ("0","1"):
        raise ValueError("Invalid receivables response")
    rows=[header(row) for row in response.findall("InvoiceRet")]
    remaining=int(response.get("iteratorRemainingCount","0"))
    cursor=response.get("iteratorID","")
    if remaining<0 or (remaining and (not cursor or not rows)):
        raise ValueError("Invalid invoice iterator")
    store_page(location(request), directory.company_scope(record), session['ar_run'],
               session['ar_page'], rows, remaining)
    if remaining:
        session.update(stage="ar_ready",ar_cursor=cursor,ar_page=session["ar_page"]+1)
        return "95"
    session["stage"]="verified"
    return "100"


def store_page(path, scope, run, page, rows, remaining):
    """Readers see the last complete run until all pages of the next one arrive."""
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS invoices(scope TEXT, run TEXT, txn TEXT, data TEXT, PRIMARY KEY(scope,run,txn))")
        db.execute("CREATE TABLE IF NOT EXISTS active(scope TEXT PRIMARY KEY, run TEXT, synced TEXT)")
        if page==1:
            db.execute("DELETE FROM invoices WHERE scope=? AND run NOT IN (SELECT run FROM active WHERE scope=?)",(scope,scope))
        db.execute("CREATE TABLE IF NOT EXISTS seen(scope TEXT,txn TEXT,PRIMARY KEY(scope,txn))")
        if not remaining:
            db.execute("INSERT OR IGNORE INTO seen SELECT i.scope,i.txn FROM invoices i JOIN active a ON a.scope=i.scope AND a.run=i.run WHERE i.scope=?",(scope,))
        db.executemany("INSERT OR REPLACE INTO invoices VALUES(?,?,?,?)",[(scope,run,r["txn"],json.dumps(r)) for r in rows if r])
        if not remaining:
            db.execute("INSERT OR IGNORE INTO seen SELECT scope,txn FROM invoices WHERE scope=? AND run=?",(scope,run))
            db.execute("INSERT OR REPLACE INTO active VALUES(?,?,?)",(scope,run,datetime.now(timezone.utc).isoformat()))
            db.execute("DELETE FROM invoices WHERE scope=? AND run<>?",(scope,run))


def linked_amounts(request,record):
    """Project the latest complete Desktop read onto confirmed local invoice identities."""
    if not record or not location(request).is_file():
        return {}
    from app.services import pds_desktop_references as refs, pds_quickbooks_numbering as numbering
    scope=directory.company_scope(record)
    links={key:r['txn'] for key,r in refs.receipts(request,record).items() if key.startswith('invoice:')}
    for key,r in numbering._references(request).items():
        if key.startswith('invoice:') and r.get('quickbooks_company_id')==scope and r.get('quickbooks_record_id'):
            links[key]=r['quickbooks_record_id']
    with closing(sqlite3.connect(location(request))) as db:
        active=db.execute("SELECT run,synced FROM active WHERE scope=?",(scope,)).fetchone()
        if not active:return {}
        current={txn:dict(json.loads(raw),as_of=active[1]) for txn,raw in db.execute(
            "SELECT txn,data FROM invoices WHERE scope=? AND run=?",(scope,active[0]))}
        seen=set()
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='seen'").fetchone():
            seen={r[0] for r in db.execute("SELECT txn FROM seen WHERE scope=?",(scope,))}
    return {k.split(':',1)[1]:current.get(txn,{'missing':True,'as_of':active[1]})
            for k,txn in links.items() if txn in current or txn in seen}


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


def tracker_rows(request, record, settings, now):
    """Use the transaction identity even when two invoices have identical printed numbers."""
    from app.services.moses_pds_document_email import _mailboxes
    from app.services.pds_mail_routing import reminder_copies
    from fastapi import HTTPException
    from app.services.pds_reminder_schedule import next_contact, fresh_balance, reminder_dates
    rows = tickets(request, record)
    if not rows:
        return []
    scope = directory.company_scope(record)
    config = settings.get(scope, {})
    customers = {c['id']: c for c in request.app.state.crm_store.list_customers()}
    linked = {}
    by_name = {}
    if directory.database(request).exists():
        with directory.connection(request) as db:
            for local, remote in db.execute("SELECT local,remote FROM links WHERE company=? AND kind='customers'", (scope,)):
                linked.setdefault(remote, []).append(local)
            run = directory.summary(record)['run']
            for remote, data in db.execute("SELECT id,data FROM names WHERE entity='Customer' AND run=?", (run,)):
                by_name.setdefault(json.loads(data)['name'].casefold(), []).append(remote)
    today = now.astimezone(PACIFIC).date()
    for row in rows:
        key = 'QB-' + hashlib.sha256((scope+'|'+row['txn']).encode()).hexdigest()
        ids = by_name.get(row['customer'].casefold(), [])
        remote = row.get('customer_list_id') or (ids[0] if len(ids)==1 else '')
        local = linked.get(remote, [])
        customer_id = config.get('invoice_customers', {}).get(key) or (local[0] if len(local)==1 else '')
        customer = customers.get(customer_id, {})
        history = sorted(config.get('history', {}).get(key, {}).values(), key=lambda h:h['at'], reverse=True)
        events = settings.get('office_payments', {}).get(key, [])
        office_paid = bool(events and events[-1]['paid'])
        settled = Decimal(row['balance']) <= 0
        due = date.fromisoformat(row['due']) if row['due'] else None
        issued = date.fromisoformat(row['invoice_date']) if row['invoice_date'] else None
        age = (due-today).days if due else None
        try:
            recipients = _mailboxes(customer.get('invoice_email') or '', field='To')
        except HTTPException:
            recipients = []
        # Reminders use the office copy policy. A legacy, unused invoice CC
        # must not erase a valid accounts payable address.
        copies = reminder_copies(recipients)
        next_day = None
        if due and issued and due >= issued and not (office_paid or settled):
            next_day = next_contact(reminder_dates(issued, due), today, history)
        status = ('Paid' if paid_in_full(row) else 'No balance due' if settled else 'Office marked paid' if office_paid else
                  'Refresh balance' if not fresh_balance(row.get('as_of'), now) else
                  'Past due' if age is not None and age<0 else 'Due today' if age==0 else 'Open')
        row.update(number=key, desktop=True, document_total=row['total'], customer_id=customer.get('id',''),
                   customer_enabled=settings.get('customer_opt_ins',{}).get(customer_id) is True,
                   paused=key in settings.get('paused_invoices',[]), status=status, closed=office_paid or settled,
                   office_paid=office_paid, payment_history=events, history=history, due_in=age, to=recipients, cc=copies,
                   next_date=str(next_day or ''), days_left=(next_day-today).days if next_day else None)
    return rows
