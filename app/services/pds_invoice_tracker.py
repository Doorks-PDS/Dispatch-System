"""Follow accepted PDS invoices using verified Desktop balances and the issued PDF."""
from datetime import date, datetime, timezone, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo
from fastapi import HTTPException
import hashlib
import logging
import os
import re

from app.services.pds_invoice_purpose import is_invoice_copy
from app.services import pds_mail_routing as routing
from app.services import pds_reminder_schedule as schedule
from app.services.invoice_terms import payment_days
from app.services import moses_pds_document_email as mail
from app.services import pds_desktop_directory as directory
from app.services import pds_desktop_numbers as numbers
from app.services import pds_quickbooks_bridge as qb
from app.services import pds_quickbooks_numbering as numbering

PACIFIC = ZoneInfo('America/Los_Angeles')
STOP = {'bounced', 'spam_complaint', 'failed', 'suppressed', 'delivery_delayed'}


def milestones(terms, sent):
    days = payment_days(terms)
    if days is None:
        return []
    return schedule.reminder_dates(sent, sent + timedelta(days=days))


def ledger(request):
    return Path(request.app.state.data_dir) / 'pds_invoice_reminders.json'


def _retired_numbers(request):
    # The office archives the local PDF and atomically retires the JS number.
    # A delivery receipt, previous balance or verified reference can outlive it.
    # Read only the snapshot. Never acquire a document lock inside the reminder lock.
    index = request.app.state.documents_store._load()
    return {str(n).strip().upper() for n in index.get("retired_invoice_numbers", [])}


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
        if (action.get('state') == 'sent' and snap.get('kind') == 'invoice' and not is_invoice_copy(snap) and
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
    selected=config.get('invoice_customers',{}).get(number)
    # Keep the actual issued recipients, including any site-specific override.
    # An explicit billing link or a local invoice with no delivery uses saved AP.
    addresses=snap.get('to_recipients') or snap.get('to') or ''
    if selected or (not addresses and customer_id):
        crm=getattr(request.app.state,'crm_store',None)
        accounts=config.get('_billing_accounts')
        if accounts is None:
            accounts={c['id']:c for c in crm.list_customers()} if crm else {}
        customer=accounts.get(selected or customer_id,{})
        if selected:
            customer_id=customer.get('id','')
        addresses=customer.get('invoice_email') or ''
    try:
        recipients=mail._mailboxes(addresses,field='To')
    except HTTPException:
        recipients=[]
    from app.services.pds_receivable_terms import invoice_basis, reconcile
    basis, stale_copy = invoice_basis(doc, snap, sent)
    dates = milestones(doc.get('terms'), basis) if basis else []
    due = dates[-1] if dates else None
    history = config.get('history', {}).get(number, {})
    paid_events=config.get('office_payments',{}).get(number,[])
    office_paid=bool(paid_events and paid_events[-1]['paid'])
    last_invoice = datetime.fromisoformat(actions[-1]['completed_at']).astimezone(PACIFIC).date() if actions else None
    next_day = schedule.next_contact(dates, local_day, history.values(), last_invoice) if sent else None
    when = local_day if next_day == local_day else None
    today=local_day
    r = dict(number=number, office_paid=office_paid, payment_history=paid_events, closed=office_paid, days_left=(next_day-today).days if next_day else None, customer_id=customer_id, customer_enabled=choices.get(customer_id) is True, customer=snap.get('customer') or doc.get('customer'), terms=doc.get('terms') or '',
             job_id=doc.get('job_id') or '', job_number=doc.get('job_number') or '', po_number=doc.get('po_number') or '',
             source_estimate=doc.get('source_estimate_number') or '',
             external_estimate_id=doc.get('external_estimate_id') or '',
             external_estimate_number=doc.get('external_estimate_number') or '', jobsite=doc.get('service_address') or '',
             due_in=(due-local_day).days if due else None, invoice_date=doc.get("date") or str(sent or ""),
             sent=str(sent or ''), due=str(due or ''), balance=None, qb_number=ref.get('quickbooks_number',''),
             to=recipients, cc=routing.reminder_copies(recipients),
             history=sorted(history.values(), key=lambda h:h['at'], reverse=True), status='Office marked paid' if office_paid else 'Awaiting sync',
             next_date=str(next_day or ''),
             as_of='', paused=number in config.get('paused', []))
    changed_source = bool(ref.get('source_hash') and numbers.source_hash('invoice',doc) != ref['source_hash'])
    reconcile(r, balance, stale_copy, changed_source)
    if not (record and ref and party and balance and not balance.get('error') and balance.get('as_of') and
            ref.get('quickbooks_company_id') == balance.get('scope') == directory.company_scope(record)
            and balance.get('txn') == ref.get('quickbooks_record_id') and balance.get('reference') == r['qb_number']
            and party == balance.get('party') and balance.get('customer') == customer_id
            and numbers.source_hash('invoice',doc) == ref.get('source_hash')):
        return r, None
    amount = Decimal(str(balance['balance']))
    r.update(balance=str(amount), as_of=balance['as_of'], payments=balance.get('payments') or [])
    from app.services.pds_desktop_masters import INVOICE_PAY_URL
    link = balance.get('pay_url') or ''
    if amount > 0 and INVOICE_PAY_URL.fullmatch(link):
        r['payment_url'] = link
    if amount <= 0:
        r.update(closed=True,status='Paid' if balance.get('settled_amount') and balance.get('payments') else 'No balance due',next_date='')
        return r, None
    if office_paid:
        return r,None
    if r.get('terms_review'):
        r.pop('payment_url',None)
        return r,None
    if not sent:
        r['status']='No email recorded'
        return r,None
    if not due:
        r['status']='No email recorded' if not actions else 'Review terms'
        return r,None
    r['status']='Past due' if local_day>due else 'Due today' if local_day==due else 'Open'
    if not schedule.fresh_balance(balance['as_of'], now):
        r['status']='Refresh balance'
        return r,None
    if not r['to'] or not r['customer_enabled'] or r['paused'] or not when or str(when) in history or any(h['state'] in ('Sending','Check delivery') for h in history.values()):
        return r,None
    return r, str(when)


def references(request, record):
    balances={r['number']:r for r in (record or {}).get('portal_invoices',{}).values()
              if r.get('scope') == directory.company_scope(record)}
    refs={k:r for k,r in numbering._references(request).items() if record and r.get("quickbooks_company_id")==directory.company_scope(record)}
    from app.services.pds_native_receivables import linked_amounts
    remote=linked_amounts(request,record)
    for n,header in remote.items():
        balances[n]=dict(balances.get(n,{}),desktop_header=header)
    if record:
        from app.services.pds_desktop_invoice_terms import summary
        for number, sync in summary(record).items():
            balances[number]=dict(balances.get(number,{}),terms_sync=sync)
    return refs, balances


def evaluate(request, record, number, actions, config, now, refs, balances, choices):
    b=balances.get(number,{})
    party=None
    if record and b.get('customer') and directory.database(request).exists():
        with directory.connection(request) as db:
            party=directory.link_row(db,directory.company_scope(record),'customers',b['customer'])
    row,day=details(request,record,number,actions,config,now,refs.get('invoice:'+number,{}),b,party,choices)
    header=b.get('desktop_header')
    if header:
        changed_identity = ((header.get('customer_list_id') and (party or b.get('party')) and
                             header['customer_list_id'] != (party or b['party']))
                            or (header.get('txn') and b.get('txn') and header['txn'] != b['txn']))
        if header.get('missing') or changed_identity:
            reason = 'Missing from QuickBooks · review' if header.get('missing') else 'Review QuickBooks invoice link'
            row.update(status=reason,sync_review=True,balance=None,next_date='',days_left=None,closed=bool(row.get('office_paid')))
            row.pop('payments',None)
            row.pop('payment_url',None)
            return row,None
        row.update(document_total=header['total'],qb_number=header['qb_number'],po_number=header.get('po_number') or row.get('po_number',''))
        if not b.get('as_of') or header['as_of']>=b['as_of']:
            changed=row.get('balance') is None or Decimal(str(row['balance']))!=Decimal(header['balance'])
            # One Desktop invoice can appear in both reads. Replace, never append,
            # and retire old applications when a payment has been reversed.
            if 'payments' not in header and changed:
                row.pop('payments',None)
            elif 'payments' in header:
                row['payments']=header['payments']
            if header.get('due') and header['due']!=row.get('due'):
                if not row.get('due') and not row.get('terms_review'):
                    due=date.fromisoformat(header['due'])
                    row.update(due=header['due'],due_in=(due-now.astimezone(PACIFIC).date()).days)
                changed=True
            row.update(balance=header['balance'],as_of=header['as_of'])
            if Decimal(header['balance'])<=0:
                from app.services.pds_native_receivables import paid_in_full
                paid = paid_in_full(dict(header,payments=row.get('payments')))
                row.update(status='Paid' if paid else 'No balance due',closed=True,next_date='',days_left=None)
                row.pop('payment_url',None)
                return row,None
            if getattr(request.app.state,'documents_store',None):
                from app.services.pds_open_work_value import native_total
                printed_total=native_total(request.app.state.documents_store.get_document(number+'.pdf') or {})
                if printed_total is not None and Decimal(str(printed_total))!=Decimal(header['total']):
                    changed=True
            if changed:
                row.update(sync_review=True,status='Office marked paid' if row.get('office_paid') else 'Review invoice terms' if row.get('terms_review') else 'Review updated invoice',closed=bool(row.get('office_paid')),next_date='',days_left=None)
                row.pop('payment_url',None)
                return row,None
    return row,day


def link_estimates(rows, documents, jobs):
    from collections import defaultdict
    from app.services.pds_open_work_value import native_total
    jobs_by_number = defaultdict(list)
    for job in jobs:
        if job.get('job_number') and job.get('id'):
            jobs_by_number[str(job['job_number']).strip()].append(job)

    def saved_job(doc):
        if doc.get('job_id'):
            return doc['job_id']
        matches = jobs_by_number.get(str(doc.get('job_number') or '').strip(), ())
        if len(matches) == 1:
            job = matches[0]
            if doc.get('customer_id') and job.get('customer_id'):
                return job['id'] if doc['customer_id'] == job['customer_id'] else ''
            name = str(doc.get('customer') or '').strip().casefold()
            if name and name == str(job.get('customer') or '').strip().casefold():
                return job['id']
        return ''

    by_job, by_number = defaultdict(list), {}
    for doc in documents:
        number = str(doc.get('number') or '')
        if (doc.get('type') != 'estimate' or doc.get('platform') not in (None, '', 'pds')
                or not re.fullmatch(r'RE[0-9]+', number) or doc.get('filename') != number + '.pdf'):
            continue
        by_number[number] = doc
        job_id = saved_job(doc)
        if job_id:
            by_job[job_id].append(doc)
    for row in rows:
        row['job_id'] = saved_job(row)
        source = row['source_estimate']
        candidates = list(by_job.get(row['job_id'], ()))
        if source in by_number and by_number[source] not in candidates:
            candidates.append(by_number[source])
        row['estimates'] = []
        for doc in candidates:
            if row['customer_id'] and doc.get('customer_id'):
                same_customer = row['customer_id'] == doc['customer_id']
            else:
                name = (doc.get('customer') or '').strip().casefold()
                same_customer = bool(name and name == (row['customer'] or '').strip().casefold())
            if same_customer:
                row['estimates'].append(dict(number=doc['number'], total=native_total(doc),
                                             source=doc['number'] == source))



def _issued_pdf(request, number, snapshot, reference):
    """Only reuse the exact file in both the recorded delivery and the Desktop link."""
    digest = snapshot.get('pdf_sha256') or ''
    if (not qb.INVOICE_RE.fullmatch(number) or not re.fullmatch('[a-f0-9]{64}', digest)
            or digest not in (reference.get('pdf_hash'), reference.get('numbered_pdf_sha256'))):
        return None
    original = request.app.state.documents_store.dir / (number+'.pdf')
    numbered = Path(request.app.state.data_dir) / 'pds_desktop_pdfs' / (digest+'.pdf')
    for path in (original, numbered):
        try:
            if path.is_file() and path.stat().st_size <= 10*1024*1024:
                content = path.read_bytes()
                if content.startswith(b'%PDF') and hashlib.sha256(content).hexdigest() == digest:
                    return content
        except OSError:
            continue
    return None


_HOLD_MESSAGES = {
    'revised_terms': 'Review the revised terms and due date.',
    'sync': 'Review the changed invoice in QuickBooks Hub.',
    'link': 'Check the invoice number and link in QuickBooks Hub.',
    'balance': 'Run Web Connector to verify the current balance.',
    'not_sent': 'Send the invoice through Doorks first.',
    'email': 'Check the customer’s invoice email.',
    'dates': 'Review payment terms and invoice dates.',
    'pending_delivery': 'Confirm the last reminder delivery before sending again.',
    'delivery': 'Check the email and delivery history before sending again.',
    'connection': 'Check the QuickBooks Desktop connection.',
    'sending_off': 'Ask an admin to enable document email delivery.',
    'settings': 'Ask an admin to check QuickBooks and Moses email settings.',
    'pdf': 'Verify the sent invoice PDF and its QuickBooks link.',
}


def _automatic_hold(row, actions, events):
    if row.get('terms_review'):
        return _HOLD_MESSAGES['revised_terms']
    if row.get('sync_review'):
        return _HOLD_MESSAGES['sync']
    if not row.get('qb_number'):
        return _HOLD_MESSAGES['link']
    if row.get('status') == 'Refresh balance' or row.get('balance') is None:
        return _HOLD_MESSAGES['balance']
    if not row.get('desktop') and not actions:
        return _HOLD_MESSAGES['not_sent']
    if not row.get('to'):
        return _HOLD_MESSAGES['email']
    if not row.get('next_date'):
        return _HOLD_MESSAGES['dates']
    history = row['history']
    if any(h['state'] in ('Check delivery', 'Sending') for h in history):
        return _HOLD_MESSAGES['pending_delivery']
    if any(h.get('delivery_status') in STOP for h in history) or any(
            events.get(action.get('provider_message_id'), {}).get('delivery_status') in STOP
            for action in actions):
        return _HOLD_MESSAGES['delivery']
    return ''


def _annotate_reminders(request, rows, config, issued=None, refs=None):
    """Explain actual holds alongside the opt-in switch, without making any sends."""
    if not rows:
        return
    from app.services import moses_email_transport as transport
    issued = issued or {}
    refs = refs or {}
    ids = {h['provider_id'] for row in rows for h in row['history'] if h.get('provider_id')}
    ids.update(a['provider_message_id'] for group in issued.values() for a in group if a.get('provider_message_id'))
    events = mail._delivery_events(request, ids)
    service = ''
    if config.get('enabled'):
        try:
            if qb._mode(request) != 'desktop':
                service = _HOLD_MESSAGES['connection']
            elif os.getenv('MOSES_PDS_DOCUMENT_SEND_ENABLED', '').lower() != 'true':
                service = _HOLD_MESSAGES['sending_off']
            else:
                transport.ready(routing.MOSES)
        except HTTPException:
            service = _HOLD_MESSAGES['settings']
    for row in rows:
        for entry in row['history']:
            entry.update(events.get(entry.get('provider_id'), {}))
        if row['closed'] or not config.get('enabled') or row['paused'] or not row['customer_enabled']:
            continue
        number = row['number']
        actions = issued.get(number, [])
        reason = _automatic_hold(row, actions, events) or service
        if not reason and not row.get('desktop') and row['days_left'] == 0:
            if not _issued_pdf(request, number, actions[-1]['snapshot'], refs.get('invoice:'+number, {})):
                reason = _HOLD_MESSAGES['pdf']
        if reason:
            row['automatic_hold'] = reason


def status(request,record):
    settings=qb._load(ledger(request))['items']
    config=dict(settings.get(directory.company_scope(record),{})) if record else {}
    config['paused']=set(config.get('paused',[])) | set(settings.get('paused_invoices',[]))
    refs,balances=references(request,record)
    now=datetime.now(timezone.utc)
    config['office_payments']=settings.get('office_payments',{})
    issued=accepted(request)
    from app.services.pds_native_receivables import START
    indexed=request.app.state.documents_store.list_indexed_documents()
    local={}
    for doc in indexed:
        n=doc.get("number","")
        if doc.get("type")!="invoice" or doc.get("platform") not in (None,"","pds") or not qb.INVOICE_RE.fullmatch(n) or doc.get("filename")!=n+".pdf":
            continue
        try:
            created=datetime.fromisoformat(doc.get("created_at") or doc.get("date") or "")
            day=(created.astimezone(PACIFIC) if created.tzinfo else created).date()
        except (ValueError,TypeError):
            continue
        if day>=START:
            local[n]=doc
            issued.setdefault(n,[])
    for key in refs:
        if key.startswith('invoice:'):
            issued.setdefault(key.split(':',1)[1],[])
    retired = _retired_numbers(request)
    crm=getattr(request.app.state,'crm_store',None)
    if crm and issued:
        config['_billing_accounts']={c['id']:c for c in crm.list_customers()}
    rows=[evaluate(request,record,n,actions,config,now,refs,balances,settings.get('customer_opt_ins',{}))[0]
          for n,actions in issued.items() if n.upper() not in retired]
    from app.services.pds_open_work_value import native_total
    from app.services.invoice_terms import due_date
    from app.services import pds_moses_batch as board
    uploads = board.read_packet(board.upload_log(request)) if local else {}
    for row in rows:
        doc=local.get(row["number"])
        if doc:
            row["local_receivable"]=True
            row.setdefault("document_total",native_total(doc))
            # Previewing an email reserves a PDF number. Keep it discoverable
            # without counting it as issued or starting the collection clock.
            if not (row["sent"] or row["qb_number"] or row["closed"]):
                events = uploads.get("invoice/"+row["number"], [])
                if not (events and events[-1].get("uploaded") and events[-1].get("version")==board.signature(doc)):
                    row.update(awaiting_issue=True, status="Not sent", next_date="", days_left=None)
            if not row["due"]:
                row["due"]=str(due_date(doc.get("terms"),doc.get("date")) or "")
                if row["due"]:
                    row["due_in"]=(date.fromisoformat(row["due"])-now.astimezone(PACIFIC).date()).days
            if row.get("awaiting_issue"):
                row["due_in"] = None
    if rows:
        calendar = getattr(request.app.state, 'calendar_store', None)
        link_estimates(rows, request.app.state.documents_store.list_indexed_documents(), calendar.list_jobs() if calendar else [])
    _annotate_reminders(request, rows, config, issued, refs)
    return dict(connected=bool(record), enabled=bool(config.get('enabled')),invoices=sorted(rows,key=lambda r:(r['due'] or '9999',r['number'])))


def configure(request,record,enabled):
    path=ledger(request)
    with qb._lock(path):
        data=qb._load(path)
        config=data['items'].setdefault(directory.company_scope(record),{})
        config['enabled']=enabled
        qb._save(path,data)


def imported_rows(request, record, settings=None):
    from app.services.pds_native_receivables import tracker_rows
    display = settings is None
    if display:
        settings = qb._load(ledger(request))['items']
    rows = tracker_rows(request, record, settings, datetime.now(timezone.utc))
    if display and rows:
        _annotate_reminders(request, rows, settings.get(directory.company_scope(record), {}))
    return rows


def imported_invoice(request, number, record=None):
    from app.services.pds_desktop_references import profile
    row = next((r for r in imported_rows(request, record or profile(request)) if r['number']==number), None)
    if not row:
        raise HTTPException(404, 'Refresh Accounts Receivable and select the invoice again.')
    return row


def reminder_snapshot(row):
    fields = {k:row.get(k) for k in ('customer_id','customer','balance','due','due_in','status','to','cc',
                                     'payment_url','customer_list_id','invoice_date')}
    # If someone else sent a reminder while this draft was open, review again.
    fields['last_contact'] = next((h['at'] for h in row.get('history',[]) if h['state']!='Not sent'), '')
    return fields


def check_imported_reminder(row, *, manual=False):
    if row['closed'] or Decimal(str(row['balance'])) <= 0:
        raise HTTPException(409, 'This invoice is paid or closed. Refresh Accounts Receivable.')
    if not row['qb_number']:
        raise HTTPException(409, 'Add an invoice number in QuickBooks, then run Web Connector.')
    if row['status']=='Refresh balance':
        raise HTTPException(409, 'A balance verified within 24 hours is required. Run Web Connector, then refresh Accounts Receivable.')
    if not row['customer_id']:
        raise HTTPException(409, 'Choose “Link a QuickBooks customer” on this invoice and save the billing customer.')
    if not manual and not row['to']:
        raise HTTPException(409, 'Save a valid invoice email on the billing customer to enable automatic reminders.')


def check_manual_reminder(row):
    if row.get('terms_review'):
        raise HTTPException(409, 'Check the QuickBooks terms and reissue the corrected invoice before reminding the customer.')
    if row.get('desktop'):
        check_imported_reminder(row,manual=True)
    elif row['closed']:
        raise HTTPException(409, 'This invoice is paid or closed. Refresh Accounts Receivable.')
    elif not row['qb_number'] or row.get('sync_review'):
        raise HTTPException(409, 'Review this invoice in the QuickBooks Hub and sync the linked PDF before sending.')
    if any(h['state'] in ('Sending','Check delivery') for h in row['history']):
        raise HTTPException(409,'Review the previous reminder delivery before sending again.')


def reminder_copy(row):
    from app.services.pds_reminder_email import reminder_copy as render
    return render(row)


def reminder_html(row, text=None):
    from app.services.pds_reminder_email import reminder_html as render
    return render(row, text)


REMINDER_HOUR = schedule.FIRST_HOUR
from app.services.pds_mail_routing import REMINDER_COPIES as OFFICE_COPIES


def morning_batch(request):
    """Read the last verified Desktop balances even if no connector session is open at seven."""
    from app.services import pds_qbwc as desktop
    if os.getenv('MOSES_PDS_DOCUMENT_SEND_ENABLED', '').lower() != 'true' or not ledger(request).is_file():
        return
    if not schedule.in_window(datetime.now(timezone.utc)) or qb._mode(request) != 'desktop':
        return
    record = qb._load(desktop._path(request))['items']
    if not record.get('verified_at') or not desktop._origin() or record.get('origin') != desktop._origin():
        return
    scope = directory.company_scope(record)
    settings = qb._load(ledger(request))['items']
    if not settings.get(scope, {}).get('enabled') or not any(settings.get('customer_opt_ins', {}).values()):
        return
    _, balances = references(request, record)
    retired = _retired_numbers(request)
    attempted = 0
    for number, balance in balances.items():
        if number.upper() in retired:
            continue
        # Skip unrelated balances before re-opening the verified ledgers per candidate.
        customer = balance.get('customer')
        if customer and not settings['customer_opt_ins'].get(customer):
            continue
        now = datetime.now(timezone.utc)
        if attempted >= schedule.MAX_ATTEMPTS or not schedule.in_window(now):
            return
        try:
            if balance.get('as_of') and not schedule.fresh_balance(balance['as_of'], now):
                continue
            if balance.get('balance') is not None and Decimal(str(balance['balance'])) <= 0:
                continue
            if balance.get('error') or number in settings.get('paused_invoices', []):
                continue
            events = settings.get('office_payments', {}).get(number, [])
            history = settings[scope].get('history', {}).get(number, {})
            if (events and events[-1]['paid']) or str(now.astimezone(PACIFIC).date()) in history:
                continue
            if _send_due_invoice(request, scope, number):
                attempted += 1
        except Exception:
            logging.getLogger(__name__).exception("Automatic reminder review failed for %s", number)

    for row in imported_rows(request, record, settings):
        if attempted >= schedule.MAX_ATTEMPTS or not schedule.in_window(datetime.now(timezone.utc)):
            return
        if (row['customer_enabled'] and not row['paused'] and row['days_left']==0
                and row['status']!='Refresh balance' and row['to'] and row['qb_number']):
            try:
                if send_imported_due(request, scope, row['number']):
                    attempted += 1
            except Exception:
                logging.getLogger(__name__).exception("Desktop invoice reminder review failed")


def send_imported_due(request, scope, number):
    from app.services import moses_email_transport as transport, pds_qbwc as desktop
    path=ledger(request)
    with qb._lock(path):
        data=qb._load(path)
        config=data['items'].get(scope,{})
        record=qb._load(desktop._path(request))['items']
        if not config.get('enabled') or not record.get('verified_at') or record.get('origin')!=desktop._origin() or directory.company_scope(record)!=scope:
            return
        row=next((r for r in imported_rows(request,record,data['items']) if r['number']==number),None)
        if not row or row.get('terms_review') or row['closed'] or row['paused'] or not row['customer_enabled'] or row['days_left']!=0 or not row['to'] or not row['qb_number'] or row['status']=='Refresh balance':
            return
        if any(h['state'] in ('Check delivery','Sending') for h in row['history']):
            return
        events=mail._delivery_events(request,{h['provider_id'] for h in row['history'] if h.get('provider_id')})
        if any(v['delivery_status'] in STOP for v in events.values()):
            return
        sender=routing.MOSES
        transport.ready(sender)
        subject,body=reminder_copy(row)
        cc=routing.reminder_copies(row['to'])
        message=dict(to=row['to'],cc=cc,subject=subject,text=body,html=reminder_html(row),reply_to=routing.MOSES)
        message['from']=sender
        entry=dict(at=datetime.now(timezone.utc).isoformat(),state='Sending',subject=subject,to=row['to'],cc=cc)
        history=config.setdefault('history',{}).setdefault(number,{})
        day=row['next_date']
        if day in history or not schedule.reserve(config, datetime.now(timezone.utc)):
            return
        history[day]=entry
        qb._save(path,data)
        try:
            key=hashlib.sha256(f'{scope}|{number}|{day}'.encode()).hexdigest()
            entry['provider_id']=transport.send_resend(message,idempotency_key=key)
            entry['state']='Accepted'
        except transport.EmailNotSentError:
            entry['state']='Not sent'
        except Exception:
            entry['state']='Check delivery'
        qb._save(path,data)
        return True


def seconds_until_morning(now):
    local = now.astimezone(PACIFIC)
    target = local.replace(hour=REMINDER_HOUR, minute=0, second=0, microsecond=0)
    if target <= local:
        target += timedelta(days=1)
    return (target.astimezone(timezone.utc) - now.astimezone(timezone.utc)).total_seconds()


def _reminder_counts(request):
    """A counts-only snapshot. Use the tracker's own decisions without scheduling work."""
    from collections import Counter
    from types import SimpleNamespace
    from app.services import pds_qbwc, pds_desktop_references

    record = pds_desktop_references.company_profile(request)
    if not record or not pds_qbwc._origin():
        return {'verified': 0}

    # The normal calendar and CRM list methods can backfill legacy records.
    # The reminder decision needs no job links, and only the stored customer data.
    state = request.app.state
    crm = state.crm_store
    accounts = crm._load_items(crm.customers_path)
    index = state.documents_store._load()
    documents = {doc.get('filename'): doc for doc in reversed(index['items'])}
    snapshot = SimpleNamespace(
        data_dir=state.data_dir,
        crm_store=SimpleNamespace(list_customers=lambda: accounts),
        documents_store=SimpleNamespace(dir=state.documents_store.dir, _load=lambda: index,
                                        list_indexed_documents=lambda: index['items'], get_document=documents.get))
    reader = SimpleNamespace(app=SimpleNamespace(state=snapshot), _read_only_report=True)
    report = status(reader, record)
    local = report['invoices']
    desktop = imported_rows(reader, record)
    counts = Counter(verified=1, enabled=int(report['enabled']), local=len(local), desktop=len(desktop),
                     closed=0, paused=0, off=0, clear=0, held=0)
    # Only fixed keys can reach the log. Never echo an invoice, hold text or exception.
    reasons = {message: 'hold_' + code for code, message in _HOLD_MESSAGES.items()}
    for row in local + desktop:
        if row['closed']:
            counts['closed'] += 1
        elif row.get('awaiting_issue') or not (row.get('desktop') or row.get('local_receivable') or row.get('qb_number')):
            counts['outside_open_list'] += 1
        elif row['paused']:
            counts['paused'] += 1
        elif not report['enabled'] or not row['customer_enabled']:
            counts['off'] += 1
        elif row.get('automatic_hold'):
            counts['held'] += 1
            counts[reasons.get(row['automatic_hold'], 'hold_other')] += 1
            if row['automatic_hold'] == _HOLD_MESSAGES['balance'] and row['status'] == 'Refresh balance':
                counts['stale_balance'] += 1
            if row.get('days_left') == 0:
                counts['held_due_now'] += 1
        else:
            counts['clear'] += 1
    return dict(counts)


def _log_reminder_counts(request):
    import json
    logger = logging.getLogger('uvicorn.error')
    try:
        logger.info('PDS reminder counts %s', json.dumps(_reminder_counts(request), sort_keys=True))
    except Exception:
        logger.warning('PDS reminder counts unavailable')


def install_reminder_clock(app):
    import asyncio
    from types import SimpleNamespace

    async def clock():
        request = SimpleNamespace(app=app)
        while True:
            now = datetime.now(timezone.utc)
            if schedule.in_window(now):
                try:
                    await asyncio.to_thread(morning_batch, request)
                except Exception:
                    logging.getLogger(__name__).exception("Automatic invoice reminder batch unavailable")
                now = datetime.now(timezone.utc)
            delay = seconds_until_morning(now)
            if schedule.in_window(now):
                delay = min(delay, schedule.RECHECK)
            await asyncio.sleep(delay)

    async def start():
        app.state.invoice_reminder_clock = asyncio.create_task(clock())
        # Independent of the clock so a slow or failed read cannot delay its checks.
        app.state.invoice_reminder_report = asyncio.create_task(
            asyncio.to_thread(_log_reminder_counts, SimpleNamespace(app=app)))

    async def stop():
        app.state.invoice_reminder_report.cancel()
        task = app.state.invoice_reminder_clock
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    app.router.add_event_handler('startup', start)
    app.router.add_event_handler('shutdown', stop)


def _send_due_invoice(request,scope,number):
    from app.services import pds_qbwc as desktop
    from app.services.moses_email_transport import ready, send_resend_attachment, EmailNotSentError
    if os.getenv('MOSES_PDS_DOCUMENT_SEND_ENABLED','').lower()!='true' or qb._mode(request)!='desktop':
        return
    path=ledger(request)
    if not path.is_file():
        return
    with qb._lock(path):
        # The invoice may have been retired after the clock selected this batch.
        if number.upper() in _retired_numbers(request):
            return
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
        row,day=evaluate(request,record,number,actions,dict(config),now,refs,balances,data['items'].get('customer_opt_ins',{}))
        if not day or row.get('terms_review'):
            return
        snap=actions[-1]['snapshot']
        events=mail._delivery_events(request,{a.get('provider_message_id') for a in actions}|
                                      {h.get('provider_id') for h in row['history']})
        if any(v['delivery_status'] in STOP for v in events.values()):
            return
        content = _issued_pdf(request, number, snap, refs['invoice:'+number])
        if not content:
            return
        ready(routing.MOSES)
        subject, body = reminder_copy(row)
        copies = routing.reminder_copies(row['to'])
        message = dict(to=row['to'], cc=copies, reply_to=routing.MOSES, subject=subject, text=body, html=reminder_html(row))
        if not schedule.reserve(config, now):
            return
        message['from']=routing.MOSES
        entry=dict(at=now.isoformat(),state='Sending',to=row['to'],cc=copies,subject=message['subject'])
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
        return True

def mark_paid(request,number,paid):
    if number.startswith('QB-'):
        imported_invoice(request,number)
    elif not qb.INVOICE_RE.fullmatch(number) or not request.app.state.documents_store.get_document(number+'.pdf'):
        raise HTTPException(404,'Invoice unavailable.')
    actor=request.state.auth_user
    who=(actor.get('username') or actor.get('id')) if isinstance(actor,dict) else str(actor)
    path=ledger(request)
    with qb._lock(path):
        if not number.startswith('QB-') and number.upper() in _retired_numbers(request):
            raise HTTPException(404,'Invoice unavailable.')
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
            if number.startswith('QB-'):
                row=imported_invoice(request, number, record)
            else:
                rows = status(request, record)['invoices']
                row = next((r for r in rows if r['number'] == number), None)
                if not row:
                    raise HTTPException(409, 'Refresh the invoice before sending a reminder.')
            check_manual_reminder(row)
            if reminder.get('snapshot')!=reminder_snapshot(row) or reminder['reference']!=row['qb_number']:
                raise HTTPException(409,'The invoice, billing details or reminder history changed. Use Refresh reminder to review the latest details.')
            if not row.get('desktop'):
                current, reference = numbers.invoice_attachment(request, number + '.pdf')
                if reference != reminder['reference'] or not any(
                    a['sha256'] == numbers.digest(current.read_bytes()) for a in message['attachments']
                ):
                    raise HTTPException(409, 'The verified invoice must be attached.')
            rendered = reminder_html(row, message['body'])
        history = data['items'].setdefault(scope, {}).setdefault('history', {}).setdefault(number, {})
        history['manual-' + message['id']] = dict(
            at=datetime.now(timezone.utc).isoformat(), state=state, subject=message['subject'],
            to=message['to'], cc=message['cc'], provider_id=message.get('provider_id', '')
        )
        qb._save(path, data)
        if state == 'Sending':
            return rendered
