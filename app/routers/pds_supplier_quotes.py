"""PDS supplier-pricing queue, attachments and approval-gated Resend requests.

Requests and attachments live under existing durable PDS data storage. A supplier
reply is recorded by authorized staff; provider acceptance is not inbox delivery.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from hashlib import sha256
import re
from uuid import uuid4
from contextlib import contextmanager
import fcntl
import json
import os

from fastapi import APIRouter, HTTPException, Request, UploadFile, File, Form
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, StrictBool
from app.services import pds_mail_routing as routing
from app.services.pds_supplier_archive import write_guard, validate_references, is_archived

router = APIRouter(prefix='/pds-supplier-quotes', tags=['pds-supplier-quotes'])
STATES = {'draft', 'awaiting_supplier', 'quote_received', 'ready_for_estimate', 'closed'}
# Bounded RFQ documents, not inventory images or public web files.
FILE_TYPES = {'.pdf': 'application/pdf', '.png': 'image/png', '.jpg': 'image/jpeg',
              '.jpeg': 'image/jpeg', '.webp': 'image/webp'}
MAX_FILE_BYTES = 4 * 1024 * 1024
MAX_FILES = 8
MAX_TOTAL_BYTES = 12 * 1024 * 1024


class QuoteDraft(BaseModel):
    # Recipient belongs to this RFQ. The saved supplier's address is never overwritten.
    recipient_email: str | None = Field(default=None, max_length=254)
    expected_update: str | None = Field(default=None,max_length=64)
    supplier_id: str = Field(default='', max_length=100)
    supplier_name: str = Field(default='', max_length=200)
    supplier_email: str = Field(default='', max_length=254)
    job_number: str = Field(default='', max_length=100)
    description: str = Field(min_length=3, max_length=2500)
    quantity: int = Field(default=1, ge=1, le=100000)
    notes: str = Field(default='', max_length=2000)
    email_subject: str = Field(default='', max_length=180)
    email_message: str = Field(default='', max_length=2000)


class QuoteUpdate(BaseModel):
    status: str
    supplier_quote_number: str = Field(default='', max_length=160)
    supplier_cost: float | None = Field(default=None, ge=0, le=100000000)
    lead_time: str = Field(default='', max_length=200)
    note: str = Field(default='', max_length=1000)


def _auth(request: Request, *, write: bool = False):
    user = getattr(request.state, 'auth_user', None)
    role = str(getattr(request.state, 'auth_role', '') or '')
    if not isinstance(user, dict) or role not in ('tech', 'hybrid', 'lead', 'office', 'office_admin'):
        raise HTTPException(401, 'Sign in to PDS')
    if request.session.get('active_platform', 'pds') != 'pds':
        raise HTTPException(403, 'Switch to PDS workspace')
    from app.services.pds_roles import can_view_prices
    if not can_view_prices(request):
        raise HTTPException(403, 'Office permission required for supplier quotes')
    return {'id': str(user.get('id') or user.get('username') or '')[:120],
            'name': str(user.get('name') or user.get('username') or 'Staff')[:120],
            'role': role}


def _folder(request):
    root = Path(str(getattr(request.app.state, 'data_dir', '') or ''))
    if not str(getattr(request.app.state, 'data_dir', '') or ''):
        raise HTTPException(503, 'Durable data storage not configured')
    return root / 'pds_supplier_quotes'


@contextmanager
def _locked(request):
    folder = _folder(request)
    folder.mkdir(parents=True, exist_ok=True)
    with write_guard(request), (folder / 'lock').open('a+') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield folder / 'requests.json'
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _read(path):
    if not path.exists():
        return []
    try:
        result = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise HTTPException(503, 'Supplier quote history cannot be read') from exc
    if not isinstance(result, list):
        raise HTTPException(503, 'Supplier quote history needs review')
    return result


def _save(path, items):
    tmp = path.with_name(path.name + '.' + uuid4().hex + '.tmp')
    try:
        with tmp.open('w', encoding='utf-8') as fh:
            json.dump(items, fh, indent=2, ensure_ascii=False)
            fh.flush()
            os.fsync(fh.fileno())
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def _now():
    return datetime.now(timezone.utc).isoformat()


def _supplier(request, supplier_id, supplier_name, supplier_email):
    from app.routers.pds_purchase_orders import _read as read, _supplier_path
    saved = read(_supplier_path(request), [])
    if supplier_id:
        record = next((s for s in saved if str(s.get('id')) == supplier_id and not s.get('deactivated_at') and not is_archived(s)), None)
        if not record:
            raise HTTPException(422, 'Select an active saved supplier')
        # Never let an arbitrary email override a saved supplier identity.
        return record.get('name', ''), record.get('email', '')
    name = supplier_name.strip()
    if not name:
        raise HTTPException(422, 'Supplier required')
    if supplier_email and ('@' not in supplier_email or '\r' in supplier_email or '\n' in supplier_email):
        raise HTTPException(422, 'Invalid supplier email')
    return name, supplier_email.strip()


def _email_readiness(recipient: str = '') -> dict:
    """Safe, read-only configuration check; no key or outbound request is exposed."""
    from app.services.moses_delivery import _email
    sender = routing.MOSES
    reply = routing.MOSES
    problems = []
    if not _email(sender):
        problems.append('Configure a valid PDS sender address.')
    if os.getenv('MOSES_EMAIL_PROVIDER', '').strip().lower() != 'resend':
        problems.append('Set MOSES_EMAIL_PROVIDER=resend in Render.')
    if not os.getenv('RESEND_API_KEY', '').startswith('re_'):
        problems.append('Configure RESEND_API_KEY as a Render secret.')
    if not _email(reply):
        problems.append('Set a valid PDS_SUPPLIER_QUOTES_REPLY_TO address.')
    if recipient and not _email(recipient):
        problems.append('The saved supplier needs a valid email address.')
    return {'from': sender, 'reply_to': reply, 'send_ready': not problems,
            'setup_issues': problems}


@router.get('/config')
def supplier_quote_email_config(request: Request):
    _auth(request, write=True)
    return {**_email_readiness(), 'staff_copy':routing.staff_email(request) if getattr(request,'app',None) else ''}


@router.get('')
def list_quotes(request: Request, q: str = '', status: str = ''):
    _auth(request)
    with _locked(request) as path:
        rows = _read(path)
    query = q.casefold().strip()
    items = [r for r in rows if not r.get('discarded_at') and (not status or r.get('status') == status) and
             (not query or query in ' '.join(str(r.get(k) or '') for k in
             ('supplier_name', 'job_number', 'description', 'supplier_quote_number')).casefold())]
    return {'items': sorted(items, key=lambda x: x.get('updated_at', ''), reverse=True)[:500]}


def _recipient(raw):
    from app.services.moses_pds_document_email import _mailboxes
    if raw is None:
        return None
    if any(ch in raw for ch in '\r\n,;') or raw.strip() and raw.count('@')!=1:
        raise HTTPException(422, 'Enter one supplier email address.')
    items = _mailboxes(raw,field='Supplier',maximum=1)
    return items[0] if items else ''


@router.post('')
def create_quote(payload: QuoteDraft, request: Request):
    actor = _auth(request, write=True)
    name, email = _supplier(request, payload.supplier_id, payload.supplier_name, payload.supplier_email)
    if len(payload.description.strip())<3:
        raise HTTPException(422,'Describe the requested pricing.')
    now = _now()
    row = {'id': uuid4().hex, 'recipient_email': _recipient(payload.recipient_email), 'supplier_id': payload.supplier_id,
           'supplier_name': name, 'supplier_email': email,
           'job_number': payload.job_number.strip(), 'description': payload.description.strip(),
           'quantity': payload.quantity, 'notes': payload.notes.strip(),
           'email_subject': payload.email_subject.strip(),
           'email_message': payload.email_message.strip(), 'attachments': [],
           'status': 'draft', 'supplier_quote_number': '', 'supplier_cost': None,
           'lead_time': '', 'created_at': now, 'updated_at': now,
           'created_by': actor['name'], 'created_by_id': actor['id'],
           'history': [{'status': 'draft', 'at': now, 'by': actor['name'],
                        'action': 'created', 'note': 'Request saved; no email sent'}]}
    with _locked(request) as path:
        # Recheck under the archive lock; the supplier may have changed since
        # request validation, and a new reference must not race batch removal.
        row['supplier_name'],row['supplier_email']=_supplier(request,payload.supplier_id,payload.supplier_name,payload.supplier_email)
        validate_references(request,row)
        rows = _read(path)
        rows.append(row)
        _save(path, rows)
    return {'item': row}


def _safe_subject(row):
    subject = (row.get('email_subject') or '').strip() or (
        'PDS Supplier Pricing Request')
    if any(c in subject for c in '\r\n'):
        raise HTTPException(422, 'Invalid email subject')
    return subject[:180]


def _email_details(row, supplier_name):
    """One readable supplier request, without internal job IDs or imposed quantities.

    Job linkage and quantity remain internal metadata. The office composes the
    requested scope directly; include quantities in that description if needed.
    This exact text is used for preview and Resend delivery.
    """
    scope = str(row.get('description') or '').strip()
    message = [f'Hello {supplier_name},', '',
               'Please provide a quote for the following:', '', scope]
    if row.get('notes'):
        message.extend(['', str(row['notes']).strip()])
    if row.get('email_message'):
        message.extend(['', str(row['email_message']).strip()])
    message.extend(['', 'Please include pricing, availability, lead time and any applicable freight charges.', '',
                    'Thank you,', 'Priority Door Systems'])
    return '\n'.join(message)


def _attachment_file(request, quote_id, attachment):
    """File name is generated server-side, never controlled by the uploader."""
    identifier = str(attachment.get('id') or '')
    ext = str(attachment.get('extension') or '')
    if not re.fullmatch('[a-f0-9]{32}', quote_id) or not re.fullmatch('[a-f0-9]{32}', identifier) or ext not in FILE_TYPES:
        raise HTTPException(503, 'Saved supplier attachment reference invalid')
    return _folder(request) / 'attachments' / quote_id / (identifier + ext)


def _find_quote(rows, quote_id):
    row = next((r for r in rows if r.get('id') == quote_id), None)
    if not row:
        raise HTTPException(404, 'Supplier quote request not found')
    return row


def _file_type(filename, content):
    name = str(filename or '')
    if not name or len(name) > 160 or '/' in name or '\\' in name or any(ord(ch) < 32 for ch in name):
        raise HTTPException(422, 'Invalid attachment name')
    ext = Path(name).suffix.lower()
    if ext not in FILE_TYPES:
        raise HTTPException(422, 'Attach PDF, PNG, JPEG or WebP files only')
    valid = {'.pdf': content.startswith(b'%PDF'),
             '.png': content.startswith(b'\x89PNG\r\n\x1a\n'),
             '.jpg': content.startswith(b'\xff\xd8\xff'),
             '.jpeg': content.startswith(b'\xff\xd8\xff'),
             '.webp': content.startswith(b'RIFF') and content[8:12] == b'WEBP'}
    if not valid[ext]:
        raise HTTPException(422, 'File content does not match its extension')
    return ext, FILE_TYPES[ext]


@router.put('/{quote_id}/draft')
def edit_quote_draft(quote_id: str, payload: QuoteDraft, request: Request):
    actor = _auth(request, write=True)
    name, email = _supplier(request, payload.supplier_id, payload.supplier_name, payload.supplier_email)
    with _locked(request) as path:
        name,email=_supplier(request,payload.supplier_id,payload.supplier_name,payload.supplier_email)
        validate_references(request,{'supplier_id':payload.supplier_id,'supplier_name':name})
        rows = _read(path)
        row = _find_quote(rows, quote_id)
        if row.get('status') != 'draft' or row.get('send_intent_id'):
            raise HTTPException(409, 'Only unsent drafts may be edited')
        if payload.expected_update is not None and row.get('updated_at')!=payload.expected_update:
            raise HTTPException(409, 'This draft changed. Reopen it to see the latest recipient and attachments.')
        if len(payload.description.strip())<3:
            raise HTTPException(422,'Describe the requested pricing.')
        if payload.recipient_email is not None or payload.supplier_id!=row.get('supplier_id'):
            row['recipient_email']=_recipient(payload.recipient_email)
        row.update(supplier_id=payload.supplier_id, supplier_name=name, supplier_email=email,
                   job_number=payload.job_number.strip(), description=payload.description.strip(),
                   quantity=payload.quantity, notes=payload.notes.strip(),
                   email_subject=payload.email_subject.strip(), email_message=payload.email_message.strip(),
                   updated_at=_now(), updated_by=actor['name'])
        row.setdefault('history', []).append({'action': 'draft_edited', 'status': 'draft',
                                             'at': row['updated_at'], 'by': actor['name']})
        _save(path, rows)
    return {'item': row}


@router.post('/{quote_id}/attachments')
async def upload_quote_attachment(quote_id: str, request: Request,
                                  file: UploadFile = File(...), purpose: str = Form('request')):
    actor = _auth(request, write=True)
    if purpose not in ('request', 'response'):
        raise HTTPException(422, 'Invalid attachment purpose')
    try:
        content = await file.read(MAX_FILE_BYTES + 1)
    finally:
        await file.close()
    if not content or len(content) > MAX_FILE_BYTES:
        raise HTTPException(413, 'Each attachment must be 4 MB or smaller')
    extension, mime = _file_type(file.filename, content)
    with _locked(request) as path:
        rows = _read(path)
        row = _find_quote(rows, quote_id)
        status = row.get('status')
        if purpose == 'request' and status != 'draft':
            raise HTTPException(409, 'Request attachments can only be added before sending')
        if purpose == 'response' and status not in ('awaiting_supplier', 'quote_received', 'ready_for_estimate'):
            raise HTTPException(409, 'Record a supplier response after the request has been sent')
        existing = row.setdefault('attachments', [])
        if len(existing) >= MAX_FILES or sum(int(a.get('size') or 0) for a in existing) + len(content) > MAX_TOTAL_BYTES:
            raise HTTPException(413, 'Supplier request attachment limit reached')
        digest = sha256(content).hexdigest()
        if any(a.get('sha256') == digest and a.get('purpose') == purpose for a in existing):
            raise HTTPException(409, 'This file is already attached')
        entry = {'id': uuid4().hex, 'filename': file.filename, 'extension': extension,
                 'mime': mime, 'size': len(content), 'sha256': digest,
                 'purpose': purpose, 'uploaded_at': _now(), 'uploaded_by': actor['name']}
        location = _attachment_file(request, quote_id, entry)
        location.parent.mkdir(parents=True, exist_ok=True)
        try:
            with location.open('xb') as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            existing.append(entry)
            row['updated_at'] = entry['uploaded_at']
            row.setdefault('history', []).append({'action': 'attachment_added',
                  'status': status, 'at': entry['uploaded_at'], 'by': actor['name'],
                  'note': purpose + ': ' + file.filename})
            _save(path, rows)
        except Exception:
            location.unlink(missing_ok=True)
            raise
    return {'attachment': entry, 'item': row}


@router.get('/{quote_id}/attachments/{attachment_id}')
def get_quote_attachment(quote_id: str, attachment_id: str, request: Request):
    _auth(request, write=True)
    with _locked(request) as path:
        row = _find_quote(_read(path), quote_id)
        attachment = next((a for a in row.get('attachments', []) if a.get('id') == attachment_id), None)
    if not attachment:
        raise HTTPException(404, 'Attachment not found')
    location = _attachment_file(request, quote_id, attachment)
    if not location.is_file():
        raise HTTPException(503, 'Attachment unavailable on durable storage')
    return FileResponse(location, media_type=attachment['mime'], filename=attachment['filename'],
                        content_disposition_type='inline',
                        headers={'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff'})


def _verified_send_files(request, row):
    result = []
    for item in row.get('attachments', []):
        if item.get('purpose', 'request') != 'request':
            continue
        location = _attachment_file(request, row['id'], item)
        if not location.is_file():
            raise HTTPException(503, 'Missing supplier request attachment; no email sent')
        content = location.read_bytes()
        if len(content) != item['size'] or sha256(content).hexdigest() != item['sha256']:
            raise HTTPException(503, 'Supplier attachment changed; no email sent')
        _file_type(item['filename'], content)
        result.append({'filename': item['filename'], 'mime': item['mime'], 'content': content})
    return result


def _preview(request,row,actor):
    from app.services.moses_email_transport import merged_cc
    name,primary = _supplier(request,row.get('supplier_id') or '',row.get('supplier_name') or '',row.get('supplier_email') or '')
    address=_recipient(row.get('recipient_email') if row.get('recipient_email') is not None else primary) or ''
    cc=merged_cc([address], [routing.staff_email(request)])
    readiness=_email_readiness(address)
    result={'status':row.get('status'),'from':readiness['from'],'to':address,
            'recipient_verified':bool(address),'reply_to':readiness['reply_to'],'cc':cc,
            'subject':_safe_subject(row),'text':_email_details(row,name),
            'attachments':[a for a in row.get('attachments',[]) if a.get('purpose','request')=='request'],
            'quote_id':row['id'],'updated_at':row.get('updated_at')}
    fingerprint=json.dumps([actor['id'],row.get('supplier_id'),name,primary,result],sort_keys=True)
    return {**result,'preview_key':sha256(fingerprint.encode()).hexdigest(),
            'send_ready':readiness['send_ready'] and bool(address),'setup_issues':readiness['setup_issues']}


@router.get('/{quote_id}/email-preview')
def preview_supplier_email(quote_id: str, request: Request):
    actor=_auth(request, write=True)
    with _locked(request) as path:
        return _preview(request,_find_quote(_read(path),quote_id),actor)


class SendDecision(BaseModel):
    approve: StrictBool
    preview_key: str | None = Field(default=None, pattern=r'^[a-f0-9]{64}$')


@router.post('/{quote_id}/send')
def send_supplier_request(quote_id: str, decision: SendDecision, request: Request):
    """Explicit authorized Resend approval with a durable uncertain-send hold.

    Provider acknowledgement does not prove inbox delivery. No automatic retry.
    """
    actor = _auth(request, write=True)
    if not decision.approve:
        raise HTTPException(422, 'Explicit send approval is required')
    from app.services.moses_delivery import _email
    from app.services.moses_email_transport import ready, send_resend
    sender = routing.MOSES
    reply = routing.MOSES
    ready(sender)
    if not _email(reply):
        raise HTTPException(503, 'Supplier quote reply-to address is invalid')
    with _locked(request) as path:
        rows = _read(path)
        row = _find_quote(rows, quote_id)
        if row.get('status') != 'draft' or row.get('send_intent_id') or row.get('provider_message_id'):
            raise HTTPException(409, 'Request already processed. Check the send history.')
        # Recheck the exact reviewed message, copy, current supplier and files while locked.
        preview=_preview(request,row,actor)
        if (decision.preview_key is not None or row.get('recipient_email') is not None) and decision.preview_key!=preview['preview_key']:
            raise HTTPException(409, 'This request changed. Reopen it to review the recipient and attachments before sending.')
        recipient=preview['to']
        if not recipient:
            raise HTTPException(422, 'Choose a supplier contact or enter an email for this request.')
        attachments = _verified_send_files(request, row)
        subject = preview['subject']
        message_text = preview['text']
        now = _now()
        row['status'] = 'send_uncertain'
        row['send_intent_id'] = uuid4().hex
        row['sent_by'] = actor['id']
        row['send_requested_at'] = now
        row['updated_at'] = now
        row['updated_by'] = actor['name']
        row['sent_to'] = recipient
        row['sent_cc'] = preview['cc']
        row['sent_subject'] = subject
        row['sent_body'] = message_text
        row.setdefault('history', []).append({'status': 'send_uncertain', 'at': now,
            'by': actor['name'], 'action': 'send_intent',
            'note': 'Email approval saved; awaiting Resend response'})
        intent = row['send_intent_id']
        _save(path, rows)
    message = {'from': sender, 'to': recipient, 'reply_to': reply,
               'subject': subject, 'text': message_text, 'cc':preview['cc']}
    if attachments:
        message['attachments'] = attachments
    try:
        provider_id = send_resend(message)
    except Exception:
        # The remote outcome may be ambiguous. Leave the saved intent and
        # block retry instead of potentially emailing the supplier twice.
        return {'state': 'uncertain', 'sent': False,
                'message': 'Provider outcome uncertain. Check Resend before any retry.'}
    with _locked(request) as path:
        rows = _read(path)
        latest = next((r for r in rows if r.get('id') == quote_id), None)
        if not latest or latest.get('send_intent_id') != intent:
            raise HTTPException(503, 'Saved send receipt needs review')
        now = _now()
        latest.update(status='awaiting_supplier', sent_via='resend',
                      delivery_status='accepted_by_provider',
                      provider_message_id=provider_id, sent_at=now, updated_at=now)
        latest.setdefault('history', []).append({'status': 'awaiting_supplier', 'at': now,
            'by': actor['name'], 'action': 'provider_accepted',
            'note': 'Resend accepted; inbox delivery unverified'})
        _save(path, rows)
    return {'state': 'accepted_by_provider', 'sent': True,
            'provider_message_id': provider_id, 'item': latest}


@router.patch('/{quote_id}')
def update_quote(quote_id: str, payload: QuoteUpdate, request: Request):
    actor = _auth(request, write=True)
    if payload.status not in STATES:
        raise HTTPException(422, 'Invalid quote status')
    if payload.status == 'awaiting_supplier' and not payload.note.strip():
        raise HTTPException(422, 'Record how the request was sent before marking awaiting supplier')
    if payload.status in ('quote_received', 'ready_for_estimate') and not payload.supplier_quote_number.strip():
        raise HTTPException(422, 'Supplier quote number required for received pricing')
    with _locked(request) as path:
        rows = _read(path)
        row = next((r for r in rows if r.get('id') == quote_id), None)
        if not row:
            raise HTTPException(404, 'Supplier quote request not found')
        if row.get('status') == 'send_uncertain':
            raise HTTPException(409, 'Email send outcome uncertain; inspect Resend before changing the request')
        if row.get('status') == 'closed':
            raise HTTPException(409, 'Closed request is read-only; create a new request')
        if payload.status == 'ready_for_estimate' and payload.supplier_cost is None:
            raise HTTPException(422, 'Confirm supplier cost before marking ready')
        old = row.get('status')
        now = _now()
        row.update(status=payload.status, updated_at=now,
                   updated_by=actor['name'], supplier_quote_number=payload.supplier_quote_number.strip(),
                   supplier_cost=payload.supplier_cost, lead_time=payload.lead_time.strip())
        row.setdefault('history', []).append({'status': payload.status, 'previous_status': old,
                                              'at': now, 'by': actor['name'],
                                              'action': 'updated', 'note': payload.note.strip()})
        _save(path, rows)
    return {'item': row}

@router.delete('/{quote_id}')
def discard_draft(quote_id: str, request: Request):
    actor = _auth(request, write=True)
    with _locked(request) as path:
        rows = _read(path)
        row = next((r for r in rows if r.get('id') == quote_id), None)
        if not row:
            raise HTTPException(404, 'Supplier quote request not found')
        if row.get('discarded_at'):
            return {'ok': True}
        if row.get('status') != 'draft' or row.get('provider_message_id') or row.get('delivery_status') in ('sending','accepted_by_provider','send_uncertain'):
            raise HTTPException(409, 'Only an unsent draft can be deleted')
        now = _now()
        row.update(status='closed', discarded_at=now, updated_at=now, updated_by=actor['name'])
        row.setdefault('history', []).append({'status':'closed', 'action':'discarded', 'by':actor['name'], 'at':now})
        _save(path, rows)
    return {'ok': True}
