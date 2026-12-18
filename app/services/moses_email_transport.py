"""Central server-side outbound email transport. No send without calling workflow approval.

Select MOSES_EMAIL_PROVIDER=resend for API delivery; default stays SMTP for
backward compatibility. No credentials, bearer links or attachments are logged.
"""
from __future__ import annotations
import base64
import json
import os
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
from fastapi import HTTPException


class EmailNotSentError(HTTPException):
    """Attachment preflight failed before any request was made to Resend."""


def provider():
    name = os.getenv('MOSES_EMAIL_PROVIDER', '').strip().lower()
    if name != 'resend':
        raise HTTPException(503, 'Moses requires Resend; SMTP/Outlook disabled for Moses delivery')
    return name


def ready(sender):
    from app.services.moses_delivery import _email
    if not _email(sender):
        raise HTTPException(422, 'A valid sender address is required')
    if provider() == 'resend':
        if not os.getenv('RESEND_API_KEY', '').startswith('re_'):
            raise HTTPException(503, 'Resend API key not configured')
        configured = os.getenv('MOSES_DOCUMENTS_FROM', '').strip()
        from app.services.pds_mail_routing import MOSES
        if _email(sender) not in {MOSES, _email(configured)}:
            raise HTTPException(503, 'Resend sender must match configured company sender')
        return
    needed = ('DOORKS_SMTP_HOST','DOORKS_SMTP_USERNAME','DOORKS_SMTP_PASSWORD','DOORKS_SMTP_FROM')
    if not all(os.getenv(x) for x in needed):
        raise HTTPException(503, 'SMTP is not configured')
    if _email(os.getenv('DOORKS_SMTP_FROM')) != _email(sender):
        raise HTTPException(503, 'SMTP sender does not match company sender')


def send_resend(message, pdf_bytes=None, *, idempotency_key=None):
    """Raises on any unconfirmed API response; caller retains ambiguous-send hold."""
    ready(message['from'])
    def header(value):
        if not isinstance(value, str) or '\r' in value or '\n' in value:
            raise HTTPException(422, 'Invalid email header')
        return value.strip()
    def addresses(value):
        return [header(address) for address in value] if isinstance(value, list) else [header(value)]
    payload = {'from':header(message['from']), 'to':addresses(message['to']),
               'subject':header(message['subject']), 'text':message['text'],
               'reply_to':header(message['reply_to'])}
    if message.get('thread_headers'):
        payload['headers'] = {key:header(value) for key,value in message['thread_headers'].items() if key in ('In-Reply-To','References')}
    if message.get('html'):
        payload['html'] = message['html']
    if message.get('cc'):
        payload['cc'] = addresses(message['cc'])
    if pdf_bytes is not None:
        if not pdf_bytes.startswith(b'%PDF') or len(pdf_bytes)>2_000_000:
            raise HTTPException(422, 'Invalid PDF attachment')
        number = header(message['number'])
        if '/' in number or '\\' in number:
            raise HTTPException(422, 'Invalid document number')
        payload['attachments'] = [{'filename':number+'.pdf',
                                  'content':base64.b64encode(pdf_bytes).decode('ascii')}]
    if message.get('attachments'):
        if pdf_bytes is not None:
            raise HTTPException(422, 'Choose one attachment source')
        from pathlib import Path
        types = {'.pdf':'application/pdf','.png':'image/png','.jpg':'image/jpeg',
                 '.jpeg':'image/jpeg','.webp':'image/webp'}
        files = message['attachments']
        if not isinstance(files, list) or len(files) > 8:
            raise HTTPException(422, 'Too many attachments')
        total = 0
        payload['attachments'] = []
        for item in files:
            name = header(item.get('filename', ''))
            raw = item.get('content')
            ext = Path(name).suffix.lower()
            if (not name or len(name) > 160 or '/' in name or '\\' in name or
                ext not in types or item.get('mime') != types.get(ext) or
                not isinstance(raw, bytes) or not raw):
                raise HTTPException(422, 'Invalid RFQ attachment')
            signatures = {'.pdf': raw.startswith(b'%PDF'),
                          '.png': raw.startswith(b'\x89PNG\r\n\x1a\n'),
                          '.jpg': raw.startswith(b'\xff\xd8\xff'),
                          '.jpeg': raw.startswith(b'\xff\xd8\xff'),
                          '.webp': raw.startswith(b'RIFF') and raw[8:12] == b'WEBP'}
            verified = ext == '.pdf' and item.get('id') and item['id'] == message.get('verified_invoice_id')
            if not signatures[ext] or len(raw) > (10 if verified else 4) * 1024 * 1024:
                raise HTTPException(422, 'Attachment content or size invalid')
            total += len(raw)
            if total > 12 * 1024 * 1024:
                raise HTTPException(422, 'RFQ attachment total exceeds limit')
            payload['attachments'].append({'filename': name,
                                  'content': base64.b64encode(raw).decode('ascii')})
    from app.services.pds_mail_signature import apply as sign_moses_mail
    sign_moses_mail(payload)
    body=json.dumps(payload).encode('utf-8')
    req=Request('https://api.resend.com/emails', data=body, method='POST',
                headers={'Authorization':'Bearer '+os.environ['RESEND_API_KEY'],
                         'Content-Type':'application/json', 'User-Agent':'Doorks-Moses/1.0'})
    if idempotency_key:
        req.add_header('Idempotency-Key', header(idempotency_key))
    try:
        from app.services.assistant_activity import report as report_activity
        report_activity("Submitting email to Resend")
        with urlopen(req, timeout=15) as resp:
            response=json.loads(resp.read(16384))
            if not (200<=resp.status<300 and response.get('id')):
                raise RuntimeError('Resend did not confirm acceptance')
            return response['id']
    except (HTTPError, URLError, ValueError, TimeoutError) as exc:
        raise RuntimeError('Resend delivery could not be confirmed; inspect provider logs') from exc


def delivery_receipt(result):
    """Provider acceptance, NOT proof of inbox delivery. No secret or URL stored."""
    if provider() == 'resend':
        if not isinstance(result, str) or not result or len(result)>256 or any(c not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-' for c in result):
            raise RuntimeError('Resend did not return a valid delivery reference')
        return {'transport': 'resend', 'provider_message_id': result,
                'delivery_status': 'accepted_by_provider'}
    return {'transport': 'smtp', 'delivery_status': 'submitted_to_provider'}


def merged_cc(to, copies, extra=()):
    seen = {addr.strip().casefold() for addr in to}
    result = []
    for addr in (*copies, *extra):
        key = addr.strip().casefold()
        if key and key not in seen:
            result.append(addr.strip())
            seen.add(key)
    return result


def _validate_document_file(attachment, filename, mime):
    from pathlib import Path
    if not isinstance(attachment, bytes) or not 1 <= len(attachment) <= 10*1024*1024:
        raise EmailNotSentError(422,'Invalid document attachment size')
    mimetypes={'.pdf':'application/pdf','.png':'image/png','.jpg':'image/jpeg',
               '.jpeg':'image/jpeg','.webp':'image/webp'}
    if (not isinstance(filename,str) or not filename.isprintable() or len(filename)>180 or
        filename!=Path(filename).name or any(c in filename for c in '\r\n\\/')):
        raise EmailNotSentError(422,'Invalid document filename')
    extension=Path(filename).suffix.lower()
    if mimetypes.get(extension)!=mime:
        raise EmailNotSentError(422,'Filename/attachment type mismatch')
    signatures={'.pdf':attachment.startswith(b'%PDF'),
                '.png':attachment.startswith(b'\x89PNG\r\n\x1a\n'),
                '.jpg':attachment.startswith(b'\xff\xd8'),
                '.jpeg':attachment.startswith(b'\xff\xd8'),
                '.webp':attachment.startswith(b'RIFF') and attachment[8:12]==b'WEBP'}
    if not signatures.get(extension):
        raise EmailNotSentError(422,'Attachment content mismatch')


def send_resend_attachment(message, attachment, filename, mime, *, idempotency_key, extra_cc=(), additional_files=()):
    """Send a published original through Resend after approved portal validations.

    Returns provider acceptance ID, not inbox delivery. The caller passes a stable
    idempotency token based on the approved document/recipient/content.
    """
    import re
    from app.services.moses_delivery import _email
    if not isinstance(message, dict):
        raise EmailNotSentError(422, 'Invalid email message')
    try:
        ready(message.get('from'))
    except HTTPException as exc:
        raise EmailNotSentError(exc.status_code, exc.detail, headers=exc.headers) from exc
    from app.services.pds_document_composer import FILE_COUNT, TOTAL_LIMIT
    if not isinstance(additional_files, (tuple, list)) or len(additional_files) > FILE_COUNT:
        raise EmailNotSentError(422, 'Too many document attachments')
    total = 0
    names = set()
    files = []
    for part in [(filename, mime, attachment), *additional_files]:
        if not isinstance(part, tuple) or len(part) != 3:
            raise EmailNotSentError(422, 'Invalid document attachment')
        name, media, data = part
        _validate_document_file(data, name, media)
        total += len(data)
        if total > TOTAL_LIMIT or name.casefold() in names:
            raise EmailNotSentError(422, 'Review the document attachment size and filenames')
        names.add(name.casefold())
        files.append({'filename': name, 'content': base64.b64encode(data).decode('ascii')})
    if not isinstance(idempotency_key,str) or not re.fullmatch('[a-f0-9]{64}',idempotency_key):
        raise EmailNotSentError(422,'Invalid idempotency key')
    def header(name):
        value=message.get(name)
        if not isinstance(value,str) or not value.strip() or '\r' in value or '\n' in value:
            raise EmailNotSentError(422,'Invalid email header field')
        return value.strip()
    def addresses(value, field, *, required=False):
        # The PDS composer splits semicolons/commas before this transport. This
        # layer only accepts exact mailbox values, never display names or
        # potentially injected email headers.
        if isinstance(value, str):
            values = [value] if value.strip() else []
        elif isinstance(value, list):
            values = value
        else:
            raise EmailNotSentError(422, 'Invalid '+field+' recipients')
        if len(values) > 10:
            raise EmailNotSentError(422, 'Too many '+field+' recipients')
        clean = []
        for value in values:
            if not isinstance(value, str):
                raise EmailNotSentError(422, 'Invalid '+field+' email')
            address = value.strip()
            if (not address or len(address) > 254 or _email(address) != address
                    or any(ord(ch) < 33 or ord(ch) > 126 for ch in address)
                    or any(ch in address for ch in ',;<>')):
                raise EmailNotSentError(422, 'Invalid '+field+' email')
            if address.casefold() not in {x.casefold() for x in clean}:
                clean.append(address)
        if required and not clean:
            raise EmailNotSentError(422, 'Missing '+field+' recipient')
        return clean
    recipients = addresses(message.get('to'), 'To', required=True)
    cc_recipients = addresses(message.get('cc', []), 'CC')
    if len(recipients) + len(cc_recipients) > 12:
        raise EmailNotSentError(422, 'Too many email recipients')
    # Additional server-configured copies are independent of the composer's recipient slots.
    cc_recipients = merged_cc(recipients, cc_recipients, addresses(list(extra_cc), 'CC'))
    reply_to = header('reply_to')
    if not _email(reply_to) or _email(reply_to) != reply_to:
        raise EmailNotSentError(422, 'Invalid Reply-To')
    # Message text is content, not an email header. PDS document emails include
    # paragraph breaks; rejecting CR/LF here prevented any request reaching Resend.
    body_text = message.get('text')
    if not isinstance(body_text, str) or not body_text.strip() or '\x00' in body_text:
        raise EmailNotSentError(422, 'Invalid email body')
    body={'from':header('from'),'to':recipients,
          'subject':header('subject'),'text':body_text.strip(),'reply_to':reply_to,
          'attachments':files}
    if message.get('html'):
        if not isinstance(message['html'], str) or '\x00' in message['html']:
            raise EmailNotSentError(422, 'Invalid HTML body')
        body['html'] = message['html']
    if cc_recipients:
        body['cc'] = cc_recipients
    from app.services.pds_mail_signature import apply as sign_moses_mail
    sign_moses_mail(body)
    req=Request('https://api.resend.com/emails',data=json.dumps(body).encode('utf-8'),method='POST',headers={
        'Authorization':'Bearer '+os.environ['RESEND_API_KEY'],
        'Content-Type':'application/json','User-Agent':'Doorks-Moses/2.0',
        'Idempotency-Key':idempotency_key})
    try:
        from app.services.assistant_activity import report as report_activity
        report_activity("Submitting email to Resend")
        with urlopen(req,timeout=15) as response:
            data=json.loads(response.read(16384))
            if not (200 <= response.status < 300 and isinstance(data,dict) and data.get('id')):
                raise RuntimeError('Resend did not confirm acceptance')
            return data['id']
    except (HTTPError, URLError, TimeoutError, ValueError, OSError) as exc:
        raise RuntimeError('Resend acceptance uncertain; check provider history') from exc
