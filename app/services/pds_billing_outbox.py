"""One independent PDS review per checked document. No stored proposal until approval."""
import os

from fastapi import HTTPException

from app.services.pds_invoice_purpose import is_invoice_copy
from app.services import pds_moses_batch as board, pds_invoice_card
from app.services import moses_pds_document_email as mail


def _check(condition, message):
    if not condition:
        raise HTTPException(409, message)


def _audience(request, row, doc):
    """Require the site's or customer's saved address, never a guessed AP contact."""
    jid = row['job_id']
    job = board.queue.job_index(request).get(jid, {}) if jid else {}
    if jid:
        _check(job and str(job.get('status', '')).casefold() not in ('cancelled', 'canceled', 'done'),
               'Check the job status before sending.')
    else:
        _check(not doc.get('job_number') and not doc.get('job_id'), 'Check the job link on the document.')
    cid = doc.get('customer_id') or job.get('customer_id') or row.get('billing_id')
    if cid:
        customers = [c for c in request.app.state.crm_store.list_customers() if c['id'] == cid]
        _check(len(customers) == 1 and not customers[0].get('deactivated_at')
               and customers[0].get('active') is not False, 'Check the linked customer.')
        customer = customers[0]
        name = lambda text: ' '.join(str(text or '').casefold().split())
        _check(name(customer.get('company_name')) == name(doc.get('customer'))
               and (not jid or not job.get('customer_id') or job['customer_id'] == cid),
               'The saved customer and this document differ. Check the billing account.')
    else:
        customer = {}
    if row['kind'] == 'invoice':
        raw = job.get('invoice_email') or customer.get('invoice_email')
        _check(raw, 'No AP email. Add a billing address or review this invoice individually.')
    else:
        raw = job.get('contact_email') or job.get('email') or job.get('customer_email') or customer.get('email')
        _check(raw, 'No estimate recipient. Choose the contact in the document.')
    recipients = mail._mailboxes(raw, field='Customer email')
    _check(recipients, 'Check the customer email.')
    return recipients, [cid, customer.get('payment_terms'), job.get('tax_rate')]


def _current(request, kind, job_id, number, revision=None, verified_lines=False):
    board.guard(request, True)
    mail._guard(request, kind)
    _check(os.getenv('MOSES_PDS_DOCUMENT_SEND_ENABLED', '').strip().lower() == 'true',
           'Document email is disabled. Check delivery settings.')
    rows = [r for r in board.rows(request, saved=True, focus=(job_id,kind))
            if (r['kind'],r['job_id'],r['number']) == (kind,job_id,number)]
    _check(len(rows) == 1, 'Document unavailable or already processed. Refresh the board.')
    row = rows[0]
    _check(not row.get('upload_receipt') and not row.get('sent_at') and not row.get('deferred'),
           'Already processed or set aside. Refresh the board.')
    _check(not row.get('upload'), 'Portal upload required. Open this document to upload it.')
    _check(not job_id or not row['archive_only'] or row['delivery_lane'] == 'Ready to email',
           'Review this older document individually.')
    if revision is not None:
        _check((row.get('revision') or row.get('upload_version')) == revision,
               'The draft or job changed. Refresh the board.')
    if verified_lines:
        _check(not number and row.get('verify_lines'), 'Recheck the displayed parts and prices.')
    else:
        _check(not row['issues'], (row['issues'] or [''])[0])
    if number:
        doc = request.app.state.documents_store.get_document(number + '.pdf') or {}
        _check(row.get('upload_version') == board.signature(doc), 'The saved document changed. Review it again.')
    else:
        _check(row.get('can_stage') or verified_lines, 'Finish the draft in the editor.')
        doc = board.read_packet(board.packet_path(request, job_id, kind)).get('editor', {})
    issues = board.blockers(doc)
    _check(not issues, (issues or [''])[0])
    summary = pds_invoice_card.summary(doc, row['address'])
    _check(summary['amount'] is not None and summary['tax_rate'] is not None,
           'Check the quantities, prices and sales tax.')
    audience, rules = _audience(request, row, doc)
    return row, summary, audience, rules


def _preview(request, kind, job_id, number, current):
    row, totals, audience, rules = current
    snap = mail._snapshot(request, kind, number)
    _check(snap['job_id'] == job_id and snap['to_recipients'] == audience,
           'Billing details changed. Check this document individually.')
    _check(snap['job_flow_status'].casefold() not in ('cancelled','canceled','done'),
           'Check the job status before sending.')
    fp = mail._fingerprint(snap)
    for event in mail._load(mail._file(request)):
        previous = event.get('snapshot', {})
        if (previous.get('kind'),previous.get('number')) != (kind,number):
            continue
        if event.get('state') == 'sent' and is_invoice_copy(previous):
            continue
        _check(event.get('state') not in ('sending','uncertain','sent'),
               'A send is already on file. Check delivery history before trying again.')
        if event.get('state') == 'pending':
            _check(event.get('fingerprint') == fp, 'A different email is pending. Review it individually.')
    token = board.signature([mail._actor(request), row.get('revision'), row['upload_version'], rules, fp])
    return dict(kind=kind, number=number, job_id=job_id, revision=token, customer=snap['customer'],
                to=audience, cc=snap['cc_recipients'], subject=snap['subject'], text=snap['text'],
                filename=snap['filename'], reference=snap.get('quickbooks_number',''),
                warning=snap.get('message_warning',''), totals=totals, scope=row['scope']), fp


def review(request, kind, job_id, number, revision, verified_lines=False):
    current = _current(request, kind, job_id, number, revision, verified_lines)
    if not number:
        number = board.stage_delivery(request,kind,job_id,'',revision,verified_lines=verified_lines)['number']
        current = _current(request, kind, job_id, number)
    return _preview(request, kind, job_id, number, current)[0]


def approve(request, kind, job_id, number, revision, approve):
    board.guard(request, True)
    if approve is not True or not number:
        raise HTTPException(422, 'Review and approve this email before sending.')
    current = _current(request, kind, job_id, number)
    preview, fingerprint = _preview(request, kind, job_id, number, current)
    _check(preview['revision'] == revision, 'The recipients, document or job changed. Review this email again.')
    # Reuse the single-document mail ledger, PDF verification, idempotency and status updates.
    proposal_id = mail.propose(request,kind,number)['proposal']['id']
    event = next((e for e in mail._load(mail._file(request)) if e['id'] == proposal_id), {})
    _check(event.get('state') == 'pending' and event.get('fingerprint') == fingerprint
           and not event.get('resend_of'), 'The email changed during approval. Review it again.')
    return mail.decide(request, proposal_id, True, use_saved_recipients=True)
