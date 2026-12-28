"""Workspace-isolated Atlas mail intake, evidence links and office review."""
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
from app.services import meta_ad_receipts, sdc_purchase_mail, office_conversation, sdc_paid_receipts, pds_bill_reading, pds_center_intake, pds_inquiry_reading, sdc_spending
from app.services.sdc_inquiry_review import billing_question
from app.services import sdc_finance_evidence as evidence

KINDS = ('Supplier bill', 'Expense receipt', 'Statement', 'Inquiry', 'Payment notice')
FIELDS = ('vendor', 'date', 'amount', 'reference', 'category', 'due_date', 'po_number', 'notes', 'payment_method')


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
            db.execute('CREATE TABLE IF NOT EXISTS inbox_folders (ticket TEXT PRIMARY KEY, folder TEXT NOT NULL)')
            yield db
    finally:
        db.close()


def expense_category(text, category):
    if not category or category == 'Other':
        text = re.sub(r'^\s*(?:merchant|vendor|supplier|sold by|from|to|subject)\s*:.*$', '', text, flags=re.I | re.M)
        for label, pattern in [('Materials', r'\b(?:plywood|lumber|hardwood|rattan|veneer|hinges|hardware supplies)\b'),
                               ('Shipping', r'\b(?:freight charge|postage|shipping label)\b')]:
            if re.search(pattern, text, re.I):
                category = label
                break
    return category if category and category != 'Other' else 'Uncategorized'


def draft(subject, body, sender, extracted, *, issued_on=""):
    subject,body,extracted=map(sdc_purchase_mail.layout,(subject,body,extracted))
    forward, original, _ = pds_inquiry_reading.forward(subject, body, sender)
    effective = forward.get('original_sender') or ('' if forward else sender)
    notice = sdc_paid_receipts.card_payment_notice(subject, body, sender)
    if notice:
        return effective, 'Payment notice', {**dict.fromkeys(FIELDS, ''), **notice}, []
    clean = pds_inquiry_reading.email_request_text(original or body)
    text = '\n'.join((subject, clean, extracted))
    from app.services.inbox_signals import signal
    notice=signal(subject,clean,extracted)
    if notice:
        reason='Possible promotion · review only' if notice=='promotion' else 'Check the invoice and signature request'
        return effective,'Inquiry',dict(dict.fromkeys(FIELDS,''),mail_signal=notice,auto_reason=reason),[]
    from app.services.customer_request_parse import parse, forwarded
    from app.services.document_requests import intent
    if intent(subject,body,sender) or (not extracted and (forwarded(subject,body,sender) if forward else parse(subject,body))):
        # An old invoice number in the subject is not a new payable or receivable.
        fields = dict(dict.fromkeys(FIELDS, ''), customer_request=True,
                      auto_reason='Verify the requested billing change with the customer.')
        return effective, 'Inquiry', fields, []
    ad = meta_ad_receipts.read(subject, body, sender, extracted, issued_on=issued_on)
    if ad and not billing_question(subject + '\n' + clean):
        return effective, 'Expense receipt', {**dict.fromkeys(FIELDS, ''), **ad}, []
    clean,extracted=map(evidence.normalize,(clean,extracted))
    text = '\n'.join((subject, clean, extracted))
    bill, conflicts = pds_bill_reading.fields(text)
    expense = pds_center_intake.expense(subject, clean, extracted, effective)
    merchant = pds_center_intake.capture(r'^\s*(?:merchant|vendor|supplier|sold by)\s*:\s*([^\n|]{2,100})', text)
    merchant = merchant or expense.get('vendor') or parseaddr(effective)[0]
    due = re.search(r'\b(?:balance due|amount due|payment due|please (?:pay|remit))\b', text, re.I)
    balance = re.search(r'(?:amount|balance) due\s*:?\s*\$?\s*([\d,]+(?:\.\d{2})?)',text,re.I)
    positive_balance = balance and (sdc_spending.money(balance[1].replace(',','')) or 0)>0
    purchase=sdc_purchase_mail.notice(text,bill,conflicts)
    if re.search(r'\b(?:bank|card|monthly|account|auto loan|honda|billing) statement\b', subject + ' ' + extracted[:180], re.I):
        kind = 'Statement'
    elif billing_question(subject + '\n' + clean):
        kind = 'Inquiry'
    elif re.search(r'\b(?:remittance advice|we (?:have )?(?:paid|received) your invoice|invoice (?:received|approved)|can (?:you|I) (?:send|pay)|please (?:send|provide) (?:a |an |the )?(?:receipt|invoice)|credit memo|refund issued)\b', text, re.I):
        kind = 'Inquiry'
    elif expense and expense.get('payment_evidence') == 'Payment shown' and not positive_balance:
        kind = 'Expense receipt'
    elif purchase and not (positive_balance or due or re.search(r'\binvoice (?:total|amount|attached)\b', text, re.I)):
        return effective, 'Inquiry', {**dict.fromkeys(FIELDS,''), **purchase}, ['Conflicting document fields.'] if conflicts else []
    elif bill.get('bill_number') or due or re.search(r'\b(?:supplier bill|vendor invoice|invoice (?:attached|from))\b', text, re.I):
        kind = 'Supplier bill'
    else:
        kind = 'Expense receipt' if expense else 'Inquiry'
    category = expense_category(text, expense.get('category'))
    fields = dict(vendor=merchant, date=bill.get('bill_date') or expense.get('date',''),
                  amount=(expense.get('amount') if kind == 'Expense receipt' else bill.get('amount')) or '',
                  reference=bill.get('bill_number') or expense.get('receipt_number',''), category=category,
                  due_date=bill.get('due_date',''), po_number=bill.get('po_number',''), notes='')
    from app.services.mail_finance import expense_evidence
    facts=expense_evidence(subject,evidence.normalize(body),sender,extracted)
    if kind=='Expense receipt' or facts['paid'] and kind not in ('Inquiry','Statement') and not positive_balance:
        fields['payment_method']=facts['payment_method']
        if facts['category'] not in ('','Other'):fields['category']=facts['category']
    for key in conflicts:
        fields[{'bill_date':'date','bill_number':'reference'}.get(key,key)] = ''
    if kind in ('Statement','Inquiry'):
        fields['amount'] = ''
    return effective, kind, fields, ['Multiple values for '+key.replace('_',' ')+'. Check the original.' for key in conflicts]


def ingest(req, source, item, files, warnings, *, automatic=False, issued_on=""):
    from app.routers.pds_moses_center import read_attachment
    extracted = []
    for name, raw in files:
        text, _ = read_attachment(name, raw, warnings)
        extracted.append(text)
    # When a vendor sends multiple invoices, review each one against its own original.
    packets = [(item.subject, item.body, files, '\n'.join(extracted))]
    classified = [(name,raw,text,draft('', '', item.sender, text)) for (name,raw),text in zip(files,extracted)]
    financial = [part for part in classified if part[3][1] in KINDS[:2]]
    forwarded, original, cover = pds_inquiry_reading.forward(item.subject,item.body,item.sender)
    clean = pds_inquiry_reading.email_request_text(original or item.body)
    hold = sdc_purchase_mail.needs_review('\n'.join((item.subject,cover,clean)))
    cover_hold = False
    if financial:
        _,cover_kind,cover_fields,_ = draft(item.subject,item.body,item.sender,'')
        cover_hold = bool(cover_fields.get('mail_signal') or cover_fields.get('customer_request'))
        hold = hold or cover_hold
    if len(financial) >= 2 and cover_kind not in ('Payment notice','Statement'):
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
            sender = forwarded.get('original_sender') or ('' if forwarded else item.sender)
            effective, kind, fields, issues = draft(subject if len(packets)==1 else '',body,sender if len(packets)>1 else item.sender,text,issued_on=issued_on if automatic else "")
            if attachments and kind=='Inquiry' and re.search(r'\b(?:card|bank|loan|billing|account|honda|amex|american express) statement\b',re.sub('[_-]+',' ',subject+' '+' '.join(n for n,_ in attachments)),re.I):
                kind='Statement'
            if (kind!='Payment notice' and any(n.lower().endswith(('.xlsx','.ods','.tsv')) for n,_ in attachments) and
                    re.search(r'appears on your statement as',text,re.I)):
                kind='Statement'
            if kind!='Payment notice' and any(n.lower().endswith('.csv') and re.search(rb'(?i)appears on your statement as|card member[^\r\n]{0,100}account #',b[:2000]) for n,b in attachments):
                kind='Statement'
            from app.services.pds_payment_evidence import example
            if kind!='Inquiry' and fields.get('purchase_notice'):
                fields.pop('purchase_notice')
            if fields.get("customer_request") and forwarded and automatic is True:
                fields["office_forward"]=True
            purchase_hold = hold or sdc_purchase_mail.needs_review(text)
            if fields.get('meta_ad_receipt') and meta_ad_receipts.is_sender(sender):
                source_text = meta_ad_receipts.review_text('\n'.join((clean,text)))
                purchase_hold = cover_hold or sdc_purchase_mail.needs_review('\n'.join((item.subject,cover,source_text)))
            if example(item.subject,item.body,item.sender):
                fields.update(reply_example=True,auto_reason='Reply example only. No accounting entry was created.')
            elif fields.get('meta_ad_receipt') and (not automatic or fields.get('auto_reason') or
                    automatic == 'direct' and not meta_ad_receipts.is_sender(item.sender)):
                # Preserve the provider verdict only for complete, clean Meta forwards. An
                # office approval may later authorize this sender without requiring a resend.
                if (automatic == 'direct' and original and meta_ad_receipts.is_sender(sender)
                        and not (purchase_hold or attachments or warnings or issues or fields.get('auto_reason'))
                        and fields.get('meta_transaction') and not meta_ad_receipts.missing_fields(fields)
                        and not evidence.wrong_company('\n'.join((subject,item.body,text)))):
                    fields['meta_forward_verified'] = True
                fields.setdefault('auto_reason', meta_ad_receipts.FORWARD_REASON)
            elif kind=='Inquiry' and fields.get('purchase_notice'):
                hints=sdc_purchase_mail.references(sdc_purchase_mail.layout(cover)) if original else set()
                different=bool(hints and hints!={sdc_purchase_mail.number_key(fields.get('po_number'))})
                sdc_purchase_mail.route(req,db,fields,item.sender if automatic in ('direct','forward') else effective,
                                        'direct' if automatic=='forward' else automatic,
                                        hold or different or warnings or issues or sdc_purchase_mail.needs_review(text))
            elif automatic and kind in KINDS[:2] and evidence.wrong_company('\n'.join((subject,item.body,text))):
                fields['auto_reason']='Check the company. This document appears to be for Priority Door Systems.'
            elif automatic and kind in KINDS[:2] and purchase_hold:
                fields['auto_reason']='Check the email for questions, corrections or filing instructions before posting.'
            elif automatic and kind!='Payment notice' and not fields.get('mail_signal') and not fields.get('customer_request'):
                fields["auto_intake"]="pending"
                if automatic in ('direct','forward'):fields["direct_delivery"]=True
                if automatic == 'forward' and fields.get('meta_ad_receipt'):fields['atlas_forward']=True
                if fields.get('meta_ad_receipt') and original and meta_ad_receipts.is_sender(sender):
                    fields['meta_forward_verified'] = True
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
    filing = db.execute('SELECT folder FROM inbox_folders WHERE ticket=?', (ident,)).fetchone()
    data['inbox_folder'] = filing[0] if filing else ''
    reply = db.execute('SELECT data FROM replies WHERE ticket=?',(ident,)).fetchone()
    data['reply'] = json.loads(reply[0]) if reply else {}
    data['reply_recipient'] = ('' if data['kind']=='Payment notice' else
                               pds_inquiry_reading.mailbox(data['original_sender'] or '')[1])
    from app.services.sdc_atlas_delivery import sender
    data['sender_address'] = sender()
    data['reply_address'] = receiving_address()
    for key in ('fields','warnings'):
        data[key] = json.loads(data[key])
    if data['fields'].get('mail_signal')=='promotion':
        data['reply_recipient']=''
    if data['kind']=='Expense receipt' and not data['fields'].get('payment_method'):
        from app.services.mail_finance import instrument
        brand,digits,_=instrument(data['body'])
        if digits:data['fields']['payment_method']=brand+' ••'+digits
    if data['kind']=='Statement':
        from app.services.statement_review import portal
        data['statement_portal']=portal(data['original_sender'] or data['sender'],data['subject'],data['body'])
    data['attachments'] = [dict(r) for r in db.execute('SELECT idx,name FROM originals WHERE ticket=? ORDER BY idx',(ident,))]
    return data


def retry_statement_workbooks(req):
    """Retry previously authorized automatic filings once after enabling Excel activity."""
    from app.services.mail_finance import process
    with database(req) as db:
        db.execute('BEGIN IMMEDIATE')
        todo=db.execute("""SELECT t.id,t.source,t.fields FROM tickets t
            WHERE t.state='Review' AND t.kind='Statement' AND COALESCE(t.reviewed_by,'')=''
              AND json_extract(t.fields,'$.auto_reason')='Choose the original statement attachment.'
              AND (json_extract(t.fields,'$.auto_intake')='pending' OR
                   (json_extract(t.fields,'$.auto_intake')='checked' AND json_extract(t.fields,'$.workbook_retry') IS NULL))
              AND EXISTS (SELECT 1 FROM originals o WHERE o.ticket=t.id AND lower(o.name) LIKE '%.xlsx')""").fetchall()
        for row in todo:
            fields=json.loads(row['fields'])
            fields.update(auto_intake='pending',workbook_retry=True)
            db.execute('UPDATE tickets SET fields=? WHERE id=?',(json.dumps(fields),row['id']))
    for row in todo:
        process(req,'sdc',row['source'])


def retry_meta_forwards(req, db):
    """Queue only untouched, previously verified Meta forwards inside the filing transaction."""
    items = []
    for row, prior, facts in list(meta_ad_receipts.retry_sources(db, req.app)):
        if evidence.wrong_company(row['subject']+'\n'+row['body']):
            continue
        _, kind, current, issues = draft(row['subject'], row['body'], row['sender'], '')
        if kind != 'Expense receipt' or issues or current.get('auto_reason') or any(
                current.get(k) != facts.get(k) for k in ('amount', 'date', 'reference', 'payment_method')):
            continue
        prior.update(facts, meta_retry=True, auto_intake='pending', atlas_forward=True)
        db.execute("UPDATE tickets SET fields=?, kind='Expense receipt' WHERE id=?",
                   (json.dumps(prior), row['id']))
        items.append((row['id'],))
        if len(items) == 20:
            break
    return items


def recover_meta_forwards(app):
    """Run a bounded local catch-up during Render startup, without sending mail or recording bill payments."""
    if os.getenv('RENDER') != 'true':
        return
    import logging
    from types import SimpleNamespace
    from app.services.mail_finance import process
    if not (Path(app.state.data_dir) / 'business_workspaces/sdc/atlas_inbox.sqlite').is_file():
        return
    try:
        process(SimpleNamespace(app=app, state=SimpleNamespace()), 'sdc', None, recover_meta=True)
    except Exception:
        logging.getLogger('uvicorn.error').warning('Atlas receipt retry deferred to inbox refresh')


def listing(req):
    sdc_spending.guard(req)
    retry_statement_workbooks(req)
    from app.services.mail_finance import process
    process(req, 'sdc', None, recover_meta=True)
    with database(req) as db:
        sdc_paid_receipts.refresh_pending(req,db)
        index=sdc_purchase_mail.refresh(req,db)
        rows = [dict(r) for r in db.execute("""SELECT id,version,subject,kind,state,received,original_sender,
            json_extract(fields,'$.mail_signal') AS mail_signal,json_extract(fields,'$.purchase_stage') AS purchase_stage,json_extract(fields,'$.tracking_number') AS tracking_number,
            json_extract(fields,'$.vendor_order_number') AS vendor_order_number,json_extract(fields,'$.purchase_link') AS link_json,
            COALESCE((SELECT folder FROM inbox_folders WHERE ticket=tickets.id),'') AS inbox_folder,
            json_extract(fields,'$.auto_filing.collection') AS filed_in,json_extract(fields,'$.po_number') AS po_number,json_extract(fields,'$.reference') AS reference,json_extract(fields,'$.vendor') AS vendor,json_extract(fields,'$.amount') AS amount,
            json_extract(fields,'$.payment_method') AS payment_method,json_extract(fields,'$.auto_reason') AS auto_reason,
            json_extract(fields,'$.meta_ad_receipt') AS meta_ad_receipt,
            json_extract(fields,'$.date') AS date,json_extract(fields,'$.purchase_notice') AS purchase_notice,
            (SELECT json_extract(r.data,'$.status') FROM replies r WHERE r.ticket=tickets.id) AS reply_status
            FROM tickets ORDER BY received DESC""")]
        # Any remaining historical suggestions are previews only.
        checks = {}
        suggestions = meta_ad_receipts.suggestions(db, checks=checks, app=req.app)
        for row in rows:
            if row['id'] in suggestions:
                row.update(kind='Expense receipt', **suggestions[row['id']])
            elif row.pop('meta_ad_receipt'):
                row['meta_ad_receipt'] = True
                if row['state']=='Review':
                    row.update(meta_missing=meta_ad_receipts.missing_fields(row),meta_review_ready=False)
            elif row['id'] in checks:
                row['meta_check'] = checks[row['id']]
    for row in rows:
        raw=row.pop('link_json')
        if not raw or row['inbox_folder']=='Trash':
            continue
        if index.match(row)==json.loads(raw):
            row['purchase_link']=json.loads(raw)
            if row['purchase_notice'] and row['state']=='Review':
                row['state']='Linked PO'
        else:
            row['auto_reason']='The linked PO changed. Check the order.'
    pending = [r for r in rows if r['kind']=='Expense receipt' and r['state']=='Review'
               and not r['filed_in'] and r['inbox_folder'] in ('','Inbox')]
    if pending:
        by_amount = {}
        for entry in sdc_spending.overview(req,period='all')['items']:
            by_amount.setdefault(sdc_spending.money(entry.get('amount')),[]).append(entry)
        for row in pending:
            amount = sdc_spending.money(str(row.get('amount') or '').replace(',',''))
            matches = sdc_paid_receipts.matches(req,row,by_amount.get(amount,[]))
            row['expense_match_count'] = len(matches)
            row['expense_reference_match'] = any(m['exact'] for m in matches)
    address = receiving_address()
    return dict(items=rows, receiving_address=address if os.getenv('PDS_INBOUND_WEBHOOK_SECRET') and os.getenv('RESEND_API_KEY') else '')


def file_ticket(req, ident, folder, version):
    sdc_spending.guard(req)
    with database(req) as db:
        db.execute('BEGIN IMMEDIATE')
        row = ticket(db, ident)
        if row['version'] != version:
            raise HTTPException(409, 'This ticket changed. Refresh before filing it.')
        db.execute('INSERT INTO inbox_folders(ticket,folder) VALUES(?,?) ON CONFLICT(ticket) DO UPDATE SET folder=excluded.folder',
                   (ident, folder))
        db.execute('UPDATE tickets SET version=version+1 WHERE id=?', (ident,))
        return ticket(db, ident)


def review(req, ident, payload):
    from app.routers import accounting_ledger as ledger
    sdc_spending.guard(req)
    with database(req) as db:
        db.execute('BEGIN IMMEDIATE')
        sdc_paid_receipts.refresh_pending(req,db)
        row = ticket(db,ident)
        if row['state'] != 'Review':
            return row
        if row['version'] != payload.version:
            raise HTTPException(409,'This ticket changed. Reopen it to review the latest fields.')
        kind = payload.kind
        if 'Payment notice' in (row['kind'], kind):
            if row['kind'] != kind or payload.action != 'complete':
                raise HTTPException(409, 'This card payment notice is for review only.')
            db.execute("DELETE FROM inbox_folders WHERE ticket=? AND folder='Inbox'", (ident,))
            db.execute("UPDATE tickets SET state='Reviewed',reviewed_by=?,version=version+1 WHERE id=?",
                       (str(req.state.auth_user['id']), ident))
            return ticket(db, ident)
        fields = {k:str(getattr(payload,k,'') or '').strip() for k in FIELDS}
        if re.search(r'(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)',fields['payment_method']):
            raise HTTPException(422,'Use only the card brand and masked ending.')
        state, record_id = 'Review', ''
        if payload.action == 'link_existing':
            candidates=sdc_paid_receipts.matches(req,fields) if kind=='Expense receipt' else []
            chosen=next((r for r in candidates if r['id']==payload.existing_id),None)
            if not chosen:
                raise HTTPException(409,'The expense match changed. Reopen the ticket and compare it again.')
            state, record_id = 'Linked expense', chosen['id']
        elif payload.action == 'file':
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
                data = {k:fields[k] for k in ('vendor','amount','category','date','reference','notes','payment_method')}
                data.update(expense_scope='business',request_id='atlas-'+sha256(source.encode()).hexdigest())
                from app.routers import workspaces
                with workspaces._lock:
                    candidates=sdc_paid_receipts.matches(req,fields)
                    if len(candidates)==1 and candidates[0]['exact']:
                        existing=candidates[0]
                        result={'item':{'id':existing['record_id'] or existing['id']}}
                        state='Linked expense'
                    else:
                        if any(r['exact'] for r in candidates) or candidates and not payload.separate_expense:
                            raise HTTPException(409,'A saved expense matches. Compare it before adding another charge.')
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
                             category=fields['category'] or 'Uncategorized',notes=fields['notes'],atlas_ticket_id=ident))
            state, record_id = ('Linked expense' if state=='Linked expense' else 'Filed'), result['item']['id']
        elif payload.action == 'complete':
            if kind in KINDS[:2]:
                raise HTTPException(422,'File the reviewed accounting document or save the draft.')
            state = 'Reviewed'
        if kind==row['kind']=='Inquiry':
            for key in ('auto_intake','direct_delivery','office_forward','reply_example','mail_signal'):
                if key in row['fields']:
                    fields[key]=row['fields'][key]
        if kind=='Inquiry' and row['fields'].get('purchase_notice'):
            for key in ('purchase_notice','purchase_link','purchase_stage','purchase_conflict','tracking_number','vendor_order_number','linked_by','auto_reason'):
                if key in row['fields']:
                    fields[key]=row['fields'][key]
            for key in ('vendor','po_number'):
                if row['fields'].get('purchase_link') or not fields[key]:
                    fields[key]=row['fields'].get(key,'')
        if state != 'Review':
            db.execute("DELETE FROM inbox_folders WHERE ticket=? AND folder='Inbox'",(ident,))
        db.execute('UPDATE tickets SET kind=?,fields=?,state=?,record_id=?,reviewed_by=?,version=version+1 WHERE id=?',
                   (kind,json.dumps(fields),state,record_id,str(req.state.auth_user['id']),ident))
        return ticket(db,ident)


RESUME = re.compile(r"(?:go back to|resume|return to|back to) (?:the |that |my )?(?:atlas |last |previous )?(?:ticket|inquiry|email|inbox conversation)")
REPLY = re.compile(r"(?:please )?(?:draft|write|prepare|show me|review) (?:me )?(?:a |the |that )?(?:quick |prepared )?(?:reply|response)(?: (?:for|to) (?:it|this|that|the selected)(?: one| email| inquiry| ticket)?)?")
SOURCE = re.compile(r"(?:which order is (?:it|this|that)(?: about)?|what(?:'s| is) (?:the source|this about|missing|the next step)|(?:show|check) (?:its|the) (?:source|order)|what should (?:i|we) ask for)")
TRACK = re.compile(r"(?:(?:actually|wait|no|please)[, ]+)?(leave out|omit|remove|include|add back|put back) (?:the |that )?tracking(?: number| info| details)?(?: (?:from|in) (?:the |that )?(?:reply|draft))?")
FINANCE = re.compile(r"(?:how much (?:did we|have we) (?:make|made|sell|sold|spend|spent|receive|received|bring in|brought in)(?: and (?:sell|sold|spend|spent|receive|received))?|(?:show(?: me)?|what (?:are|were)) (?:our |the )?(?:sales(?: and (?:spending|expenses))?|spending|expenses|cash received)) (?:for |in )?(this month|last month|this year|last year|all time|[12]\d{3}(?:-(?:0[1-9]|1[0-2]))?)")


def finance_reply(req, period):
    from datetime import timedelta
    from zoneinfo import ZoneInfo
    from app.services.sdc_accounting_overview import overview
    today = datetime.now(ZoneInfo('America/Los_Angeles')).date()
    if period in ('this month','last month') or '-' in period:
        month = (today.replace(day=1)-timedelta(days=1) if period=='last month' else today).strftime('%Y-%m') if 'month' in period else period
        filters, label = {'period':'month','month':month}, month
    elif period=='all time':
        filters, label = {'period':'all'}, 'All time'
    else:
        year = str(today.year-(period=='last year')) if 'year' in period else period
        filters, label = {'period':'year','year':year}, year
    summary = overview(req,**filters)['summary']
    lines=[label]
    for title,key in [('Net order sales','net_order_sales'),('Recorded expenses, net of refunds','net_expenses'),('Net cash received from customers','net_recorded_receipts')]:
        amount=summary[key]
        lines.append(title+' · '+('$'+amount if amount is not None else 'Needs review'))
    if summary['partial']:
        lines.append('Some source records need review.')
    return dict(workspace='sdc',read_only=True,matches=[],answer='\n'.join(lines),navigation=[
        dict(target='sdc_accounting',label='Review this period in Accounting',filters=filters)])


def mail_label(subject):
    title = re.sub(r'^(?:(?:re|fw|fwd)\s*:\s*)+', '', ' '.join((subject or '').split()), flags=re.I)
    return (title[:127] + '…' if len(title)>130 else title) or '(No subject)'


def chat(req, payload):
    from app.services.sdc_inquiry_review import preview
    from app.services import office_followups
    text = ' '.join(payload.message.casefold().replace('’',"'").split()).strip(' .!?')
    if re.search(r'\b(?:moses|pds|priority doors)\b',text):
        return None
    from app.services import statement_review
    statement_group=statement_review.breakdown_question(text)
    if statement_group or statement_review.REVIEW_QUESTION.fullmatch(text):
        return statement_review.chat_report(req,"sdc",statement_group)
    financial = FINANCE.fullmatch(text)
    period_revision = re.fullmatch(r"(?:actually[, ]+|sorry[, ]+|i meant |make that |what about |how about )(this month|last month|this year|last year|all time|[12]\d{3}(?:-(?:0[1-9]|1[0-2]))?)(?: instead)?",text)
    if financial or period_revision and getattr(req.state,'atlas_finance_active',False):
        period = (financial or period_revision)[1]
        return {**finance_reply(req,period),'atlas_finance_active':True}
    memory = dict(getattr(req.state,'atlas_mail_context',{}) or {})
    options = memory.get('options',getattr(req.state,'atlas_mail_links',[]))
    from app.services import office_purchase_chat as purchasing
    if (options or memory.get("purchase_search")) and purchasing.CANCEL.fullmatch(text):
        return dict(workspace='sdc',read_only=True,matches=[],navigation=[],atlas_mail_context={'cancelled':True},
                    answer='Cleared the inbox selection. No messages changed.')
    order_query=purchasing.query(text, 'sdc')
    another=purchasing.ANOTHER.fullmatch(text)
    order_query=purchasing.continuation(memory,another,purchasing.narrow(text)) or order_query
    order_followup=purchasing.FOLLOW.fullmatch(text)
    if order_query:
        sdc_spending.guard(req)
        title,items=purchasing.lookup(req,'sdc',listing(req)['items'],order_query)
        links=[dict(target='atlas_ticket',label=mail_label(r['subject']),case_id=r['id']) for r in items[:5]]
        details=[f"{n}. {purchasing.describe(row)} · {mail_label(row['subject'])}" for n,row in enumerate(items[:5],1)]
        return dict(workspace='sdc',read_only=True,matches=[],answer='\n'.join([title]+details),atlas_mail_links=links,
                    atlas_mail_context=dict(purchase_search=purchasing.remember(order_query),options=links,selected=0 if len(links)==1 else None,versions={r['id']:r['version'] for r in items[:5]}),
                    navigation=[*links,dict(target='atlas_inbox',label='Open Atlas Center',kind='')])
    waiting=office_followups.waiting(text,'sdc')
    page=office_followups.PAGE.fullmatch(text)
    if waiting or page and memory.get('pending_ids') and not memory.get('paused'):
        sdc_spending.guard(req)
        title,items,paging=office_followups.review_queue(listing(req)['items'],'sdc',memory,page)
        links=[dict(target='atlas_ticket',label=mail_label(r['subject']),case_id=r['id']) for r in items]
        details=[f"{i}. {l['label']}" for i,l in enumerate(links,1)]
        return dict(workspace='sdc',read_only=True,matches=[],answer='\n'.join([title]+details),
                    atlas_mail_context=dict(**paging,options=links,selected=0 if len(links)==1 else None,
                                            versions={r['id']:r['version'] for r in items}),
                    atlas_mail_links=links,navigation=[*links,dict(target='atlas_inbox',kind='Inquiry',label='Open inquiries')])
    index = memory.get('selected',0 if len(options)==1 else None)
    pick, draft_reply, source, tracking = (r.fullmatch(text) for r in (office_conversation.PICK,REPLY,SOURCE,TRACK))
    draft_reply = draft_reply or office_followups.SUGGEST.fullmatch(text)
    resume = RESUME.fullmatch(text)
    from app.services import reply_windows
    timing_question = reply_windows.CHAT.fullmatch(text)
    if ((memory.get('cancelled') or 'options' in memory and not options or memory.get('paused') and not resume)
            and (order_followup or pick or draft_reply or source or tracking or resume)):
        return dict(workspace='sdc',read_only=True,matches=[],navigation=[dict(target='atlas_inbox',label='Open Atlas Center')],
                    answer='Choose a ticket in Atlas Center first. No reply was prepared.')
    if (order_followup or timing_question or pick or draft_reply or source or tracking or resume) and options and (not memory.get('paused') or resume):
        sdc_spending.guard(req)
        if pick:
            index = office_conversation.selection(pick[1],index,len(options))
            draft_reply = draft_reply or pick[2]
        if index is None or not 0 <= index < len(options):
            return dict(workspace='sdc',read_only=True,matches=[],navigation=options,atlas_mail_context=memory,
                        answer='Choose a ticket from the last list first.' if index is None else 'That ticket is outside the last list.')
        selected = options[index]
        with database(req) as db:
            sdc_paid_receipts.refresh_payment_notices(db)
            row=ticket(db,selected['case_id'])
        old_version=memory.get('versions',{}).get(row['id'])
        if row.get('inbox_folder')=='Trash' or row['state']=='Trash':
            return dict(workspace='sdc',read_only=True,matches=[],navigation=[],atlas_mail_context={},
                        answer='This ticket is in Trash. Check Atlas Center before continuing.')
        if (draft_reply or tracking) and old_version is not None and old_version!=row['version']:
            return dict(workspace='sdc',read_only=True,matches=[],navigation=[selected],atlas_mail_context={},
                        answer='The message changed. Check the updated ticket before preparing a reply.')
        prefs=dict(memory.get('omit_tracking',{}))
        if tracking:
            prefs[row['id']] = tracking[1] in ('leave out','omit','remove')
        versions=dict(memory.get('versions',{}))
        versions[row['id']]=row['version']
        memory=dict(options=options,selected=index,omit_tracking=prefs,versions=versions,purchase_search=memory.get("purchase_search"),pending_ids=memory.get("pending_ids",[]),pending_offset=memory.get("pending_offset",0))
        link=dict(selected)
        fields=row['fields']
        title = mail_label(row['subject'])
        bits=[title,row['kind']+' · '+row['state']]
        if row['kind']=='Payment notice':
            link=dict(target='atlas_ticket', case_id=row['id'], label=title)
            bits.extend(value for value in (fields.get('vendor'), fields.get('date'),
                        '$'+fields['amount'] if fields.get('amount') else '') if value)
            bits.append('Check this payment against your card account. No reply or new expense is needed.')
        elif fields.get('mail_signal')=='promotion':
            bits.append('Possible promotion. Check the source before taking action.')
        elif order_followup or fields.get('purchase_notice') and not (source or tracking or draft_reply):
            info={**row, **fields}
            if fields.get('purchase_link') and sdc_purchase_mail.current(req,fields)!=fields['purchase_link']:
                info.pop('purchase_link',None)
                info['auto_reason']='The linked PO changed. Check the order.'
            bits.append(purchasing.followup(info))
        elif timing_question:
            bits.append(reply_windows.summarize(row, 'sdc'))
        elif draft_reply or source or tracking:
            suggestion=preview(req,row,prefs.get(row['id'],False))
            bits += [suggestion['evidence']]
            if not source or 'ask' in text or 'next step' in text or 'missing' in text:
                saved=row.get('reply') or {}
                if saved.get('body'):
                    body=saved['body']
                    bits+=['Saved reply · '+saved.get('status','Draft'),body if len(body)<=800 else body[:780].rstrip()+'… Open the ticket for the full reply.']
                    if tracking:
                        bits+=['Edit the saved wording in the ticket to apply this change.']
                else:
                    bits+=[suggestion['body']]
            link.update(label='Review reply · '+title,review_reply=True,omit_tracking=prefs.get(row['id'],False))
        else:
            bits.extend(label+value for label,value in [('Vendor · ',fields.get('vendor')),('Amount · $',fields.get('amount')),('Due · ',fields.get('due_date'))] if value)
        return dict(workspace='sdc',read_only=True,matches=[],atlas_mail_context=memory,atlas_mail_links=[link],navigation=[link],answer='\n'.join(bits))
    attention=re.fullmatch(r"(?:hey )?(?:atlas[, ]+)?what (?:still )?needs (?:my|our) attention(?: today| this morning)?",text)
    review_pile = attention or bool(re.search(r'\b(?:review pile|waiting (?:for|on) (?:me|us))\b',text))
    reviewed = bool(re.search(r'\b(?:reviewed (?:mail|emails?|messages?|inquiries)|(?:reviewed|archive) (?:bin|folder))\b',text))
    filed = re.fullmatch(r"(?:atlas[, ]+)?what (?:was|got) (?:filed automatically|automatically filed)",text) or re.search(r"\b(?:what (?:did (?:atlas|you)|has atlas) (?:already |automatically )?file|(?:show|list|check) (?:me )?(?:the )?(?:auto[ -]?filed|automatically filed)|filed by atlas)\b",text)
    mail_scope = re.search(r'\b(?:atlas cent(?:er|re)|inbox|mail|emails?|messages?)\b', text)
    trash = bool(re.search(r'\btrash(?:ed)?\b', text) and (mail_scope or re.fullmatch(r'(?:open|show|check) (?:my |the )?trash(?: folder| bin)?', text)))
    history = bool(mail_scope and re.search(r'\bhistory\b', text))
    folder_view = reviewed or review_pile or filed or trash or history
    open_view = filed or re.search(r"\b(?:show|open|check|find|search|list|review|take me|where|how many|what|anything|any|which|do (?:i|we) have|catch me up|pull up|walk me through)\b",text)
    if not open_view:
        return None
    if not folder_view and not re.search(r'\b(?:atlas cent(?:er|re)|inbox|forward(?:ed|ing)?|incoming mail|receipts?|supplier bills?|vendor bills?|accounts payable|accounting hub|unpaid bills?|bills? to (?:enter|input|review)|customer inquir(?:y|ies)|payment notices?)\b',text):
        return None
    sdc_spending.guard(req)
    if not folder_view and not re.search(r'\b(?:inbox|atlas cent(?:er|re)|forward(?:ed|ing)?|incoming|to review|to enter|to input|customer inquir(?:y|ies)|payment notices?)\b',text) and re.search(r'\b(?:open|take me|pull up)\b',text):
        target,label=('sdc_bills','Supplier bills') if 'payable' in text or 'bill' in text else ('sdc_expenses','Expenses') if 'receipt' in text else ('sdc_accounting','Accounting Hub')
        return dict(workspace='sdc',read_only=True,matches=[],navigation=[dict(target=target,label=label)],answer='Open '+label+' to review your saved SDC records.')
    data=listing(req)
    if re.search(r'\b(?:address|where .*forward|forward .*where)\b',text):
        answer='Forward SDC mail to '+data['receiving_address']+'. I’ll prepare it for review in Atlas Center.' if data['receiving_address'] else 'Receiving is awaiting configuration in Atlas Center.'
        return dict(workspace='sdc',read_only=True,matches=[],navigation=[dict(target='atlas_inbox',label='Open Atlas Center')],answer=answer)
    kind=next((label for pattern,label in (
        (r'\bpayment notices?\b','Payment notice'), (r'\bstatements?\b','Statement'),
        (r'\bbills?\b','Supplier bill'), (r'\b(?:receipts?|expenses?)\b','Expense receipt'),
        (r'\binquir(?:y|ies)\b','Inquiry')) if re.search(pattern,text)), '')
    query=re.search(r'\b(?:from|for) (?!review\b|me\b|approval\b|filing\b)(.{2,80}?)[.!?]*$',text)
    def in_queue(row):
        folder = row.get('inbox_folder')
        if trash:
            return folder == 'Trash'
        if folder == 'Trash':
            return False
        if history:
            return row['state']!='Review'
        if reviewed:
            return folder == 'Reviewed' or not folder and row['state'] == 'Reviewed'
        if filed:
            return bool(row.get('filed_in'))
        return folder == 'Inbox' or not folder and (row['state']=='Review' or row.get('reply_status') in ('Draft','Check delivery'))
    items=[r for r in data['items'] if in_queue(r) and (not kind or r['kind']==kind)]
    lookup = (re.search(r'\b(?:search|find|look up) (?:the |my )?(?:atlas center|inbox)(?: for)? (.+)$',text)
              or re.search(r'\b(?:search(?: for)?|find|look up) (.+?) in (?:the |my |our )?(?:inbox|atlas center)$', text))
    if lookup:
        query = lookup
    if query:
        needle=re.sub(r'\s+in (?:the |my |our )?(?:inbox|atlas center)$','',query[1]).strip()
        items=[r for r in items if all(word in ' '.join(str(r.get(k) or '') for k in ('subject','vendor','original_sender','reference','po_number')).casefold() for word in needle.split())]
    links=[dict(target='atlas_ticket',label=mail_label(r['subject']),case_id=r['id']) for r in items[:5]]
    label=kind.lower() if kind else 'ticket'
    if len(items)!=1:
        label='inquiries' if kind=='Inquiry' else label+'s'
    target='Trash' if trash else 'History' if history else 'Reviewed' if reviewed else 'Filed by Atlas' if filed else kind
    answer=f"{len(items)} {label} awaiting review."
    if (review_pile or filed) and items:
        from collections import Counter
        counts=Counter('Draft reply' if review_pile and r.get('reply_status')=='Draft' else r['kind'] for r in items)
        answer+='\n'+' · '.join(f'{k} × {v}' for k,v in counts.most_common())
    if target in ('Trash','History'):answer=f"{len(items)} {label} in {target}."
    if target=='Reviewed':answer=f"{len(items)} reviewed {label}."
    if target=='Filed by Atlas':answer=f"{len(items)} automatically filed {label}."
    if links:
        answer+='\n'+'\n'.join(str(i)+'. '+r['label'] for i,r in enumerate(links,1))
    return dict(workspace='sdc',read_only=True,matches=[],answer=answer,atlas_mail_links=links,atlas_mail_context=dict(options=links,selected=0 if len(links)==1 else None,versions={r['id']:r['version'] for r in items[:5]}),
                navigation=[*links,dict(target='atlas_inbox',label='Open Atlas Center',kind=target)])
