"""A deployment operator may request one isolated check with a fresh UUID.

No public endpoint. The only message target is the existing internal Atlas
receiving mailbox. The signed inbound handler recognizes this exact probe
before any routing, suggested reply, expense or customer record is created.
"""
from email.utils import parseaddr
import json
import logging
import os
from types import SimpleNamespace
import time
from uuid import UUID

from app.services import sdc_atlas_delivery as delivery, sdc_mail_intake as inbox

log = logging.getLogger('uvicorn.error')
PREFIX = 'Atlas internal delivery check '
BODY = 'Internal delivery verification only. No reply or accounting action is needed.'


def _key(name='DOORKS_CENTER_CHECK_814'):
    value = os.getenv(name, '')
    try:
        return value if str(UUID(value)) == value else ''
    except ValueError:
        return ''


def _mailbox():
    address = delivery.mailbox(inbox.receiving_address())
    if address.endswith('.resend.app') and address != delivery.sender():
        return address
    return ''


def _claim(req, key):
    with inbox.database(req) as db:
        db.execute('CREATE TABLE IF NOT EXISTS center_checks (id TEXT PRIMARY KEY, returned INTEGER DEFAULT 0)')
        return bool(db.execute('INSERT OR IGNORE INTO center_checks(id) VALUES (?)', (key,)).rowcount)


def returned(req, item):
    """Called only for signed, provider-fetched Atlas deliveries with no files."""
    key = _key()
    if (not key or item.subject != PREFIX + key or item.body.strip() != BODY
            or not delivery.sender() or not _mailbox()
            or parseaddr(item.sender)[1].casefold() != delivery.sender()):
        return False
    with inbox.database(req) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='center_checks'").fetchone():
            return False
        if not db.execute("UPDATE center_checks SET returned=1 WHERE id=?", (key,)).rowcount:
            return False
    log.info('Atlas internal check received by Atlas Center')
    return True


def _web(platform):
    from app.services.assistant_dialogue import public_search
    # No actor, conversation, attachment, data directory or record stores.
    req = SimpleNamespace(session={'active_platform':platform},state=SimpleNamespace())
    reply = public_search(req, 'Search the web for the official W3C HTML standard', platform)
    return bool(reply.get('research_sources')) and reply.get('lookup_status') != 'sources_only'


def _history(app):
    """Read only existing receipt IDs. Stop after repeated provider failures."""
    from app.services import office_mail_health as mail
    from pathlib import Path
    root = Path(app.state.data_dir)
    key = os.getenv('RESEND_API_KEY', '')
    if not key:
        return {}
    cache = app.state.office_delivery_observations
    events = mail._observations(root)
    seen = {ref for _, ref in cache}
    attempts = unavailable = 0
    for name in ('moses', 'pds_orders', 'documents', 'atlas'):
        for status, ref in mail._entries(root, name):
            if attempts >= 150 or unavailable >= 3:
                break
            if (status not in ('sent','submitted','Accepted') or not ref or ref in seen
                    or events.get(ref) not in (None,'accepted','delayed')):
                continue
            attempts += 1
            seen.add(ref)
            time.sleep(1.05)
            observed = mail._check(ref, key)
            if observed:
                cache[name,ref] = observed
                mail.delivery_observations.remember(root,ref,observed)
                unavailable = 0
            else:
                unavailable += 1
    return {platform:mail.report(app, platform) for platform in ('pds','sdc')}


def once(app):
    key = _key()
    if not key or not _claim(SimpleNamespace(app=app), key):
        return
    recipient = _mailbox()
    sender = delivery.sender()
    results = {'atlas_test':'not_configured'}
    if recipient and sender:
        try:
            receipt = delivery.submit({'from':'Saddleback Design Co. | Atlas <'+sender+'>',
                'reply_to':recipient, 'to':[recipient], 'subject':PREFIX+key, 'text':BODY},
                'atlas-internal-'+key)
            results['atlas_test'] = 'accepted'
        except Exception:
            results['atlas_test'] = 'unconfirmed'
    for platform in ('pds','sdc'):
        try:
            results[platform+'_web_cited'] = _web(platform)
        except Exception:
            results[platform+'_web_cited'] = False
    if results['atlas_test']=='accepted':
        from app.services.office_mail_health import _check
        state = _check(receipt, os.getenv('RESEND_API_KEY',''))
        if state:
            results['atlas_test'] = state
    log.info('Center verification %s',json.dumps(results,sort_keys=True))
    try:
        counts = _history(app)
        log.info('Extended delivery totals %s',json.dumps(counts,sort_keys=True))
    except Exception:
        log.warning('Extended delivery totals incomplete')


def verify_review(app):
    """Explicitly requested second pass. No email submission or creation of office records."""
    from app.services.assistant_dialogue import public_search
    key=_key('DOORKS_CENTER_REVIEW_816')
    if not key or not _claim(SimpleNamespace(app=app),'review-'+key):
        return
    results={}
    for platform in ('pds','sdc'):
        req=SimpleNamespace(session={'active_platform':platform}, state=SimpleNamespace(web_probe=True))
        try:
            reply=public_search(req,'Search the web for the official W3C HTML standard',platform)
            results[platform]=dict(status=getattr(req.state,'web_result','unavailable'),
                                   references=len(reply.get('research_sources',[])))
        except Exception:
            results[platform]=dict(status='unavailable')
    log.info('Public search review %s',json.dumps(results,sort_keys=True))
    log.info('Extended delivery totals %s',json.dumps(_history(app),sort_keys=True))


def verify_wording(app):
    """Opt-in synthetic edit and audit. Never loads a job, creates a document or sends mail."""
    from pathlib import Path
    from app.routers import documents
    from app.services.pds_invoice_description import invoice_description

    from app.services.pds_wording_provider import trace_probe
    key = _key('DOORKS_WORDING_CHECK')
    if not key:
        return
    try:
        (Path(app.state.data_dir) / ('.wording-check-' + key)).touch(exist_ok=False)
    except FileExistsError:
        return
    first = dict(door_location='Test entrance', form_date='2025-02-06',
                 tech_notes='I went ahead and inspected the closer. The closer was leaking oil.')
    second = dict(first, form_date='2025-02-07', tech_notes='I replaced the closer and adjusted the sweep speed.')
    with trace_probe() as invoice_stages:
        invoice, edited = invoice_description(
            dict(status='Complete', completion_forms=[second, first]), documents.call_openai_text)
    result = dict(invoice_stages=invoice_stages, invoice_ai=edited, trips=invoice.count('Trip '),
                  invoice_ok=0 < invoice.find('Trip 1') < invoice.lower().find('leaking')
                  < invoice.find('Trip 2') < invoice.lower().find('replaced') < invoice.find('JOB COMPLETE'))
    data = dict(doc_type='estimate', recommendation_forms=[
        dict(door_location='Test entrance', recommendations='Replace the closer.', ready_to_quote=True)])
    draft = documents.generate_description_from_data(data)
    with trace_probe() as estimate_stages:
        try:
            edited_proposal = documents._ai_document_description(data, draft=draft)
        except Exception:
            edited_proposal = ''
    proposal = edited_proposal or draft
    result.update(estimate_stages=estimate_stages, estimate_ai=bool(edited_proposal),
                  estimate_ok=proposal.startswith('Proposal Includes - ') and 'replace' in proposal.lower()
                  and 'closer' in proposal.lower() and 'JOB COMPLETE' not in proposal)
    log.info('PDS synthetic wording check %s', json.dumps(result, sort_keys=True))
