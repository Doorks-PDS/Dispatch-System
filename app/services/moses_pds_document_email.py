"""PDS-only saved document email via explicitly approved Resend actions.

Reads the existing DocumentsStore and CalendarStore. Does not create PDFs,
assign document numbers, change jobs, or use the local mail application.
Persist approvals on the configured business data directory; never silently
retry a potentially accepted provider request.
"""
from __future__ import annotations

from app.services import pds_mail_routing as routing, pds_document_composer as composer
from app.services.job_history import editor_fields
from app.services.pds_quote_followup import chosen_document, combined_cycle
import fcntl
import hashlib
import json
import os
import re
import uuid
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from fastapi import HTTPException
from app.services.pds_roles import can_view_prices
from app.services.pds_invoice_purpose import INVOICE_COPY_NOTE, PO_UPDATE_NOTE, is_invoice_copy

from app.services.moses_delivery import _email
from app.services.moses_mail_identity import identity

KINDS = {'estimate': 'RE', 'invoice': 'JS'}
EMAIL_TEMPLATE_VERSION = 'pds-document-email-608'


def _message_value(raw, label):
    """Normalize saved display text without allowing controls into the message."""
    if raw is None:
        return ''
    if not isinstance(raw, str) or re.search(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]', raw):
        raise HTTPException(409, f'Saved {label} must be reviewed before emailing')
    return ' '.join(raw.split())


def _email_content(kind, number, customer, job):
    """PDS office copy, using only the verified job's service location.

    Document and CRM addresses may be billing destinations, so they are never
    substituted for a missing site. Older jobs can still be identified by their
    saved job number, with that fallback disclosed in the email review.
    """
    address = ''
    for field in ('address', 'job_address', 'street_address'):
        raw = job.get(field)
        if _message_value(raw, 'job-site address'):
            lines = [' '.join(line.split()).strip(' ,') for line in raw.splitlines()]
            address = ', '.join(line for line in lines if line)
            address = re.sub(r'\s*,\s*', ', ', address).strip(' ,')
            if address:
                break
    job_number = _message_value(str(job.get('job_number') or ''), 'job number')
    if address:
        location = 'at ' + address.rstrip('. ')
        warning = ''
    elif job_number:
        location = 'on job ' + job_number
        warning = 'No job-site address is saved. This email uses the saved job number instead.'
    else:
        location = 'for ' + customer
        warning = 'No job-site address or job number is saved. This email identifies the customer instead.'
    if kind == 'estimate':
        text = (
            'Hello,\n\n'
            f'Attached is estimate {number} for the recommended work {location}.\n\n'
            f'To approve this estimate, reply “Approved {number}”. '
            'Scheduling will be coordinated upon approval.\n\n'
            '***PLEASE NOTE: Invoices 10 days past due will automatically incur a Late Charge of $35 '
            'and after 15 days there will be a 22% APR interest charge applied. '
            'Estimates are valid for 30 days unless otherwise noted.***\n\n'
            'Thank you,\nPriority Door Systems\n\n'
            '(760) 233-5037\nwww.prioritydoors.com'
        )
    else:
        text = (
            'Hello,\n\n'
            f'Attached is invoice {number} for the completed work {location}.\n\n'
            'Please remit payment at your earliest convenience. Thank you for your business.\n\n'
            'Thank you,\n\n'
            'Accounting Department\nPriority Door Systems\n\n'
            '760-233-5037\nwww.prioritydoors.com'
        )
    return {'subject': f'{kind.title()} #{number} - {customer}', 'text': text,
            'site_address': address, 'message_warning': warning,
            'template_version': EMAIL_TEMPLATE_VERSION}




def _content_fingerprint(snapshot):
    """Bind preview to message/PDF while allowing reviewed To/CC selection."""
    if not isinstance(snapshot.get('text'), str) or not snapshot['text'].strip():
        # Historical snapshots did not store the body. Never synthesize one and
        # present it as the copy that was previously approved or sent.
        return None
    recipient_fields = {'to', 'to_recipients', 'cc', 'cc_recipients', 'tax_record', 'accounting_source_hash', 'portal_contacts', 'covers_followup'}
    return _fingerprint({key: value for key, value in snapshot.items()
                         if key not in recipient_fields})


def _now():
    return datetime.now(timezone.utc).isoformat()


def _guard(request, kind=None):
    if not getattr(request.state, 'auth_user', None):
        raise HTTPException(401, 'Sign in to use Moses')
    if request.session.get('active_platform') != 'pds' or not can_view_prices(request):
        raise HTTPException(403, 'PDS office document access required')


def _actor(request):
    user = request.state.auth_user
    return str(user.get('id') or user.get('username') or 'office_admin') if isinstance(user, dict) else 'office_admin'


def _file(request):
    return Path(request.app.state.data_dir) / 'moses_pds_document_delivery_actions.json'


@contextmanager
def _locked(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(str(path) + '.lock', 'a+b') as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def _load(path):
    if not path.is_file():
        return []
    try:
        rows = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise HTTPException(503, 'Document email approval ledger cannot be read') from exc
    if not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows):
        raise HTTPException(503, 'Document email approval ledger is invalid')
    return rows


def _save(path, rows):
    tmp = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    try:
        with open(tmp, 'w', encoding='utf-8') as handle:
            json.dump(rows, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def _mailboxes(raw, *, field, maximum=10):
    """Normalize To/CC as exact addresses, with separators from office UI."""
    if raw is None or raw == '':
        return []
    if isinstance(raw, str):
        items = re.split(r'[;,\n]+', raw)
    elif isinstance(raw, list):
        items = raw
    else:
        raise HTTPException(422, f'{field} must be a list of email addresses')
    if len(items) > maximum + 4:
        raise HTTPException(422, f'Too many {field} recipients')
    result = []
    for item in items:
        if not isinstance(item, str):
            raise HTTPException(422, f'Invalid {field} address')
        address = item.strip()
        if not address:
            continue
        if (len(address) > 254 or _email(address) != address
                or any(ord(c) < 33 or ord(c) > 126 for c in address)
                or any(c in address for c in '<>;,\r\n')):
            raise HTTPException(422, f'Invalid {field} email address')
        if address.casefold() not in {x.casefold() for x in result}:
            result.append(address)
    if len(result) > maximum:
        raise HTTPException(422, f'Too many {field} recipients')
    return result


def _customer_contact_choices(request, company, job):
    """Exact-company CRM contacts only; never offer another customer's emails."""
    choices = []
    seen = set()
    def add(raw, label):
        if not isinstance(raw, str) or not raw.strip():
            return
        try:
            for address in _mailboxes(raw, field='Contact', maximum=3):
                if address.casefold() not in seen:
                    seen.add(address.casefold())
                    choices.append({'email': address, 'label': str(label)[:90]})
        except HTTPException:
            return
    for key in ('contact_email', 'email', 'customer_email'):
        add(job.get(key), 'Job contact')
    add(job.get('invoice_email'),'Site invoice / accounts payable')
    store = getattr(request.app.state, 'crm_store', None)
    if not store:
        return choices
    want = ' '.join(str(company or '').split()).casefold()
    try:
        bound=str(job.get('customer_id') or '')
        customers=[x for x in store.list_customers() if isinstance(x,dict) and
                   (str(x.get('id') or '')==bound if bound else ' '.join(str(x.get('company_name') or '').split()).casefold()==want)]
        if len(customers)>1:
            return choices
        customer_ids = {str(x.get('id')) for x in customers if x.get('id')}
        for customer in customers:
            add(customer.get('invoice_email'), 'Customer invoice / accounts payable')
            add(customer.get('email'), 'Customer office')
        # Do not use CRM's fuzzy matching: only the exact company or explicit ID.
        contacts = store.list_contacts()
        for contact in contacts:
            if not isinstance(contact, dict):
                continue
            name = ' '.join(str(contact.get('company_name') or '').split()).casefold()
            cid = str(contact.get('customer_id') or '')
            if (cid and cid in customer_ids) or (not cid and not bound and name==want):
                add(contact.get('email'), contact.get('name') or 'Saved contact')
                if len(choices) >= 50:
                    break
    except (OSError, ValueError, TypeError):
        # CRM is optional; the verified job contact remains the primary recipient.
        return choices
    return choices


def _staff_contact_choices(request):
    """Saved active PDS staff only; default suggestions are never recipients."""
    from app.services.pds_account_recipients import directory
    return directory(request)['items']


def selected_note(kind, po_update=False, invoice_copy=False):
    if invoice_copy and (kind != 'invoice' or po_update):
        raise HTTPException(422, 'Select just one invoice email action.')
    return PO_UPDATE_NOTE if po_update else INVOICE_COPY_NOTE if invoice_copy else ''


def _purpose(snap):
    if is_invoice_copy(snap):
        return 'po_update' if snap['service_note'] == PO_UPDATE_NOTE else 'invoice_copy'
    return 'delivery'


def _copy_message(content, number, doc, job, service_note):
    """Only refer to the attached invoice. This email never requests payment."""
    from app.services.pds_invoice_card import summary

    def reference(row):
        value = _message_value(str(row.get('po_number') or ''), 'PO number')
        value = re.sub(r'^(?:P\.?O\.?(?:\s*#\s*|\s+)|#\s*)', '', value, flags=re.I)
        return '' if value.casefold() in {'-', 'n/a', 'none', 'tbd', 'pending', 'na', 'po'} or len(value) > 100 else value

    printed, current = reference(doc), reference(job)
    po = printed or current
    if printed and current and printed.casefold() != current.casefold():
        content['message_warning'] = ' '.join(filter(None, [content.get('message_warning'),
            f'The job lists PO #{current}. This email uses PO #{printed} from the saved invoice. Check the PDF before sending.']))
    site = content.get('site_address', '').rstrip('. ')
    job_number = _message_value(str(job.get('job_number') or ''), 'job number')
    location = f' for {site}' if site else f' for job {job_number}' if job_number else ''
    ref = f' · PO #{po}' if po else ''
    if service_note == PO_UPDATE_NOTE:
        amount = summary(doc).get('amount')
        total = f' of ${float(amount):,.2f}' if amount else ''
        order = f' (PO #{po})' if po else ''
        content['subject'] = f'PO update requested · Invoice #{number}{ref}'
        body = (f'I’ve attached invoice {number}{location}. '
                f'Please update the purchase order{order} to match the invoice total{total} '
                'and send us the revised PO.')
    else:
        content['subject'] = f'Copy of invoice #{number}{ref}'
        body = f'Attached is a copy of invoice {number}{location} for your records.'
    content['text'] = (f'Hello,\n\n{body}\n\nThank you,\nPriority Door Systems\n\n'
                       '760-233-5037\nwww.prioritydoors.com')


def _snapshot(request, kind, number, recipients=None, *, service_note="", billing_review=None, approving=False):
    _guard(request, kind)
    copy_only = is_invoice_copy(dict(kind=kind, service_note=service_note))
    if copy_only and request.state.auth_role not in ('office', 'office_admin'):
        raise HTTPException(403, 'Only PDS office staff can email a copy.')
    prefix = KINDS.get(kind)
    if not prefix or not re.fullmatch(prefix + r'[0-9]{5,}', number or '', re.I):
        raise HTTPException(422, 'Use an exact saved estimate or invoice number')
    store = request.app.state.documents_store
    documents = store.list_documents()
    rows = [r for r in documents if isinstance(r, dict)
            and str(r.get('type') or '').lower() == kind
            and str(r.get('number') or '').upper() == number.upper()]
    if len(rows) != 1:
        raise HTTPException(404, 'Saved PDS document was not uniquely found')
    doc = rows[0]
    if str(doc.get('platform') or doc.get('workspace') or 'pds').lower() != 'pds':
        raise HTTPException(409, 'Only saved PDS documents can be emailed here.')
    if doc.get('_read_only_pdf_fallback'):
        raise HTTPException(409, 'Document metadata must be reconciled before sending')
    filename = str(doc.get('filename') or '')
    if filename != str(doc.get('number')) + '.pdf' or filename != Path(filename).name:
        raise HTTPException(409, 'Saved document filename does not match the number')
    # Files must be inside the configured document directory, never a path from
    # user-controlled metadata. Require the actual saved PDF (not a new render).
    pdf_path = (store.dir / filename).resolve()
    if pdf_path.parent != store.dir.resolve() or not pdf_path.is_file():
        raise HTTPException(409, 'Saved PDS PDF is missing')
    if pdf_path.stat().st_size > 10 * 1024 * 1024:
        raise HTTPException(409, 'PDF exceeds permitted email attachment size')
    from app.services import pds_desktop_numbers as desktop
    issued_path, qb_number = desktop.invoice_attachment(request, filename)
    raw = issued_path.read_bytes()
    if not raw.startswith(b'%PDF') or not raw:
        raise HTTPException(409, 'Saved PDF is invalid')
    doc_job_id = str(doc.get('job_id') or '').strip()
    doc_job_num = str(doc.get('job_number') or '').strip()
    standalone = not (doc_job_id or doc_job_num)
    if standalone:
        if not _message_value(doc.get('customer'), 'customer name'):
            raise HTTPException(409, 'Save a customer name on the document before emailing.')
        job = {}
    else:
        jobs = request.app.state.calendar_store.list_jobs()
        if not isinstance(jobs, list):
            raise HTTPException(503, 'PDS jobs cannot be verified')
        matched = [j for j in jobs if isinstance(j, dict) and (
            (doc_job_id and str(j.get('id') or '') == doc_job_id) or
            (not doc_job_id and doc_job_num and str(j.get('job_number') or '').casefold() == doc_job_num.casefold()))]
        if len(matched) != 1:
            raise HTTPException(409, 'Document must link to one unique PDS job')
        from app.services.pds_lead_customer import inherited_account
        job = inherited_account(request, matched[0])
        if (job.get('platform') or job.get('workspace') or 'pds') != 'pds':
            raise HTTPException(409, 'Verify the PDS job before sending.')
        # Reject stale job links and mismatched customer names; do not send a PDF
        # about one account to a contact selected from another account.
        if doc_job_num and str(job.get('job_number') or '').casefold() != doc_job_num.casefold():
            raise HTTPException(409, 'Linked job number mismatch')
        if doc.get('customer_id') and job.get('customer_id') and doc['customer_id'] != job['customer_id']:
            raise HTTPException(409, 'Document and job link to different customer accounts')
        doc_customer = str(doc.get('customer') or '').strip().casefold()
        job_customer = str(job.get('customer') or job.get('customer_name') or '').strip().casefold()
        if not doc_customer or not job_customer or ' '.join(doc_customer.split()) != ' '.join(job_customer.split()):
            raise HTTPException(409, 'Document customer and job customer require review')
    recipient = _email(job.get('contact_email') or job.get('email') or job.get('customer_email'))
    # Only a saved site contact or the account's primary mailbox defaults an estimate.
    # Other contacts are offered for explicit selection during the delivery review.
    account = {}
    crm = getattr(request.app.state, 'crm_store', None)
    customer_id = doc.get('customer_id') or job.get('customer_id')
    if crm and customer_id and (standalone or job.get('customer_id') == customer_id):
        matches = [c for c in crm.list_customers() if c.get('id') == customer_id]
        if len(matches) == 1:
            account = matches[0]
            if standalone and ' '.join(str(account.get('company_name') or '').casefold().split()) != ' '.join(doc['customer'].casefold().split()):
                raise HTTPException(409, 'Verify the saved customer name and account on this document.')
    allow_empty = billing_review is not None and (standalone or kind == 'invoice')
    if billing_review is not None and kind == 'invoice' and not copy_only:
        current = account.get('invoice_email') or ''
        site = job.get('invoice_email') or ''
        billing_review.update(customer_id=account.get('id') or '', current=current,
            confirmed=bool(current and current == account.get('confirmed_invoice_email') and
                           (not site or site.casefold().strip() == current.casefold().strip())),
            can_save=bool(account and not site and request.state.auth_role in ('office','office_admin')))
    default_to = []
    if copy_only:
        # A PO contact can differ from AP. Never inherit the entire billing CC list.
        for candidate in (job.get('contact_email'), job.get('email'), job.get('customer_email'),
                          account.get('email'), job.get('invoice_email'), account.get('invoice_email')):
            try:
                default_to = _mailboxes(candidate, field='Customer contact')
            except HTTPException:
                continue
            if default_to:
                break
    elif kind == 'invoice':
        default_to = _mailboxes(job.get('invoice_email') or account.get('invoice_email'), field='Invoice email')
    if not default_to and not copy_only:
        default_to = _mailboxes(recipient or account.get('email'), field='Customer contact email')
    if not allow_empty and not default_to and not (isinstance(recipients, dict) and recipients.get('to')):
        raise HTTPException(409, 'Save the site or primary customer contact, or select the intended To recipient.')
    mail = identity('pds', kind)
    if mail['issues']:
        raise HTTPException(503, '; '.join(mail['issues']))
    options = _customer_contact_choices(request, doc['customer'], {'customer_id':customer_id} if standalone else job)
    known = {x['email'].casefold() for x in options}
    if recipients is not None and not isinstance(recipients, dict):
        raise HTTPException(422, 'Invalid recipient selection')
    recipients = recipients or {}
    to_list = _mailboxes(recipients.get('to', default_to), field='To')
    default_cc = [] if kind == 'invoice' else _mailboxes(mail['cc'], field='CC')
    saved_cc = []
    if kind == 'invoice' and not job.get('invoice_email') and not copy_only:
        # A site-specific billing override replaces the company billing audience.
        saved_cc = _mailboxes(account.get('invoice_cc'), field='Invoice CC')
    cc_list = _mailboxes(recipients.get('cc', default_cc + saved_cc), field='CC')
    if not to_list and not allow_empty:
        raise HTTPException(422, 'At least one To recipient is required')
    archive = 'estimates@prioritydoors.com' if kind == 'estimate' else 'invoice@prioritydoors.com'
    from app.services.moses_email_transport import merged_cc
    # The review screen lists this archive separately from editable additional CCs.
    # Only suggest the employee on initial preview. Preserve the reviewed audience after edits.
    defaults = (archive,) if kind == 'invoice' or 'cc' in recipients else (archive, routing.staff_email(request))
    cc_list = merged_cc(to_list, cc_list, defaults)
    if len(to_list) + len(cc_list) > 12:
        raise HTTPException(422, 'Too many To/CC recipients')
    if getattr(request.state, 'auth_role', None) == 'tech':
        if any(x.casefold() not in known for x in to_list + cc_list):
            known.update(x['email'].casefold() for x in _staff_contact_choices(request))
        if any(x.casefold() not in known for x in to_list) or any(x.casefold() not in known | set(routing.OFFICE) | {routing.staff_email(request).casefold()} | {archive} | {v.casefold() for v in saved_cc} for x in cc_list):
            raise HTTPException(403, 'Technicians can select only saved customer contacts or active PDS staff emails')
    customer = _message_value(doc['customer'], 'customer name')
    content = _email_content(kind, qb_number or str(doc['number']), customer, {'address': doc.get('service_address')} if standalone else job)
    if copy_only:
        _copy_message(content, qb_number or str(doc['number']), doc, job, service_note)
    elif kind == 'invoice':
        from app.services.invoice_terms import due_date, display_date
        from app.services import pds_invoice_tracker as tracker
        due = doc.get('due_date')
        if not due:
            prior = tracker.accepted(request).get(number.upper())
            first = datetime.fromisoformat(prior[0]['completed_at']).astimezone(tracker.PACIFIC).date() if prior else datetime.now(tracker.PACIFIC).date()
            due = due_date(doc.get('terms'), first)
        if due:
            content['due_date'] = due
            content['text'] = content['text'].replace('Please remit payment at your earliest convenience.', 'Payment is due on '+display_date(due)+'.', 1)
    from app.services import pds_customer_portal as portal
    if not copy_only and not standalone and portal.origin():
        invitation=portal.email_fields(request,doc,job,to_list)
        content.update(invitation)
        content['text']+='\n\nCustomers with a registered PDS email can view work orders and issued documents here: '+portal.origin()+'/pds-portal'
        if not invitation:
            content['message_warning']=' '.join(filter(None,[content.get('message_warning'),'To show this document in the customer portal, link both the job and document to the same saved customer.']))
    if service_note:
        note=_message_value(service_note,'service message')
        if not note or len(note)>1200:
            raise HTTPException(422,'Use a service update of 1–1200 characters.')
        content['service_note']=note
        if not copy_only:
            content['text']=content['text'].replace('Hello,\n\n','Hello,\n\n'+note+'\n\n',1)
    if kind == 'invoice' and not copy_only:
        greeting = composer.invoice_greeting(request, doc, job, documents)
        content['text'] = content['text'].replace('Hello,', greeting, 1)
    from app.services.pds_mail_signature import signed_text
    content['text'] = signed_text(content['text'], kind)
    from app.services.pds_tax_report import tax_details
    tax_record = tax_details(doc, job)
    followup = {}
    cycle = combined_cycle(job, doc.get("created_at") or "") if not standalone else ""
    if cycle and doc.get("invoice_purpose") != "materials_deposit":
        followup["document_cycle"] = cycle
    if kind == 'invoice' and doc.get('invoice_purpose') == 'materials_deposit':
        followup['invoice_purpose'] = 'materials_deposit'
    return {**({'standalone':True, 'document_customer_id':customer_id or ''} if standalone else {}), **followup, **({'accounting_source_hash': desktop.source_hash('invoice', doc)} if kind == 'invoice' else {}),
            **({'quickbooks_number': qb_number, 'source_pdf_sha256': hashlib.sha256(pdf_path.read_bytes()).hexdigest()} if qb_number else {}),
            **({'tax_record': tax_record} if tax_record else {}),
            'workspace': 'pds', 'kind': kind, 'number': str(doc['number']),
            'filename': filename, 'job_id': str(job.get('id') or ''),
            'job_number': str(job.get('job_number') or ''), 'customer': customer,
            'to': to_list[0] if to_list else '', 'to_recipients': to_list, 'cc_recipients': cc_list,
            'from': mail['from'], 'reply_to': mail['reply_to'],
            'cc': '; '.join(cc_list), 'job_flow_status': str(job.get('status') or ''), **content,
            'pdf_sha256': hashlib.sha256(raw).hexdigest(), 'pdf_size': len(raw)}


def confirm_billing(request, number, customer_id, email, expected):
    _guard(request, 'invoice')
    if request.state.auth_role not in ('office','office_admin'):
        raise HTTPException(403, 'Office access required to update customer billing.')
    billing = {}
    _snapshot(request, 'invoice', number, billing_review=billing)
    if not billing['can_save'] or customer_id != billing['customer_id']:
        raise HTTPException(409, 'Reopen the linked customer billing record before saving.')
    addresses = _mailboxes(email, field='Customer AP')
    if not addresses:
        raise HTTPException(422, 'Enter the accounts payable address.')
    try:
        saved = request.app.state.crm_store.confirm_billing_email(customer_id, expected, '; '.join(addresses))
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {'email': saved}


def preview(request, kind, number, *, po_update=False, invoice_copy=False):
    billing = {}
    note = selected_note(kind, po_update, invoice_copy)
    snap = _snapshot(request, kind, number, billing_review=billing, **({"service_note":note} if note else {}))
    choices = []
    available = []
    if snap.get('customer') and snap.get('job_id') and getattr(request, 'app', None):
        job = next((j for j in request.app.state.calendar_store.list_jobs()
                    if str(j.get('id') or '') == snap['job_id']), None)
        if job:
            choices = _customer_contact_choices(request, snap['customer'], job)
            available = [meta for meta, _ in composer.choices(request, job).values()]
    elif snap.get('standalone'):
        choices = _customer_contact_choices(request, snap['customer'], {'customer_id':snap['document_customer_id']})
    staff_choices, staff_warning = [], ''
    try:
        staff_choices = _staff_contact_choices(request)
    except HTTPException as exc:
        if exc.status_code != 503:
            raise
        # Customer-only document delivery remains available if the optional
        # employee directory needs repair. Never replace it with guessed emails.
        staff_warning = 'Staff emails could not be loaded. Review Employee Settings.'
    return {k: v for k, v in snap.items() if k != 'pdf_sha256'} | {
        'email_purpose': _purpose(snap), 'content_fingerprint': _content_fingerprint(snap),
        **({'billing_review':billing} if billing else {}),
        'available_attachments': available,
        'available_recipients': choices,
        'available_staff_recipients': staff_choices,
        'staff_recipient_warning': staff_warning,
        'attachment_verified': True, 'ready_for_approval': True,
        'sent': False, 'approval_required': True,
        'send_enabled': os.getenv('MOSES_PDS_DOCUMENT_SEND_ENABLED', '').strip().lower() == 'true',
        'requires_office_review': getattr(getattr(request, 'state', None), 'auth_role', None) == 'tech'}


def _fingerprint(snapshot):
    return hashlib.sha256(json.dumps(snapshot, sort_keys=True).encode('utf-8')).hexdigest()


def _public(row):
    snap = row['snapshot']
    fingerprint = _content_fingerprint(snap)
    return {'id': row['id'], 'state': row['state'], 'kind': snap['kind'], 'email_purpose': _purpose(snap),
            'number': snap['number'], 'job_number': snap['job_number'],
            'to': snap['to'], 'to_recipients': snap.get('to_recipients') or [snap['to']],
            'cc_recipients': snap.get('cc_recipients') or [],
            'from': snap['from'], 'reply_to': snap['reply_to'],
            'subject': snap['subject'], 'filename': snap['filename'],
            'text': snap.get('text'), 'site_address': snap.get('site_address'),
            'customer': snap.get('customer'), 'message_warning': snap.get('message_warning'),
            'template_version': snap.get('template_version'),
            'content_fingerprint': fingerprint,
            'preview_fingerprint': snap.get('preview_fingerprint') or fingerprint,
            'attachments': [{k:v for k,v in meta.items() if k != 'sha256'} for meta in snap.get('attachments', [])],
            'approved': row['state'] in ('sending', 'sent', 'uncertain'),
            'requested_by': row.get('requested_by'),
            'requested_role': row.get('requested_role'),
            'job_id': snap.get('job_id'),
            'ready_label': 'Quote Ready' if snap['kind'] == 'estimate' else 'Invoice Ready',
            'requires_office_review': row.get('requested_role') == 'tech',
            'sent': row['state'] == 'sent', 'delivery_status': row.get('delivery_status'),
            'provider_message_id': row.get('provider_message_id'),
            'requested_at': row.get('requested_at'), 'completed_at': row.get('completed_at'),
            'cc': snap.get('cc'), 'attachment_filename': snap.get('filename'),
            'failure_message': row.get('failure_message'),
            'resolution': row.get('resolution')}


def active_pending(request, rows):
    from app.services.pds_document_queue import job_index
    pending=[row for row in rows if row.get('state')=='pending']
    if not pending:
        return []
    linked=[row['snapshot'] for row in pending if row.get('snapshot',{}).get('job_id')]
    jobs=job_index(request,linked) if linked else {}
    blocked = {(r["snapshot"]["kind"], r["snapshot"]["number"]) for r in rows if r.get("state") in ("sending", "uncertain")}
    accepted = {(r["snapshot"]["kind"], r["snapshot"]["number"], _purpose(r["snapshot"])):r["id"] for r in rows if r.get("state") == "sent"}
    active=[]
    for row in pending:
        snap=row.get('snapshot',{})
        job=jobs.get(str(snap.get('job_id')))
        identity = (snap.get('kind'), snap.get('number'))
        if identity in blocked or row.get('resend_of', '') != accepted.get((*identity, _purpose(snap)), ''):
            continue
        if not job:
            if snap.get('standalone') and not snap.get('job_id'):
                active.append(row)
            continue
        status=str(job.get('status') or '').strip().casefold()
        if status in {'cancelled','canceled'}:
            continue
        if snap.get('kind')=='estimate' and not row.get('resend_of'):
            number=str(job.get('sent_quote_number') or '').casefold()
            if number and number==str(snap.get('number')).casefold():
                continue
            if status in {'quote sent','done','invoiced'} and status!=str(snap.get('job_flow_status') or '').casefold():
                continue
        active.append(row)
    return active


def review_queue(request):
    """Office-only inbox for technician estimate/invoice reviews.

    Quote Ready and Invoice Ready are document-review states, not job statuses.
    """
    _guard(request)
    if getattr(request.state, 'auth_role', None) not in ('office', 'office_admin'):
        raise HTTPException(403, 'Office access required to review technician documents')
    path = _file(request)
    with _locked(path):
        rows = [r for r in active_pending(request,_load(path)) if r.get('state') == 'pending'
                and r.get('requested_role') == 'tech'
                and r.get('snapshot', {}).get('kind') in ('estimate', 'invoice')]
        items = [_public(r) for r in rows]
    items.sort(key=lambda r: str(r.get('requested_at') or ''))
    return {'count': len(items), 'items': items, 'workspace': 'pds',
            'approval_required': True}


def propose(request, kind, number, recipients=None, *, service_note=""):
    snap = _snapshot(request, kind, number, recipients, **({"service_note":service_note} if service_note else {}))
    number = snap['number']
    composer.customize(request, snap, recipients or {}, _content_fingerprint(snap))
    from app.services.pds_center_delivery import import_previous
    import_previous(request)
    path = _file(request)
    with _locked(path):
        rows = _load(path)
        if any(r.get('snapshot', {}).get('kind') == kind and r.get('snapshot', {}).get('number') == number
               and r.get('state') in ('sending', 'uncertain') for r in rows):
            raise HTTPException(409, 'Prior send outcome requires manual provider review')
        accepted = next((r['id'] for r in reversed(rows) if r.get('state') == 'sent'
                         and r['snapshot'].get('kind') == kind and r['snapshot'].get('number') == number
                         and _purpose(r['snapshot']) == _purpose(snap)), '')
        resend = (recipients or {}).get('resend_of', '')
        if accepted != resend:
            raise HTTPException(409, 'Review the latest delivery before sending this document again.')
        fp = _fingerprint(snap)
        def matches_prior(row):
            if row.get('fingerprint') == fp:
                return True
            old = row.get('snapshot', {})
            missing = {'tax_record', 'accounting_source_hash'} - old.keys()
            return bool(missing) and row.get('fingerprint') == _fingerprint({k:v for k,v in snap.items() if k not in missing})
        prior = next((r for r in rows if r.get('state') == 'pending' and r.get('resend_of', '') == resend and matches_prior(r)), None)
        if prior:
            if prior.get('state') == 'pending' and getattr(request.state, 'auth_role', None) in ('tech', 'lead') and prior.get('requested_by') != _actor(request):
                raise HTTPException(409, 'Another employee has an active approval for this document')
            if prior['state'] == 'sent':
                raise HTTPException(409, 'Already sent; review delivery history before resending')
            return {'proposal': _public(prior), 'approval_required': True, 'sent': False}
        row = {'id': uuid.uuid4().hex, 'state': 'pending', 'snapshot': snap, 'resend_of': resend,
               'fingerprint': fp, 'requested_at': _now(), 'requested_by': _actor(request),
               'requested_role': str(getattr(request.state, 'auth_role', '') or '')}
        rows.append(row)
        _save(path, rows)
        return {'proposal': _public(row), 'approval_required': True, 'sent': False}


def resolve_unsent(request, proposal_id, fingerprint, document_number, confirm_provider_not_sent):
    """Close one ambiguous hold after a PDS admin's explicit provider review.

    This records the administrator's finding, not an independent delivery check.
    It never sends, retries, deletes history, or updates the linked job.
    """
    _guard(request)
    if getattr(request.state, 'auth_role', None) != 'office_admin':
        raise HTTPException(403, 'PDS Office Admin must review an uncertain send')
    if confirm_provider_not_sent is not True:
        raise HTTPException(422, 'Confirm that you checked Resend and this email was not sent')
    if not isinstance(proposal_id, str) or not re.fullmatch(r'[a-f0-9]{32}', proposal_id):
        raise HTTPException(422, 'Invalid proposal ID')
    if not isinstance(fingerprint, str) or not re.fullmatch(r'[a-f0-9]{64}', fingerprint):
        raise HTTPException(422, 'Invalid reviewed email fingerprint')
    if not isinstance(document_number, str) or not document_number.strip():
        raise HTTPException(422, 'Enter the document number to confirm this review')
    path = _file(request)
    with _locked(path):
        rows = _load(path)
        row = next((r for r in rows if r.get('id') == proposal_id), None)
        if not row:
            raise HTTPException(404, 'Email proposal not found')
        snapshot = row.get('snapshot')
        if not isinstance(snapshot, dict) or _fingerprint(snapshot) != row.get('fingerprint'):
            raise HTTPException(409, 'Saved email review metadata changed; administrator review required')
        if (row.get('fingerprint') != fingerprint
                or document_number.strip() != snapshot.get('number')):
            raise HTTPException(409, 'Email review changed; refresh its delivery history')
        if (row.get('state') != 'uncertain'
                or row.get('provider_message_id') not in (None, '')
                or row.get('delivery_status') not in (None, '', 'not_confirmed')):
            raise HTTPException(409, 'Only an uncertain attempt without provider acceptance can be reviewed as unsent')
        row['resolution'] = {
            'previous_state': 'uncertain',
            'outcome': 'not_sent_confirmed_by_office',
            'reviewed_by': _actor(request),
            'reviewed_at': _now(),
            'confirmation': 'Office administrator checked Resend and confirmed this attempt was not sent',
        }
        row['state'] = 'not_sent_confirmed'
        row['delivery_status'] = 'not_sent_confirmed_by_office'
        _save(path, rows)
        return {'state': row['state'], 'sent': False, 'hold_cleared': True,
                'message': 'Hold cleared after your provider review. Prepare and approve a new email separately.'}


def _sync_sent_document_status(request, snapshot):
    """Move one verified PDS job only after Resend accepts its document.

    Never mutate status on preview, draft, approval proposal or uncertain send.
    This is best-effort: a successful external send is never retried just because
    the internal status write failed. An error is returned for office follow-up.
    """
    store = request.app.state.calendar_store
    job_id = str(snapshot.get('job_id') or '').strip()
    job = store.get_job(job_id)
    if not job or str(job.get('job_number') or '') != str(snapshot.get('job_number') or ''):
        raise RuntimeError('Linked PDS job changed after document send')
    kind = snapshot['kind']
    if kind == 'invoice' and snapshot.get('invoice_purpose') == 'materials_deposit':
        return store.deposit_event(job_id, snapshot['job_number'], snapshot['number'])
    if kind == 'invoice' and not job.get('invoice_assigned_to'):
        # Also cover older saved invoices being issued from the document library.
        store_docs = getattr(request.app.state, 'documents_store', None)
        doc = store_docs.get_document(snapshot['filename']) if store_docs and hasattr(store_docs, 'get_document') else None
        if doc and doc.get('job_id') == job_id and doc.get('number') == snapshot['number'] and doc.get('completed_by'):
            store.assign_invoice_preparer(job_id, snapshot['job_number'], doc['completed_by'])
    current = str(job.get('status') or '')
    if current.casefold() in ('cancelled', 'canceled'):
        return current
    updates = {}
    if kind == 'estimate':
        from app.services.pds_estimate_progress import progress
        plan=progress(request,job_id)
        if plan["tracked"] and (plan["sent"]<plan["required"] or snapshot["number"] not in plan["sent_by_id"].values()):
            return current
        if not job.get('sent_quote_number'):
            updates['sent_quote_number'] = snapshot['number']
        target = current if current in ('Done', 'Complete', 'Quote', 'Complete/Quote') else 'Quote Sent'
    elif kind == 'invoice':
        if not job.get('invoice_number'):
            updates['invoice_number'] = snapshot['number']
        target = current if current == 'Complete/Quote' else 'Done'
    else:
        return current

    chosen = chosen_document(job)
    if chosen:
        target = 'Done' if kind == chosen else current
    elif snapshot.get("document_cycle"):
        # A manual status decision made since this document was created takes precedence.
        target = current
    if kind=="estimate" and plan["tracked"] and plan["sent"]==plan["required"] and current=="Quote" and not chosen and not snapshot.get("document_cycle"):
        target="Quote Sent"
    if target != current:
        updates['status'] = target
    if not updates:
        return current
    updated = store.update_job(job_id, {**updates, **editor_fields(request)})
    if str(updated.get('status') or '') != target:
        raise RuntimeError('PDS job status update not verified')
    return target


def decide(request, proposal_id, approve, *, use_saved_recipients=False):
    _guard(request)
    if not isinstance(approve, bool):
        raise HTTPException(422, 'Explicit approval decision required')
    if not re.fullmatch(r'[a-f0-9]{32}', proposal_id or ''):
        raise HTTPException(422, 'Invalid proposal ID')
    path = _file(request)
    with _locked(path):
        rows = _load(path)
        row = next((r for r in rows if r.get('id') == proposal_id), None)
        if not row:
            raise HTTPException(404, 'Email proposal not found')
        _guard(request, row.get('snapshot', {}).get('kind'))
        if getattr(request.state, 'auth_role', None) in ('tech', 'lead') and row.get('requested_by') != _actor(request):
            raise HTTPException(403, 'You may decide only an email you prepared')
        if row['state'] != 'pending':
            raise HTTPException(409, 'Proposal already processed')
        role = str(getattr(request.state, 'auth_role', '') or '')
        # Enforce in the backend: technician approval may never contact Resend.
        if approve and role == 'tech':
            raise HTTPException(403, 'Technician documents must be reviewed and sent by Office')
        if approve and row.get('requested_role') == 'tech' and role not in ('office', 'office_admin'):
            raise HTTPException(403, 'Office review is required for technician documents')
        if not approve:
            row.update(state='rejected', decided_by=_actor(request), decided_at=_now())
            _save(path, rows)
            return {'state': 'rejected', 'sent': False}
        if row not in active_pending(request,rows):
            row.update(state='stale',decided_at=_now())
            _save(path,rows)
            raise HTTPException(409,'Job Flow or the delivery record changed. Reopen the saved document.')
        snap = row['snapshot']
        if _fingerprint(snap) != row.get('fingerprint'):
            row.update(state='stale', decided_at=_now())
            _save(path, rows)
            raise HTTPException(409, 'Saved email review changed; reopen the email preview before sending')
        # The batch board always uses the saved audience. Read it again inside the
        # send lock so an AP change cannot turn a reviewed default into a manual override.
        recipients = None if use_saved_recipients else {
            **({'covers_followup': True} if snap.get('covers_followup') else {}),
            'to': snap.get('to_recipients') or [snap['to']],
            'cc': snap.get('cc_recipients') or [],
        }
        fresh = _snapshot(request, snap['kind'], snap['number'], recipients, approving=True,
                          **({'service_note':snap['service_note']} if snap.get('service_note') else {}))
        # Older pending reviews predate the jobsite tax snapshot.
        if 'accounting_source_hash' not in snap:
            fresh.pop('accounting_source_hash', None)
        if 'tax_record' not in snap:
            fresh.pop('tax_record', None)
        extra_files = []
        if snap.get('preview_fingerprint'):
            selection = dict(text=snap['text'], attachment_ids=[a['id'] for a in snap.get('attachments', [])],
                             preview_fingerprint=snap['preview_fingerprint'])
            try:
                extra_files = composer.customize(request, fresh, selection, _content_fingerprint(fresh), approving=True)
            except HTTPException as exc:
                row.update(state='stale', decided_at=_now())
                _save(path, rows)
                raise HTTPException(409, 'Message or attachment changed. Review the email again.') from exc
        if _fingerprint(fresh) != row['fingerprint']:
            row.update(state='stale', decided_at=_now())
            _save(path, rows)
            raise HTTPException(409, 'Email message, PDF, recipient, or job changed; reopen the email preview before sending')
        if os.getenv('MOSES_PDS_DOCUMENT_SEND_ENABLED', '').strip().lower() != 'true':
            raise HTTPException(503, 'PDS Resend document emailing is not enabled')
        from app.services.moses_email_transport import EmailNotSentError, ready, send_resend_attachment
        ready(snap['from'])
        # Verify the final attachment before recording any provider send intent.
        # A local file error is known not to have reached Resend.
        try:
            from app.services import pds_desktop_numbers as desktop
            issued_path, _ = desktop.invoice_attachment(request, snap['filename'])
            content = issued_path.read_bytes()
        except OSError:
            row.update(state='not_sent', completed_at=_now(),
                       delivery_status='not_sent', failure_stage='before_provider_request',
                       failure_message='Saved PDF could not be read. Review and save the document before sending.')
            _save(path, rows)
            return {'state': 'not_sent', 'sent': False, 'message': row['failure_message']}
        if hashlib.sha256(content).hexdigest() != snap['pdf_sha256']:
            row.update(state='stale', completed_at=_now(),
                       failure_stage='before_provider_request',
                       failure_message='PDF changed before sending. Review the document and prepare a new email.')
            _save(path, rows)
            return {'state': 'stale', 'sent': False, 'message': row['failure_message']}
        # Persist the send intent BEFORE contacting Resend. Unknown response
        # always remains an uncertain hold instead of an automatic retry.
        from app.services import pds_desktop_auto
        first_invoice = (snap['kind'] == 'invoice' and not row.get('resend_of') and not snap.get('service_note')
                         and not any(r.get('state') == 'sent' and not is_invoice_copy(r.get('snapshot'))
                                     and r.get('snapshot', {}).get('number') == snap['number']
                                     for r in rows))
        company = pds_desktop_auto.active_scope(request) if first_invoice else ''
        row.update(state='sending', decided_by=_actor(request), decided_at=_now())
        _save(path, rows)
        message = {'from': snap['from'],
                   'to': (snap['to_recipients'][0] if len(snap.get('to_recipients') or []) == 1
                          else snap.get('to_recipients') or snap['to']),
                   'cc': list(snap.get('cc_recipients') or []), 'reply_to': snap['reply_to'],
                   'subject': snap['subject'],
                   'text': snap['text']}
        row['submitted_cc']=message['cc']
        key = hashlib.sha256((row['id'] + row['fingerprint']).encode()).hexdigest()
        try:
            provider_id = send_resend_attachment(message, content, snap['filename'],
                                                  'application/pdf', idempotency_key=key,
                                                  **({'additional_files':extra_files} if extra_files else {}))
        except EmailNotSentError:
            # This exception is emitted only before the provider request. Keep
            # ambiguous network/provider outcomes in the separate hold below.
            row.update(state='not_sent', completed_at=_now(), delivery_status='not_sent',
                       failure_stage='before_provider_request',
                       failure_message='Email validation failed before contacting Resend. Review the saved document, recipients and sender settings.')
            _save(path, rows)
            return {'state': 'not_sent', 'sent': False, 'message': row['failure_message']}
        except Exception:
            row.update(state='uncertain', completed_at=_now())
            _save(path, rows)
            return {'state': 'uncertain', 'sent': False, 'message': 'Resend outcome unconfirmed; inspect provider delivery history before retrying'}
        row.update(state='sent', completed_at=_now(), provider_message_id=provider_id,
                   delivery_status='accepted_by_provider')
        _save(path, rows)
        # The email was already accepted. Never attempt another send if status
        # synchronization fails; show the follow-up rather than claiming success.
        if snap.get('standalone') or row.get('resend_of') or snap.get('service_note')==PO_UPDATE_NOTE or is_invoice_copy(snap):
            row['status_sync'] = 'not_applicable'
        else:
            try:
                from contextlib import nullcontext
                from app.services.file_transaction import file_transaction
                calendar_path = getattr(request.app.state.calendar_store, 'path', None)
                with file_transaction(calendar_path) if calendar_path else nullcontext():
                    job_status = _sync_sent_document_status(request, snap)
                    cycle = snap.get("document_cycle")
                    from app.services.pds_estimate_progress import pending
                    if cycle and (snap["kind"]!="estimate" or not pending(request,snap["job_id"])) and job_status == "Complete/Quote" and combined_cycle(request.app.state.calendar_store.get_job(snap["job_id"])) == cycle and not _other_sent_in_cycle(rows, row):
                        row["offer_followup"] = True
                row['job_status'] = job_status
                row['status_sync'] = 'verified'
            except Exception:
                import logging
                logging.getLogger(__name__).exception('PDS document sent but job status sync failed')
                row['status_sync'] = 'needs_review'
        _save(path, rows)
    result = {'state': 'sent', 'sent': True, 'provider_message_id': provider_id,
              'delivery_status': 'accepted_by_provider', 'status_sync': row['status_sync'],
              'job_status': row.get('job_status')}
    if row.get("offer_followup"):
        result["followup_offer"] = {"id":row["id"], "kind":snap["kind"], "job_number":snap["job_number"]}
    if snap['kind'] == 'invoice' and not row.get('resend_of') and not is_invoice_copy(snap):
        from app.services.pds_sent_handoffs import after_send
        result['accounting_review'] = after_send(request, 'invoice', row)
        if company and row['status_sync'] == 'verified':
            result.update(pds_desktop_auto.after_action(request, 'invoice', snap['number'], company, receipt=row))
    return result


def _other_sent_in_cycle(rows, row):
    snap = row["snapshot"]
    return any(other.get("state") == "sent" and not other.get("resend_of")
               and not is_invoice_copy(other.get("snapshot"))
               and other.get("snapshot", {}).get("job_id") == snap["job_id"]
               and other["snapshot"].get("document_cycle") == snap.get("document_cycle")
               and other["snapshot"].get("kind") != snap["kind"] for other in rows)


def choose_followup(request, proposal_id, accept):
    _guard(request)
    path = _file(request)
    with _locked(path):
        rows = _load(path)
        row = next((r for r in rows if r.get("id") == proposal_id), None)
        if not row or is_invoice_copy(row.get("snapshot")) or row.get("state") != "sent" or not row.get("offer_followup") or row.get("resend_of"):
            raise HTTPException(409, "No follow-up is available for this email.")
        snap = row["snapshot"]
        _guard(request, snap["kind"])
        if request.state.auth_role not in ("office", "office_admin") and row.get("decided_by") != _actor(request):
            raise HTTPException(403, "Choose a follow-up only for an email you sent.")
        if "followup_accepted" in row:
            if row["followup_accepted"] != accept:
                raise HTTPException(409, "This follow-up was already reviewed.")
            return {"job_status":row.get("followup_status")}
        if accept:
            from app.services.pds_estimate_progress import pending
            if snap["kind"]=="estimate" and pending(request,snap["job_id"]):
                raise HTTPException(409,"More estimates are awaiting delivery.")
            if _other_sent_in_cycle(rows, row):
                raise HTTPException(409, "Both documents have already been emailed.")
            try:
                row["followup_status"] = request.app.state.calendar_store.choose_document_followup(
                    snap["job_id"], snap["job_number"], snap["document_cycle"], proposal_id,
                    snap["kind"], editor_fields(request))
            except ValueError as error:
                raise HTTPException(409, str(error)) from error
        row.update(followup_accepted=accept, followup_decided_by=_actor(request), followup_decided_at=_now())
        _save(path, rows)
        return {"job_status":row.get("followup_status")}


def _delivery_events(request, provider_ids, *, invalid_providers=None):
    """Combine signed webhook events with stored authenticated provider checks.

    This local read cannot send mail. Missing evidence never implies delivery.
    """
    if not provider_ids:
        return {}
    from app.services.delivery_observations import merge
    path = Path(request.app.state.data_dir) / 'moses_resend_delivery_events.json'
    if not path.exists():
        return merge(path.parent, provider_ids, {})
    # The webhook uses this exact flock path while updating its ledger. A
    # corrupt ledger fails closed instead of silently showing a false status.
    from app.services.moses_resend_events import _locked as events_locked
    # The webhook atomically replaces the file. Read-only reports can take
    # one snapshot without creating a lock file or delaying the sender.
    snapshot = invalid_providers is not None or getattr(request, '_read_only_report', False) is True
    with nullcontext() if snapshot else events_locked(path):
        try:
            rows = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError) as exc:
            raise HTTPException(503, 'Resend delivery event history cannot be read') from exc
    if not isinstance(rows, list):
        raise HTTPException(503, 'Resend delivery event history is invalid')
    # Do not apply an event to any document other than the one whose Resend
    # provider message ID matches. If multiple events exist, use event time,
    # not arrival order, with event ID as a deterministic tie-breaker.
    latest = {}
    for event in rows:
        if not isinstance(event, dict):
            raise HTTPException(503, 'Resend delivery event history is invalid')
        provider_id = event.get('provider_message_id')
        if provider_id not in provider_ids:
            continue
        occurred = event.get('occurred_at')
        event_id = event.get('event_id')
        state = event.get('delivery_status')
        from app.services.moses_resend_events import EVENT_STATES
        if (not isinstance(occurred, str) or not isinstance(event_id, str)
                or state not in EVENT_STATES.values()):
            # Only a read-only activity report may quarantine a bad badge.
            # All send/history paths still fail closed on invalid evidence.
            if invalid_providers is not None:
                invalid_providers.add(provider_id)
                continue
            raise HTTPException(503, 'Resend delivery event history is invalid')
        key = (occurred, event_id)
        if provider_id not in latest or key > latest[provider_id][0]:
            latest[provider_id] = (key, state)
    events = {provider_id: {'delivery_status': item[1], 'delivery_event_at': item[0][0]}
              for provider_id, item in latest.items()}
    return merge(path.parent, provider_ids, events)


def history(request, kind, number):
    _guard(request, kind)
    prefix = KINDS.get(kind)
    if not prefix or not re.fullmatch(prefix + r'[0-9]{5,}', number or '', re.I):
        raise HTTPException(422, 'Use an exact saved estimate or invoice number')
    from app.services.pds_center_delivery import import_previous
    import_previous(request)
    path = _file(request)
    with _locked(path):
        rows = [r for r in _load(path)
                if r.get('snapshot', {}).get('kind') == kind
                and str(r.get('snapshot', {}).get('number') or '').upper() == number.upper()][-50:]
    provider_ids = {r.get('provider_message_id') for r in rows
                    if isinstance(r.get('provider_message_id'), str) and r['provider_message_id']}
    events = _delivery_events(request, provider_ids)
    output = []
    for row in rows:
        item = _public(row)
        eligible = (getattr(request.state, 'auth_role', None) == 'office_admin'
                    and row.get('state') == 'uncertain'
                    and row.get('provider_message_id') in (None, '')
                    and row.get('delivery_status') in (None, '', 'not_confirmed')
                    and isinstance(row.get('fingerprint'), str)
                    and bool(re.fullmatch(r'[a-f0-9]{64}', row['fingerprint']))
                    and isinstance(row.get('snapshot'), dict)
                    and _fingerprint(row['snapshot']) == row['fingerprint'])
        item['can_resolve_unsent'] = eligible
        if eligible:
            item['resolution_fingerprint'] = row['fingerprint']
        # 'sent' means Resend accepted the request, not recipient delivery.
        observed = events.get(row.get('provider_message_id'))
        if observed:
            item.update(observed)
        else:
            item['delivery_status'] = ('not_confirmed' if row.get('state') in ('sending', 'uncertain')
                                       else (row.get('delivery_status') or 'not_sent'))
            item['delivery_event_at'] = None
        output.append(item)
    return output
