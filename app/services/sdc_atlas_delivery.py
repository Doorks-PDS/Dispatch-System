"""Atlas correspondence and an operator-requested, one-time inbound mailbox check."""
import hashlib
import json
import logging
import os
import re
from types import SimpleNamespace
from uuid import UUID

import requests
from fastapi import HTTPException
from app.services import sdc_mail_intake as inbox, sdc_spending

log = logging.getLogger(__name__)


def mailbox(value):
    return value if isinstance(value,str) and re.fullmatch(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}",value) else ''


def sender():
    return mailbox(os.getenv('SDC_ATLAS_FROM','').strip().lower())


def submit(payload, key):
    api_key = os.getenv('RESEND_API_KEY','')
    if not api_key or not payload.get('from') or not payload.get('reply_to'):
        raise HTTPException(503,'Atlas mail is awaiting configuration.')
    try:
        response=requests.post('https://api.resend.com/emails',headers={'Authorization':'Bearer '+api_key,
            'Idempotency-Key':key},json=payload,timeout=15)
    except requests.RequestException as exc:
        raise HTTPException(502,'Delivery unconfirmed. Check Resend before retrying.') from exc
    if 400<=response.status_code<500 and response.status_code not in (408,409,429):
        raise HTTPException(422,'Resend declined this email. Check the sender configuration and recipient.')
    if not response.ok:
        raise HTTPException(502,'Delivery unconfirmed. Check Resend before retrying.')
    try:
        return str(UUID(response.json()['id']))
    except (KeyError,ValueError,TypeError) as exc:
        raise HTTPException(502,'Delivery unconfirmed. Check Resend before retrying.') from exc


def reply(req, ident, payload):
    sdc_spending.guard(req)
    identity=sender()
    address=inbox.receiving_address()
    if not identity or not address:
        raise HTTPException(503,'Configure the Atlas sender and receiving address.')
    with inbox.database(req) as db:
        db.execute('BEGIN IMMEDIATE')
        inbox.sdc_paid_receipts.refresh_payment_notices(db)
        row=inbox.ticket(db,ident)
        if row['kind']=='Payment notice':
            raise HTTPException(409, 'This card payment notice is for review only.')
        existing=row['reply']
        if existing.get('status') in ('Accepted','Check delivery','Sending'):
            if existing['status']=='Accepted':
                return row
            raise HTTPException(409,'Check the existing delivery in Resend before retrying.')
        if row['version']!=payload.version:
            raise HTTPException(409,'The ticket changed. Reopen before replying.')
        if not mailbox(payload.to) or '\n' in payload.subject or '\r' in payload.subject or not payload.subject.strip() or not payload.body.strip():
            raise HTTPException(422,'Review the recipient, subject and reply text.')
        draft=dict(to=payload.to,subject=payload.subject.strip(),body=payload.body.strip(),sender=identity,reply_to=address)
        if payload.action=='send' and (not existing or any(existing.get(k)!=v for k,v in draft.items())):
            raise HTTPException(409,'Save these exact reply details before approving the send.')
        draft.update(status='Draft' if payload.action=='save' else 'Sending',reviewer=str(req.state.auth_user['id']))
        db.execute('INSERT OR REPLACE INTO replies VALUES (?,?)',(ident,json.dumps(draft)))
        db.execute('UPDATE tickets SET version=version+1 WHERE id=?',(ident,))
        if payload.action=='save':
            return inbox.ticket(db,ident)
    try:
        key=hashlib.sha256(('atlas-reply:'+ident+':'+str(payload.version)).encode()).hexdigest()
        provider=submit({'from':'Saddleback Design Co. | Atlas <'+identity+'>','reply_to':address,'to':[draft['to']],
                         'subject':draft['subject'],'text':draft['body']},key)
        draft.update(status='Accepted',provider_id=provider)
    except HTTPException as exc:
        draft['status']='Draft' if exc.status_code in (422,503) else 'Check delivery'
        with inbox.database(req) as db:
            db.execute('UPDATE replies SET data=? WHERE ticket=?',(json.dumps(draft),ident))
        raise
    with inbox.database(req) as db:
        db.execute('UPDATE replies SET data=? WHERE ticket=?',(json.dumps(draft),ident))
        return inbox.ticket(db,ident)


def verify_once(app):
    """A deploy operator explicitly supplies a new UUID for a single internal mail probe."""
    nonce=os.getenv('SDC_ATLAS_MAIL_CHECK','')
    if not nonce:
        return
    try:
        nonce=str(UUID(nonce))
        address=inbox.receiving_address()
        if not address or not address.endswith('.resend.app'):
            log.warning('Atlas mailbox check requires the configured Resend inbound address')
            return
        req=SimpleNamespace(app=app)
        with inbox.database(req) as db:
            db.execute('CREATE TABLE IF NOT EXISTS mail_checks (nonce TEXT PRIMARY KEY)')
            if not db.execute('INSERT OR IGNORE INTO mail_checks VALUES (?)',(nonce,)).rowcount:
                return
        from app.services.pds_mail_routing import MOSES
        submit({'from':MOSES,'reply_to':address,'to':[address],'subject':'Atlas mailbox check '+nonce,
                'text':'Internal delivery test for the SDC Atlas inbox. No accounting action is needed.'},
               hashlib.sha256(('atlas-check:'+nonce).encode()).hexdigest())
        log.warning('Atlas mailbox check accepted by Resend for %s',address)
    except (ValueError,HTTPException,OSError) as exc:
        log.warning('Atlas mailbox check unavailable: %s',getattr(exc,'detail',type(exc).__name__))
