"""Follow accepted PDS invoices using verified Desktop balances and the issued PDF."""
from datetime import datetime, timezone, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo
from fastapi import HTTPException
import hashlib
import os
import re

from app.services import moses_pds_document_email as mail
from app.services import pds_desktop_directory as directory
from app.services import pds_desktop_numbers as numbers
from app.services import pds_quickbooks_bridge as qb
from app.services import pds_quickbooks_numbering as numbering

PACIFIC = ZoneInfo('America/Los_Angeles')
STOP = {'bounced', 'spam_complaint', 'failed', 'suppressed'}


def milestones(terms, sent):
    text = str(terms or '').strip().lower()
    if text in ('due on receipt', 'upon receipt', 'due upon receipt', 'net 0'):
        return [sent]
    match = re.fullmatch(r'net\s*(\d{1,3})(?:\s+days)?', text)
    if not match:
        return []
    days = int(match[1])
    offsets={days//2,days-2,days-1,days}
    return [sent+timedelta(days=i) for i in sorted(offsets) if i>0 or days==0 and i==0]


def ledger(request):
    return Path(request.app.state.data_dir) / 'pds_invoice_reminders.json'


def customer_policy(request, customer_id, enabled=None):
    if not customer_id or not any(c['id']==customer_id for c in request.app.state.crm_store.list_customers()):
        raise HTTPException(404,'Customer record unavailable.')
    path=ledger(request)
    if enabled is None:
        return qb._load(path)['items'].get('customer_opt_ins',{}).get(customer_id) is True
    with qb._lock(path):
        data=qb._load(path)
        choices=data['items'].setdefault('customer_opt_ins',{})
        if enabled:
            choices[customer_id]=True
        else:
            choices.pop(customer_id,None)
        qb._save(path,data)
    return enabled


def pause_invoice(request,number,paused):
    path=ledger(request)
    with qb._lock(path):
        data=qb._load(path)
        settings=data['items']
        exceptions=set(settings.get('paused_invoices',[]))
        if paused:
            exceptions.add(number)
        else:
            exceptions.discard(number)
            for key,company in settings.items():
                if re.fullmatch('[a-f0-9]{64}',key) and number in company.get('paused',[]):
                    company['paused'].remove(number)
        settings['paused_invoices']=sorted(exceptions)
        qb._save(path,data)


def accepted(request):
    path = mail._file(request)
    grouped = {}
    for action in mail._load(path):
        snap = action.get('snapshot') or {}
        number = snap.get('number', '')
        if (action.get('state') == 'sent' and snap.get('kind') == 'invoice' and
                snap.get('workspace') == 'pds' and qb.INVOICE_RE.fullmatch(number) and action.get('completed_at')):
            grouped.setdefault(number, []).append(action)
    for actions in grouped.values():
        actions.sort(key=lambda a:a['completed_at'])
    return grouped


def details(request, record, number, actions, config, now, ref, balance, party, choices):
    snap = actions[-1]['snapshot'] if actions else {}
    local_day = now.astimezone(PACIFIC).date()
    sent = datetime.fromisoformat(actions[0]['completed_at']).astimezone(PACIFIC).date() if actions else None
    store = request.app.state.documents_store
    doc = store.get_document(number + '.pdf') or {}
    customer_id=doc.get('customer_id') or ''
    dates = milestones(doc.get('terms'), sent) if sent else []
    due = dates[-1] if dates else None
    eligible = [day for day in dates if sent < day <= local_day]
    when = local_day if due and local_day > due else max(eligible, default=None)
    history = config.get('history', {}).get(number, {})
    paid_events=config.get('office_payments',{}).get(number,[])
    office_paid=bool(paid_events and paid_events[-1]['paid'])
    contacted_today=any(datetime.fromisoformat(h['at']).astimezone(PACIFIC).date()==local_day for h in history.values())
    if contacted_today:
        when=None
    next_day=local_day if when and str(when) not in history else next((d for d in dates if d>local_day),local_day+timedelta(days=1) if due else None)
    today=local_day
    r = dict(number=number, office_paid=office_paid, payment_history=paid_events, closed=office_paid, days_left=(next_day-today).days if next_day else None, customer_id=customer_id, customer_enabled=choices.get(customer_id) is True, customer=snap.get('customer') or doc.get('customer'), terms=doc.get('terms') or '',
             due_in=(due-local_day).days if due else None, invoice_date=doc.get("date") or str(sent or ""),
             sent=str(sent or ''), due=str(due or ''), balance=None, qb_number=ref.get('quickbooks_number',''),
             to=snap.get('to_recipients') or ([snap['to']] if snap.get('to') else []), cc=snap.get('cc_recipients') or [],
             history=sorted(history.values(), key=lambda h:h['at'], reverse=True), status='Office marked paid' if office_paid else 'Awaiting sync',
             next_date=str(next_day or ''),
             as_of='', paused=number in config.get('paused', []))
    if not (record and ref and party and balance and not balance.get('error') and balance.get('as_of') and
            ref.get('quickbooks_company_id') == balance.get('scope') == directory.company_scope(record)
            and balance.get('txn') == ref.get('quickbooks_record_id') and balance.get('reference') == r['qb_number']
            and party == balance.get('party') and balance.get('customer') == doc.get('customer_id')
            and numbers.source_hash('invoice',doc) == ref.get('source_hash')):
        return r, None
    amount = Decimal(str(balance['balance']))
    r.update(balance=str(amount), as_of=balance['as_of'], payments=balance.get('payments') or [])
    if amount <= 0:
        r.update(closed=True,status='Paid' if balance.get('settled_amount') and balance.get('payments') else 'No balance due',next_date='')
        return r, None
    if office_paid:
        return r,None
    if not due:
        r['status']='No email recorded' if not actions else 'Review terms'
        return r,None
    r['status']='Past due' if local_day>due else 'Due today' if local_day==due else 'Open'
    if now - datetime.fromisoformat(balance['as_of']) > timedelta(hours=24):
        r['status']='Refresh balance'
        return r,None
    if not r['customer_enabled'] or r['paused'] or not when or str(when) in history or any(h['state'] in ('Sending','Check delivery') for h in history.values()):
        return r,None
    return r, str(when)


def references(request, record):
    balances={r['number']:r for r in (record or {}).get('portal_invoices',{}).values()
              if r.get('scope') == directory.company_scope(record)}
    refs={k:r for k,r in numbering._references(request).items() if record and r.get("quickbooks_company_id")==directory.company_scope(record)}
    return refs, balances


def evaluate(request, record, number, actions, config, now, refs, balances, choices):
    b=balances.get(number,{})
    party=None
    if record and b.get('customer') and directory.database(request).exists():
        with directory.connection(request) as db:
            party=directory.link_row(db,directory.company_scope(record),'customers',b['customer'])
    return details(request,record,number,actions,config,now,refs.get('invoice:'+number,{}),b,party,choices)


def status(request,record):
    settings=qb._load(ledger(request))['items']
    config=dict(settings.get(directory.company_scope(record),{})) if record else {}
    config['paused']=set(config.get('paused',[])) | set(settings.get('paused_invoices',[]))
    refs,balances=references(request,record)
    now=datetime.now(timezone.utc)
    config['office_payments']=settings.get('office_payments',{})
    issued=accepted(request)
    for key in refs:
        if key.startswith('invoice:'):
            issued.setdefault(key.split(':',1)[1],[])
    rows=[evaluate(request,record,n,actions,config,now,refs,balances,settings.get('customer_opt_ins',{}))[0] for n,actions in issued.items()]
    events=mail._delivery_events(request,{h['provider_id'] for r in rows for h in r['history'] if h.get('provider_id')})
    for r in rows:
        for h in r['history']:
            h.update(events.get(h.get('provider_id'),{}))
    return dict(connected=bool(record), enabled=bool(config.get('enabled')),invoices=sorted(rows,key=lambda r:(r['due'] or '9999',r['number'])))


def configure(request,record,enabled):
    path=ledger(request)
    with qb._lock(path):
        data=qb._load(path)
        config=data['items'].setdefault(directory.company_scope(record),{})
        config['enabled']=enabled
        qb._save(path,data)


def send_after_sync(request,scope,number):
    from app.services import pds_qbwc as desktop
    from app.services.moses_email_transport import ready, send_resend_attachment, EmailNotSentError
    if os.getenv('MOSES_PDS_DOCUMENT_SEND_ENABLED','').lower()!='true' or qb._mode(request)!='desktop':
        return
    path=ledger(request)
    if not path.is_file():
        return
    with qb._lock(path):
        data=qb._load(path)
        config=data['items'].get(scope,{})
        marks=data['items'].get('office_payments',{}).get(number,[])
        if marks and marks[-1]['paid'] or number in data['items'].get('paused_invoices',[]):
            return
        if not config.get('enabled'):
            return
        record=qb._load(desktop._path(request))['items']
        if not record.get('verified_at') or record.get('origin')!=desktop._origin() or directory.company_scope(record)!=scope:
            return
        actions=accepted(request).get(number)
        if not actions:
            return
        now=datetime.now(timezone.utc)
        refs,balances=references(request,record)
        row,day=evaluate(request,record,number,actions,config,now,refs,balances,data['items'].get('customer_opt_ins',{}))
        if not day:
            return
        snap=actions[-1]['snapshot']
        events=mail._delivery_events(request,{a.get('provider_message_id') for a in actions}|
                                      {h.get('provider_id') for h in row['history']})
        if any(v['delivery_status'] in STOP for v in events.values()):
            return
        digest=snap.get('pdf_sha256','')
        if not re.fullmatch('[a-f0-9]{64}',digest):
            return
        original=request.app.state.documents_store.dir/(number+'.pdf')
        numbered=Path(request.app.state.data_dir)/'pds_desktop_pdfs'/(digest+'.pdf')
        content=next((raw for p in (original,numbered) if p.is_file() and p.stat().st_size<=10*1024*1024
                      and hashlib.sha256(raw:=p.read_bytes()).hexdigest()==digest),None)
        if not content or digest not in (refs['invoice:'+number].get('pdf_hash'),refs['invoice:'+number].get('numbered_pdf_sha256')):
            return
        ready(snap['from'])
        topic={'Past due':'Past due','Due today':'Due today','Open':'Upcoming due date'}[row['status']]
        timing = {'Past due': 'was due on '+row['due'], 'Due today': 'is due today',
                  'Open': 'is due on '+row['due']}[row['status']]
        message=dict(to=row['to'], cc=row['cc'], reply_to=snap['reply_to'],
                     subject=f"{topic} · PDS invoice {number} · QuickBooks #{row['qb_number']}",
                     text=(f"Hello,\n\nOur records show a remaining balance of ${row['balance']} on "
                           f"Priority Door Systems invoice {number} (QuickBooks #{row['qb_number']}). "
                           f"Payment {timing}. A copy of the invoice is attached.\n\n"
                           "If you’ve already sent payment, please reply with the payment date or reference "
                           "so our office can match it. Thank you.\n\nPriority Door Systems"))
        link=balances[number].get('pay_url')
        if link and re.fullmatch(r'https://connect\.intuit\.com/portal/app/CommerceNetwork/view/[A-Za-z0-9_-]+(?:\?[A-Za-z0-9_&=%.-]+)?',link):
            message['text']+='\n\nPay this invoice: '+link
        message['from']=snap['from']
        entry=dict(at=now.isoformat(),state='Sending',to=row['to'],cc=row['cc'],subject=message['subject'])
        config.setdefault('history',{}).setdefault(number,{})[day]=entry
        qb._save(path,data)
        key=hashlib.sha256(f'{scope}|{number}|{day}'.encode()).hexdigest()
        try:
            entry['provider_id']=send_resend_attachment(message,content,number+'.pdf','application/pdf',idempotency_key=key)
            entry['state']='Accepted'
        except EmailNotSentError:
            entry['state']='Not sent'
        except Exception:
            entry['state']='Check delivery'
        qb._save(path,data)

def mark_paid(request,number,paid):
    if not qb.INVOICE_RE.fullmatch(number) or not request.app.state.documents_store.get_document(number+'.pdf'):
        raise HTTPException(404,'Invoice unavailable.')
    actor=request.state.auth_user
    who=(actor.get('username') or actor.get('id')) if isinstance(actor,dict) else str(actor)
    path=ledger(request)
    with qb._lock(path):
        data=qb._load(path)
        events=data['items'].setdefault('office_payments',{}).setdefault(number,[])
        if bool(events and events[-1]['paid'])!=paid:
            events.append(dict(paid=paid,actor=who,at=datetime.now(timezone.utc).isoformat()))
            qb._save(path,data)

def record_manual(request, message, state):
    """Keep manually reviewed mail in the same daily ledger as automatic reminders."""
    from app.services import pds_desktop_references
    reminder = message['invoice_reminder']
    number, scope = reminder['number'], reminder['scope']
    path = ledger(request)
    with qb._lock(path):
        data = qb._load(path)
        if state == 'Sending':
            qb._admin(request, mutation=True)
            record = pds_desktop_references.profile(request)
            if not record or directory.company_scope(record) != scope:
                raise HTTPException(409, 'The linked QuickBooks company changed.')
            rows = status(request, record)['invoices']
            row = next((r for r in rows if r['number'] == number), None)
            if not row or row['closed'] or row['qb_number'] != reminder['reference']:
                raise HTTPException(409, 'Refresh the invoice before sending a reminder.')
            current, reference = numbers.invoice_attachment(request, number + '.pdf')
            if reference != reminder['reference'] or not any(
                a['sha256'] == numbers.digest(current.read_bytes()) for a in message['attachments']
            ):
                raise HTTPException(409, 'The verified invoice must be attached.')
        history = data['items'].setdefault(scope, {}).setdefault('history', {}).setdefault(number, {})
        history['manual-' + message['id']] = dict(
            at=datetime.now(timezone.utc).isoformat(), state=state, subject=message['subject'],
            to=message['to'], cc=message['cc'], provider_id=message.get('provider_id', '')
        )
        qb._save(path, data)
