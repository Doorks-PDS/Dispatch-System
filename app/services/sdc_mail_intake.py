"""Workspace-isolated Atlas mail review. Inbound delivery only creates review tickets."""
from contextlib import contextmanager
from datetime import datetime, timezone
from email.utils import parseaddr
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
from uuid import uuid4

from fastapi import HTTPException
from app.services import pds_bill_reading, pds_center_intake, pds_inquiry_reading, sdc_spending

KINDS = ('Supplier bill', 'Expense receipt', 'Statement', 'Inquiry')
FIELDS = ('vendor', 'date', 'amount', 'reference', 'category', 'due_date', 'po_number', 'notes')


def receiving_address():
    explicit = os.getenv('SDC_INBOUND_ATLAS', '').strip().casefold()
    moses = os.getenv('PDS_INBOUND_MOSES', '').strip().casefold()
    domain = moses.partition('@')[2]
    address = explicit or ('atlas@' + domain if domain.endswith('.resend.app') else '')
    pds = {os.getenv('PDS_INBOUND_' + key, '').strip().casefold() for key in ('MOSES', 'RECEPTION', 'ACCOUNTING')}
    return address if address not in pds and re.fullmatch(r"[^\s@<>]+@[a-z0-9.-]+", address) else ''


@contextmanager
def database(req):
    root = Path(req.app.state.data_dir) / 'business_workspaces' / 'sdc'
    root.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(root / 'atlas_inbox.sqlite', timeout=12)
    db.row_factory = sqlite3.Row
    try:
        with db:
            db.execute("""CREATE TABLE IF NOT EXISTS tickets (
                id TEXT PRIMARY KEY, source TEXT UNIQUE, received TEXT, subject TEXT, sender TEXT,
                original_sender TEXT, body TEXT, kind TEXT, fields TEXT, warnings TEXT,
                state TEXT DEFAULT 'Review', version INTEGER DEFAULT 1, record_id TEXT DEFAULT '',
                reviewed_by TEXT DEFAULT '')""")
            db.execute("""CREATE TABLE IF NOT EXISTS originals (
                ticket TEXT, idx INTEGER, name TEXT, content BLOB, PRIMARY KEY(ticket,idx))""")
            db.execute('CREATE TABLE IF NOT EXISTS replies (ticket TEXT PRIMARY KEY, data TEXT NOT NULL)')
            yield db
    finally:
        db.close()


def draft(subject, body, sender, extracted):
    forward, original, _ = pds_inquiry_reading.forward(subject, body, sender)
    effective = forward.get('original_sender') or ('' if forward else sender)
    clean = pds_inquiry_reading.email_request_text(original or body)
    text = '\n'.join((subject, clean, extracted))
    bill, conflicts = pds_bill_reading.fields(text)
    expense = pds_center_intake.expense(subject, clean, extracted, effective)
    merchant = pds_center_intake.capture(r'^\s*(?:merchant|vendor|supplier|sold by)\s*:\s*([^\n|]{2,100})', text)
    merchant = merchant or expense.get('vendor') or parseaddr(effective)[0]
    due = re.search(r'\b(?:balance due|amount due|payment due|please (?:pay|remit))\b', text, re.I)
    balance = re.search(r'(?:amount|balance) due\s*:?\s*\$?\s*([\d,]+(?:\.\d{2})?)',text,re.I)
    positive_balance = balance and (sdc_spending.money(balance[1].replace(',','')) or 0)>0
    if re.search(r'\b(?:bank|card|monthly|account|billing) statement\b', subject + ' ' + extracted[:180], re.I):
        kind = 'Statement'
    elif re.search(r'\b(?:remittance advice|we (?:have )?(?:paid|received) your invoice|can (?:you|I) (?:send|pay)|please (?:send|provide) (?:a |an |the )?(?:receipt|invoice)|credit memo|refund issued)\b', text, re.I):
        kind = 'Inquiry'
    elif expense and expense.get('payment_evidence') == 'Payment shown' and not positive_balance:
        kind = 'Expense receipt'
    elif bill.get('bill_number') or due or re.search(r'\b(?:supplier bill|vendor invoice|invoice (?:attached|from))\b', text, re.I):
        kind = 'Supplier bill'
    else:
        kind = 'Expense receipt' if expense else 'Inquiry'
    category = expense.get('category') or ''
    if not category or category == 'Other':
        for label, pattern in [('Materials', r'\b(?:plywood|lumber|hardwood|rattan|veneer|hinges|hardware supplies)\b'),
                               ('Shipping', r'\b(?:freight charge|postage|shipping label)\b')]:
            if re.search(pattern, text, re.I):
                category = label
                break
    fields = dict(vendor=merchant, date=bill.get('bill_date') or expense.get('date',''),
                  amount=(expense.get('amount') if kind == 'Expense receipt' else bill.get('amount')) or '',
                  reference=bill.get('bill_number') or expense.get('receipt_number',''), category=category,
                  due_date=bill.get('due_date',''), po_number=bill.get('po_number',''), notes='')
    for key in conflicts:
        fields[{'bill_date':'date','bill_number':'reference'}.get(key,key)] = ''
    if kind in ('Statement','Inquiry'):
        fields['amount'] = ''
    return effective, kind, fields, ['Multiple values for '+key.replace('_',' ')+'. Check the original.' for key in conflicts]


def ingest(req, source, item, files, warnings):
    from app.routers.pds_moses_center import read_attachment
    extracted = []
    for name, raw in files:
        text, _ = read_attachment(name, raw, warnings)
        extracted.append(text)
    # When a vendor sends multiple invoices, review each one against its own original.
    packets = [(item.subject, item.body, files, '\n'.join(extracted))]
    classified = [(name,raw,text,draft('', '', item.sender, text)) for (name,raw),text in zip(files,extracted)]
    financial = [part for part in classified if part[3][1] in KINDS[:2]]
    if len(financial) >= 2:
        supplemental = [(name,raw) for name,raw,text,reading in classified if reading[1] not in KINDS[:2]]
        packets = [(item.subject+' · '+name, '', [(name,raw),*supplemental],text) for name,raw,text,_ in financial]
    with database(req) as db:
        db.execute('BEGIN IMMEDIATE')
        previous = db.execute('SELECT id FROM tickets WHERE source=?',(source,)).fetchone()
        if previous:
            return previous['id']
        first = ''
        for position,(subject,body,attachments,text) in enumerate(packets):
            source_id = source if position == 0 else source+':'+str(position)
            forwarded = pds_inquiry_reading.forward(item.subject,item.body,item.sender)[0]
            sender = forwarded.get('original_sender') or ('' if forwarded else item.sender)
            effective, kind, fields, issues = draft(subject if len(packets)==1 else '',body,sender if len(packets)>1 else item.sender,text)
            ident = uuid4().hex
            first = first or ident
            db.execute("""INSERT INTO tickets (id,source,received,subject,sender,original_sender,body,kind,fields,warnings)
                       VALUES (?,?,?,?,?,?,?,?,?,?)""",
                       (ident,source_id,datetime.now(timezone.utc).isoformat(),subject,item.sender,effective,item.body,
                        kind,json.dumps(fields),json.dumps(warnings+issues)))
            db.executemany('INSERT INTO originals VALUES (?,?,?,?)', ((ident,i,name,data) for i,(name,data) in enumerate(attachments)))
        return first


def ticket(db, ident):
    row = db.execute('SELECT * FROM tickets WHERE id=?',(ident,)).fetchone()
    if not row:
        raise HTTPException(404,'Atlas ticket unavailable')
    data = dict(row)
    data.pop('source')
    reply = db.execute('SELECT data FROM replies WHERE ticket=?',(ident,)).fetchone()
    data['reply'] = json.loads(reply[0]) if reply else {}
    data['reply_recipient'] = parseaddr(data['original_sender'])[1]
    from app.services.sdc_atlas_delivery import sender
    data['sender_address'] = sender()
    data['reply_address'] = receiving_address()
    for key in ('fields','warnings'):
        data[key] = json.loads(data[key])
    data['attachments'] = [dict(r) for r in db.execute('SELECT idx,name FROM originals WHERE ticket=? ORDER BY idx',(ident,))]
    return data


def listing(req):
    sdc_spending.guard(req)
    with database(req) as db:
        rows = [dict(r) for r in db.execute("""SELECT id,subject,kind,state,received,original_sender,
            json_extract(fields,'$.vendor') AS vendor,json_extract(fields,'$.amount') AS amount
            FROM tickets ORDER BY received DESC""")]
    address = receiving_address()
    return dict(items=rows, receiving_address=address if os.getenv('PDS_INBOUND_WEBHOOK_SECRET') and os.getenv('RESEND_API_KEY') else '')


def review(req, ident, payload):
    from app.routers import accounting_ledger as ledger
    sdc_spending.guard(req)
    with database(req) as db:
        db.execute('BEGIN IMMEDIATE')
        row = ticket(db,ident)
        if row['state'] != 'Review':
            return row
        if row['version'] != payload.version:
            raise HTTPException(409,'This ticket changed. Reopen it to review the latest fields.')
        kind = payload.kind
        fields = {k:str(getattr(payload,k) or '').strip() for k in FIELDS}
        state, record_id = 'Review', ''
        if payload.action == 'file':
            if kind not in KINDS[:2]:
                raise HTTPException(422,'Choose a bill or expense to file in Accounting.')
            amount = sdc_spending.money(fields['amount'].replace(',',''))
            if not fields['vendor'] or amount is None or amount <= 0 or not sdc_spending.expense_date(fields['date']):
                raise HTTPException(422,'Review the vendor, date and positive amount before filing.')
            fields['amount'] = str(amount)
            if kind == 'Expense receipt':
                if not payload.paid:
                    raise HTTPException(422,'Confirm this expense was paid before filing.')
                # A stable vendor/reference key also catches separate forwards of the same receipt.
                source = (fields['vendor'].casefold()+'|'+fields['reference'].casefold()) if fields['reference'] else ident
                data = {k:fields[k] for k in ('vendor','amount','category','date','reference','notes')}
                data.update(expense_scope='business',request_id='atlas-'+sha256(source.encode()).hexdigest())
                result = sdc_spending.save_expense(req,data,atlas_ticket_id=ident)
            else:
                if not fields['reference']:
                    raise HTTPException(422,'Enter the supplier invoice number.')
                if fields['due_date'] and not sdc_spending.expense_date(fields['due_date']):
                    raise HTTPException(422,'Review the due date.')
                with ledger.LOCK:
                    prior = next((r for r in ledger.load(ledger.path(req,'sdc','bills')) if r.get('atlas_ticket_id')==ident),None)
                    result = {'item':prior} if prior else ledger._create('sdc','bills',req,
                        dict(supplier=fields['vendor'],bill_number=fields['reference'],bill_date=fields['date'],
                             amount=str(amount),due_date=fields['due_date'],po_number=fields['po_number'],
                             notes=fields['notes'],atlas_ticket_id=ident))
            state, record_id = 'Filed', result['item']['id']
        elif payload.action == 'complete':
            if kind in KINDS[:2]:
                raise HTTPException(422,'File the reviewed accounting document or save the draft.')
            state = 'Reviewed'
        db.execute('UPDATE tickets SET kind=?,fields=?,state=?,record_id=?,reviewed_by=?,version=version+1 WHERE id=?',
                   (kind,json.dumps(fields),state,record_id,str(req.state.auth_user['id']),ident))
        return ticket(db,ident)


def chat(req, payload):
    """Read the reviewed inbox in natural language and reopen the actual source."""
    text = ' '.join(payload.message.casefold().replace('’',"'").split())
    previous = getattr(req.state,'atlas_mail_links',[])
    choice = re.fullmatch(r"(?:please )?(?:open|show me|review|read)(?: the)? (first|second|third|next)(?: one| ticket| bill| receipt)?[.!?]*",text)
    open_view = re.search(r'\b(?:show|open|check|find|review|take me|where|how many|what|anything|which|do (?:i|we) have|catch me up|pull up|walk me through)\b',text)
    if choice and previous:
        index = {'first':0,'next':0,'second':1,'third':2}[choice[1]]
        if index >= len(previous):
            return dict(workspace='sdc',read_only=True,matches=[],navigation=[],answer='That ticket was outside the last list. Try “show my forwarded bills”.')
        sdc_spending.guard(req)
        with database(req) as db:
            row = ticket(db,previous[index]['case_id'])
        fields=row['fields']
        bits=[row['subject'],row['kind']+' · '+row['state']]
        bits.extend(label+value for label,value in [('Vendor · ',fields['vendor']),('Amount · $',fields['amount']),('Due · ',fields['due_date'])] if value)
        links=[previous[index]]
        return dict(workspace='sdc',read_only=True,matches=[],atlas_mail_links=links,navigation=links,answer='\n'.join(bits))
    if not open_view or re.search(r'\b(?:moses|pds|priority doors)\b',text):
        return None
    if not re.search(r'\b(?:atlas cent(?:er|re)|inbox|forward(?:ed|ing)?|incoming mail|receipts?|supplier bills?|vendor bills?|accounts payable|accounting hub|unpaid bills?|bills? to (?:enter|input|review))\b',text):
        return None
    sdc_spending.guard(req)
    if not re.search(r'\b(?:inbox|atlas cent(?:er|re)|forward(?:ed|ing)?|incoming|to review|to enter|to input)\b',text) and re.search(r'\b(?:open|take me|pull up)\b',text):
        target,label=('sdc_bills','Supplier bills') if 'payable' in text or 'bill' in text else ('sdc_expenses','Expenses') if 'receipt' in text else ('sdc_accounting','Accounting Hub')
        return dict(workspace='sdc',read_only=True,matches=[],navigation=[dict(target=target,label=label)],answer='Open '+label+' to review your saved SDC records.')
    data=listing(req)
    if re.search(r'\b(?:address|where .*forward|forward .*where)\b',text):
        answer='Forward SDC mail to '+data['receiving_address']+'. I’ll prepare it for review in Atlas Center.' if data['receiving_address'] else 'Receiving is awaiting configuration in Atlas Center.'
        return dict(workspace='sdc',read_only=True,matches=[],navigation=[dict(target='atlas_inbox',label='Open Atlas Center')],answer=answer)
    kind='Supplier bill' if 'bill' in text else 'Expense receipt' if 'receipt' in text or 'expense' in text else 'Statement' if 'statement' in text else ''
    query=re.search(r'\b(?:from|for) (?!review\b|me\b|approval\b|filing\b)(.{2,80}?)[.!?]*$',text)
    items=[r for r in data['items'] if r['state']=='Review' and (not kind or r['kind']==kind)]
    if query:
        items=[r for r in items if query[1] in ' '.join(str(r[k] or '') for k in ('subject','vendor','original_sender')).casefold()]
    links=[dict(target='atlas_ticket',label=r['subject'][:130],case_id=r['id']) for r in items[:5]]
    label=kind.lower() if kind else 'ticket'
    answer=f"{len(items)} {label}{'' if len(items)==1 else 's'} awaiting review."
    if links:
        answer+='\n'+'\n'.join(str(i)+'. '+r['label'] for i,r in enumerate(links,1))
    return dict(workspace='sdc',read_only=True,matches=[],answer=answer,atlas_mail_links=links,
                navigation=[*links,dict(target='atlas_inbox',label='Open Atlas Center',kind=kind)])
