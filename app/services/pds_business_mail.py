"""Private PDS business correspondence. A saved revision is the unit of approval."""
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re

from fastapi import HTTPException
from pydantic import BaseModel, Field
from app.services import pds_mail_routing as routing
from app.services.pds_mail_signature import signed_text
from app.services.pds_roles import can_view_prices, scope_text
from app.services.directory_history import visible_row
from app.services import moses_chat_files as files, moses_email_transport as transport
from app.services.file_transaction import atomic_write_text, file_transaction
from app.services.moses_pds_document_email import _mailboxes
from app.services.moses_pds_po_sources_613 import _suppliers
from app.services.pds_account_recipients import directory as account_directory
from app.routers.pds_supplier_quotes import MAX_FILES, MAX_FILE_BYTES, MAX_TOTAL_BYTES, _file_type


INVOICE_LIMIT = 10 * 1024 * 1024


class Draft(BaseModel):
    answer_revision: str = Field(default='',max_length=64)
    supplier_request: bool | None = None
    version: int = Field(default=0, ge=0)
    to: str = Field(default='', max_length=3400)
    cc: str = Field(default='', max_length=3400)
    subject: str = Field(default='', max_length=180)
    body: str = Field(default='', max_length=12000)
    attachment_ids: list[str] = Field(default_factory=list, max_length=MAX_FILES)


def guard(request):
    user = getattr(request.state, 'auth_user', None)
    if not isinstance(user, dict) or not user.get('id'):
        raise HTTPException(401, 'Sign in to use business email.')
    if request.session.get('active_platform') != 'pds' or request.state.auth_role not in ('office_admin', 'office', 'lead', 'hybrid', 'tech'):
        raise HTTPException(403, 'PDS staff access is required for business email.')
    if request.state.auth_role == 'tech' and user.get('role') not in {'tech', 'lead', 'hybrid'}:
        raise HTTPException(403, 'Sign in again to confirm your field account.')
    return str(user['id'])


def settings(request):
    guard(request)
    return {'from': routing.MOSES,
            'reply_to': routing.MOSES}


def directory(request):
    guard(request)
    items = []
    def add(kind, name, raw, company=''):
        if not raw or not name:
            return
        try:
            emails = _mailboxes(raw, field='Directory')
        except HTTPException:
            return
        for address in emails:
            items.append(dict(kind=kind, name=name, email=address, company=company or ''))
    for row in _suppliers(request):
        add('Supplier', row.get('name'), row.get('email'))
    crm = getattr(request.app.state, 'crm_store', None)
    if crm:
        for customer in crm.list_customers():
            row = visible_row(request, customer)
            name = row.get('company_name')
            add('Customer', name, row.get('email'))
            if name and can_view_prices(request) and row.get('invoice_email') != row.get('email'):
                add('Accounts payable', name + ' AP', row.get('invoice_email'), name)
        for contact in crm.list_contacts():
            row = visible_row(request, contact)
            add('Contact', row.get('name'), row.get('email'), row.get('company_name'))
    for row in account_directory(request)['items']:
        add('Staff', row['name'], row['email'])
    return sorted(items, key=lambda item: (item['name'].casefold(), item['kind']))


def folder(request):
    actor = guard(request)
    return Path(request.app.state.data_dir) / 'pds_business_mail' / sha256(actor.encode()).hexdigest()


def path_for(request, ident):
    base = folder(request)
    if not re.fullmatch(r'[a-f0-9]{32}', ident):
        raise HTTPException(404, 'Email draft unavailable.')
    return base / (ident + '.json')


def visible_message(request, row):
    """A staff member can retain their mailbox after moving to a field role."""
    if can_view_prices(request):
        return True
    if any(row.get(key) for key in ('invoice_reminder', 'estimate_file', 'case_id')):
        return False
    for key in ('subject', 'body', 'sent_text'):
        text = ' '.join(str(row.get(key) or '').split())
        if scope_text(text) != text:
            return False
    return True


def _require_visible(request, row):
    if not visible_message(request, row):
        raise HTTPException(403, 'PDS office access required for financial correspondence.')


def load(request, ident):
    path = path_for(request, ident)
    if not path.is_file():
        raise HTTPException(404, 'Email draft unavailable.')
    row = json.loads(path.read_text())
    _require_visible(request, row)
    if row.get('case_id'):
        from app.services.pds_center_access import require
        require(request)
    return row


def history(request, limit=200):
    from app.services.pds_center_access import unlocked
    paths = sorted(folder(request).glob('*.json'), key=lambda p: p.stat().st_mtime_ns, reverse=True)
    return [{k: row[k] for k in ('id', 'subject', 'to', 'cc', 'status', 'updated_at')}
            for path in paths[:limit] for row in [json.loads(path.read_text())]
            if visible_message(request, row) and (not row.get('case_id') or unlocked(request))]


def persist(path, row):
    row['updated_at'] = datetime.now(timezone.utc).isoformat()
    atomic_write_text(path, json.dumps(row, ensure_ascii=False))


def attachments(request, keys, *, contents=False, invoice_file=None):
    result = []
    total = 0
    for key in dict.fromkeys(keys):
        meta, dest = files.read(request, key)
        original = dest / 'original'
        size = original.stat().st_size
        total += size
        limit = INVOICE_LIMIT if key == invoice_file and meta['mime']=='application/pdf' else MAX_FILE_BYTES
        if size > limit or total > MAX_TOTAL_BYTES:
            raise HTTPException(422, 'Choose files up to 4 MB each and 12 MB total.')
        item = dict(id=key, filename=meta['name'], mime=meta['mime'], size=size, sha256=meta['sha256'])
        if contents:
            raw = original.read_bytes()
            if sha256(raw).hexdigest() != item['sha256']:
                raise HTTPException(409, 'The attachment changed. Review the file before sending.')
            _file_type(item['filename'], raw)
            item['content'] = raw
        result.append(item)
    return result


def approver_address(request):
    user = request.state.auth_user
    if address:=routing.staff_email(request):
        return address
    if user.get('email'):
        addresses = _mailboxes(user['email'], field='Approver')
        if len(addresses) == 1:
            return addresses[0]
    if getattr(request.app.state, 'users_store', None):
        return next((r['email'] for r in account_directory(request)['items']
                     if r['employee_id'] == str(user['id'])), '')
    return ''


def _verified_answer(request,case_id,info,recipients):
    from app.routers.pds_moses_center import database
    from app.services import pds_customer_answers
    with database(request) as db:
        incoming=db.execute('SELECT data FROM cases WHERE id=?',(case_id,)).fetchone()
    if not incoming:
        raise HTTPException(409,'Reopen the original customer request before replying.')
    return pds_customer_answers.verify(request,json.loads(incoming[0]),info,recipients)


def save(request, ident, draft, *, reminder=None, case_id=None, estimate_file=None, cc_reviewed=False, answer_info=None):
    path = path_for(request, ident)
    _require_visible(request, dict(invoice_reminder=reminder, estimate_file=estimate_file, case_id=case_id,
                                   subject=draft.subject, body=draft.body))
    to = _mailboxes(draft.to, field='To')
    cc = [x for x in _mailboxes(draft.cc, field='CC') if x.casefold() not in {y.casefold() for y in to}]
    if any(ord(c) < 32 or ord(c) == 127 for c in draft.subject) or '\x00' in draft.body:
        raise HTTPException(422, 'Use a single-line subject and plain text message.')
    fields = dict(to=to, cc=cc, subject=draft.subject.strip(), body=draft.body.strip(), **settings(request))
    with file_transaction(path):
        row = load(request, ident) if path.exists() else dict(id=ident, version=0, status='draft')
        invoice_file = (reminder or row.get('invoice_reminder') or {}).get('invoice_file')
        if invoice_file and invoice_file not in draft.attachment_ids:
            raise HTTPException(409, 'Keep the verified invoice attached to the reminder.')
        fields['attachments']=attachments(request,draft.attachment_ids,invoice_file=invoice_file)
        if estimate_file:
            fields['estimate_file'] = estimate_file
        if reminder or row.get('invoice_reminder'):
            department = 'invoice'
        elif estimate_file or row.get('estimate_file'):
            department = 'estimate'
        else:
            from app.services.pds_mail_signature import split_disclosure
            department = split_disclosure(row.get('body', ''))[1]
        fields['body'] = signed_text(fields['body'], department)
        if case_id or row.get('case_id'):
            fields['case_id'] = case_id or row['case_id']
            if answer_info:
                fields['customer_answer']=answer_info
            elif draft.answer_revision or row.get('customer_answer'):
                expected={'revision':draft.answer_revision} if draft.answer_revision else row['customer_answer']
                fields['customer_answer']=_verified_answer(request,fields['case_id'],expected,to+cc)['info']
            if fields.get('customer_answer',{}).get('copy') and fields['attachments']:
                raise HTTPException(409,'Only the original PDF can accompany this copy request.')
            fields['reply_to'] = 'moses@prioritydoors.com'
        elif reminder or row.get('invoice_reminder'):
            fields['cc'] = routing.reminder_copies(to)
        elif ((draft.supplier_request if draft.supplier_request is not None else row.get('supplier_request'))
              and not fields.get('estimate_file') and not row.get('estimate_file')):
            # An RFQ is vendor correspondence, never a department distribution.
            # The sender can explicitly name other people in freeform mail.
            fields['supplier_request']=True
            staff=routing.staff_email(request)
            selected=[addr for addr in cc if addr.casefold() not in routing.OFFICE]
            fields['cc']=transport.merged_cc(to,selected,[staff])
        elif cc_reviewed or row.get('cc_reviewed'):
            fields['cc_reviewed']=True
        else:
            if row.get('supplier_request'):
                fields['supplier_request']=False
            fields['cc'] = routing.copies(request, to, cc)
        if row['status'] != 'draft':
            raise HTTPException(409, 'This message has already been submitted or needs delivery review.')
        if all(row.get(k) == v for k, v in fields.items()):
            return row
        if row['version'] != draft.version:
            raise HTTPException(409, 'This draft changed. Reopen it before editing or sending.')
        if reminder:
            row['invoice_reminder'] = reminder
        row.update(fields, version=draft.version + 1)
        persist(path, row)
        return row


def submit(request, ident, version):
    path = path_for(request, ident)
    with file_transaction(path):
        row = load(request, ident)
        if row['version'] != version:
            raise HTTPException(409, 'Review the latest draft before sending.')
        if row['status'] == 'submitted':
            return row
        if row['status'] != 'draft':
            raise HTTPException(409, 'A submission is awaiting provider review. Check Resend before sending again.')
        if not (row['to'] and row['subject'] and row['body']):
            raise HTTPException(422, 'Add a recipient, subject and message before sending.')
        identity = settings(request)
        if row.get('case_id'):
            identity['reply_to'] = 'moses@prioritydoors.com'
        if any(row[k] != v for k, v in identity.items()):
            raise HTTPException(409, 'The sending identity changed. Save and review the message again.')
        answer=None
        if row.get('customer_answer'):
            answer=_verified_answer(request,row['case_id'],row['customer_answer'],row['to']+row['cc'])
        transport.ready(row['from'])
        if len(_mailboxes(row['reply_to'], field='Reply-To')) != 1:
            raise HTTPException(422, 'Configure a valid PDS reply-to address.')
        invoice_file = (row.get('invoice_reminder') or {}).get('invoice_file')
        parts = attachments(request, [a['id'] for a in row['attachments']], contents=True,invoice_file=invoice_file)
        if [a['sha256'] for a in parts] != [a['sha256'] for a in row['attachments']]:
            raise HTTPException(409, 'Review the changed attachments before sending.')
        if answer and answer['attachment']:
            # The draft stores the approved digest. Re-read the exact original only in memory.
            if parts or answer['info']['copy']!=row['customer_answer'].get('copy'):
                raise HTTPException(409,'Review the original PDF again before sending.')
            name,raw=answer['attachment']
            parts.append(dict(**answer['info']['copy'],mime='application/pdf',size=len(raw),content=raw))
        if row.get('estimate_file'):
            name = row['estimate_file']
            estimate_path = request.app.state.documents_store.dir / name
            matches = [item for item in parts if item['filename'] == name]
            if len(matches)!=1 or not estimate_path.is_file() or sha256(estimate_path.read_bytes()).hexdigest()!=matches[0]['sha256']:
                raise HTTPException(409, 'The estimate changed. Attach its current PDF and review again.')
        outgoing = {k: row[k] for k in ('from','reply_to','to','cc','subject')}
        outgoing.update(text=signed_text(row['body']), attachments=parts)
        if row.get('case_id'):
            from app.routers.pds_moses_center import database
            from app.services.pds_mail_threads import reply_headers
            with database(request) as db:
                incoming=db.execute('SELECT data FROM cases WHERE id=?',(row['case_id'],)).fetchone()
            if incoming:
                outgoing['thread_headers']=reply_headers(json.loads(incoming[0]),row['to'])
        user = request.state.auth_user
        row.update(sent_by=str(user['id']), sent_by_name=user.get('name') or user.get('username') or '')
        reminder = row.get('invoice_reminder')
        if reminder:
            from app.services import pds_invoice_tracker as tracker
            row['cc'] = outgoing['cc'] = routing.reminder_copies(row['to'])
            outgoing['html'] = tracker.record_manual(request, row, 'Sending')
            if invoice_file:
                outgoing['verified_invoice_id'] = invoice_file
        row['status'] = 'needs_review'
        persist(path, row)
        try:
            result = transport.send_resend(outgoing, idempotency_key=f'pds-business-{ident}-{version}')
            receipt = transport.delivery_receipt(result)
        except Exception as exc:
            if reminder:
                tracker.record_manual(request, row, 'Check delivery')
            raise HTTPException(502, 'Provider acceptance is uncertain. Check Resend before retrying this message.') from exc
        row.update(status='submitted', provider_id=receipt['provider_message_id'], sent_text=outgoing['text'])
        persist(path, row)
        if row.get('case_id') and row.get('estimate_file'):
            from app.services.pds_center_delivery import sync_accepted
            try:
                sync_accepted(request,row)
            except Exception:
                # The provider already accepted the message. Keep its receipt available for reconciliation.
                import logging
                logging.getLogger(__name__).exception('Accepted estimate needs document history sync')
                (path.parent.parent/'.estimate-receipts-v1').unlink(missing_ok=True)
        if reminder:
            try:
                tracker.record_manual(request, row, 'Accepted')
            except Exception:
                # Acceptance is durable. Never present a history-sync failure as a failed send.
                import logging
                logging.getLogger(__name__).exception('Accepted reminder needs receivables history sync')
                row['history_warning']='The provider accepted this email. Receivables history needs review.'
        return row
