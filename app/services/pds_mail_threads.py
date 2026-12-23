"""Conversation history for office reviewers. Grouping never approves a case."""
import hashlib
import json
import re
from datetime import datetime, timezone
from email.utils import getaddresses, parseaddr
import os
from pathlib import Path

from app.services.pds_inquiry_reading import case_view, forward
from app.services.moses_email_transport import merged_cc
from app.services import pds_mail_routing as routing
from app.services import moses_pds_document_email as documents, moses_po_delivery as orders

MESSAGE_ID = re.compile(r'<[^<>\s@]{1,240}@[^<>\s@]{1,240}>')


def envelope(email):
    raw_headers = email.get('headers')
    headers = {str(k).lower(): v for k, v in raw_headers.items() if isinstance(v, str)} if isinstance(raw_headers, dict) else {}
    ids = MESSAGE_ID.findall(str(email.get('message_id') or '')) or MESSAGE_ID.findall(headers.get('message-id', ''))
    refs = MESSAGE_ID.findall(headers.get('references', '')[-8000:] + ' ' + headers.get('in-reply-to', '')[-512:])
    return dict(mail_id=ids[0] if len(ids) == 1 else '', mail_refs=list(dict.fromkeys(refs))[-20:],
                mail_to=email.get('to') or headers.get('to') or [], mail_cc=email.get('cc') or headers.get('cc') or [], received_at=email.get('created_at') or '')


def forwarded_headers(original):
    """Read only the original message's header block, before its body or older replies."""
    headers = {}
    key = ''
    for line in original.lstrip('\r\n').splitlines():
        line = re.sub(r'^\s*> ?', '', line)
        match = re.match(r'^[ \t]*(To|Cc|Bcc|Sent|Date|Subject|Message-ID|References|In-Reply-To|Reply-To):[ \t]*(.*)$', line, re.I)
        if match:
            key = match[1].lower()
            headers[key] = (headers.get(key, '') + ' ' + match[2]).strip()
        elif line[:1] in (' ', '\t') and key and line.strip():
            headers[key] += ' ' + line.strip()
        else:
            break
    return {key: value for key,value in headers.items() if key in ('to','cc','message-id','references')}


def reply_defaults(row, actor_email, *, estimate=False):
    source, original, _ = forward(row.get('subject',''),row.get('body',''),row.get('sender',''))
    if source:
        headers = row.get('original_headers') or forwarded_headers(original)
        fields = [headers.get('to', ''), headers.get('cc', '')]
    else:
        fields = []
        for value in (row.get('mail_to'),row.get('mail_cc')):
            fields.extend([value] if isinstance(value,str) else value or [])
    # An Outlook display name may contain a comma. Only complete mailboxes can be copied.
    from app.services.moses_delivery import _email
    parsed = getaddresses([s.replace(';', ',') for s in fields if isinstance(s,str)])
    blocked = {routing.MOSES, *routing.OFFICE, os.getenv('PDS_INBOUND_MOSES','').strip().casefold()}
    participants = [address for _,address in parsed if _email(address) and address.casefold() not in blocked]
    to = row.get('contact') or ''
    department = 'estimates@prioritydoors.com' if estimate else 'reception@prioritydoors.com'
    cc = merged_cc([to],participants,[department,actor_email])
    subject = re.sub(r'^\s*(?:(?:re|fw|fwd)\s*:\s*)+', '',row.get('subject',''),flags=re.I)
    return dict(to=to,cc=cc,subject=('Re: '+' '.join(subject.split()))[:180])


def topic(subject):
    return re.sub(r'^\s*(?:(?:re|fw|fwd)\s*:\s*)+', '', subject, flags=re.I).strip().casefold()


def numbered_thread(db, row):
    """Recover numbered, site-specific PO threads when a mail client strips references."""
    from app.services.pds_intake_evidence import signed_copy, topic_fields
    address,scope=topic_fields(row['subject'])
    number=row.get('po_number')
    if not (number and address and scope):return None
    sender=parseaddr(row.get('original_sender') or row['sender'])[1].casefold()
    if not sender:return None
    office_copy=signed_copy(row['subject'],row.get('body',''),row['sender'])
    candidates=db.execute("SELECT data FROM cases WHERE json_extract(data,'$.po_number')=? AND id!=?",(number,row['id']))
    matches=set()
    for raw, in candidates:
        other=json.loads(raw)
        if topic(other['subject'])!=topic(row['subject']) or other.get('state') in ('Trash','Denied'):continue
        participant=parseaddr(other.get('original_sender') or other.get('sender',''))[1].casefold()
        if not participant or participant.endswith('@prioritydoors.com'):continue
        if office_copy or participant==sender:
            matches.add((participant,other.get('thread_key') or other['id']))
    return next(iter(matches))[1] if len(matches)==1 else None


def assign(db, row):
    sender = parseaddr(row['sender'])[1].casefold()
    refs = row.get('mail_refs', [])
    db.execute('CREATE TABLE IF NOT EXISTS thread_refs(sender TEXT, ref TEXT, thread TEXT, PRIMARY KEY(sender,ref))')
    thread = row['id']
    if not sender:
        return thread
    for ref in reversed(refs):
        hit = db.execute('SELECT thread FROM thread_refs WHERE sender=? AND ref=?', (sender, ref)).fetchone()
        if hit:
            thread = hit[0]
            break
    else:
        # Sibling replies may both point to the same original outgoing email.
        recovered=numbered_thread(db,row)
        if recovered:
            thread=recovered
        elif refs:
            thread = hashlib.sha256((sender+'\n'+refs[0]).encode()).hexdigest()
    for ref in [*refs, row.get('mail_id')]:
        if ref:
            db.execute('INSERT OR IGNORE INTO thread_refs VALUES(?,?,?)', (sender, ref, thread))
    return thread


def reply_headers(row, recipients):
    parent = row.get('mail_id', '')
    source, original, _ = forward(row.get('subject',''),row.get('body',''),row.get('sender',''))
    if source:
        headers = row.get('original_headers') or forwarded_headers(original)
        parent = headers.get('message-id','')
        row = {**row,'sender':row.get('original_sender') or source['original_sender'],'mail_refs':MESSAGE_ID.findall(headers.get('references',''))}
    if not MESSAGE_ID.fullmatch(parent) or parseaddr(row['sender'])[1].casefold() not in {a.casefold() for a in recipients}:
        return {}
    refs = [r for r in row.get('mail_refs', []) if MESSAGE_ID.fullmatch(r)]
    return {'In-Reply-To': parent, 'References': ' '.join(dict.fromkeys([*refs[-12:], parent]))}


def timeline(req, db, selected):
    key = selected.get('thread_key') or selected['id']
    cases = db.execute("SELECT data FROM cases WHERE id=? OR json_extract(data,'$.thread_key')=? ORDER BY rowid", (key, key))
    messages = []
    topics = set()
    for raw, in cases:
        row = json.loads(raw)
        sender = parseaddr(row['sender'])[1].casefold()
        topics.add((topic(row['subject']), sender))
        source=case_view(row)
        messages.append(dict(original_sender=source.get('original_sender',''), forwarded_by=source.get('forwarded_by',''),
                             pds_forward=source.get('pds_forward',False), moses_cc=row.get('moses_cc',False),
                             direction='Sent' if sender.endswith('@prioritydoors.com') and not source.get('forwarded_by') else 'Received', sender=row['sender'], to=row.get('mail_to', []), subject=row['subject'],
                             date=row.get('received_at') or row['created'], body=row['body'], files=source['files'], case_id=row['id'],
                             cc=row.get('mail_cc', []), folder=row.get('inbox_folder') or row.get('state')))
        receipt = row.get('visit_delivery')
        if row.get('auto_visit') and receipt and receipt.get('receipt'):
            messages.append(dict(direction='Sent',sender=receipt['sender'],to=receipt['to'],subject=receipt['subject'],
                                 date=receipt['date'],body=receipt['body'],files=[]))
        owner, ident = str(row.get('reply_owner') or ''), row.get('reply_id') or ''
        if owner and re.fullmatch('[a-f0-9]{32}', ident):
            path = Path(req.app.state.data_dir)/'pds_business_mail'/hashlib.sha256(owner.encode()).hexdigest()/(ident+'.json')
            if path.is_file():
                sent = json.loads(path.read_text())
                if sent.get('case_id') == row['id'] and sent.get('status') == 'submitted' and sent.get('provider_id'):
                    messages.append(dict(direction='Sent', sender=sent['from'], to=sent['to'], cc=sent.get('cc', []), subject=sent['subject'],
                                         date=sent['updated_at'], body=sent.get('sent_text',sent['body']), files=[{'name':a['filename']} for a in sent['attachments']]))
    # Historical outbound documents have a reviewed envelope and numbered subject.
    # Display matching correspondence without changing the original delivery record.
    po_path = orders._path(req, 'pds')
    for record in documents._load(documents._file(req)) + (orders._read(po_path) if po_path.is_file() else []):
        snap = record.get('snapshot') or {}
        if record.get('state') != 'sent' or not snap.get('number') or not snap.get('subject'):
            continue
        recipients = snap.get('to_recipients') or [snap.get('to','')]
        if any((topic(snap['subject']), parseaddr(a)[1].casefold()) in topics for a in recipients):
            messages.append(dict(direction='Sent', sender=snap.get('from',''), to=recipients, date=record.get('completed_at',''),
                                 subject=snap['subject'], body=snap.get('text',''), files=[{'name':snap.get('filename') or snap['number']+'.pdf'}]))
    def timestamp(message):
        try:
            value = datetime.fromisoformat(message['date'].replace('Z', '+00:00'))
            return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).timestamp()
        except (ValueError, AttributeError):
            return float('-inf')
    return sorted(messages, key=timestamp)
