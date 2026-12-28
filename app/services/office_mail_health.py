"""Outbound delivery evidence, kept separate from permission to send or retry."""
from collections import Counter
from contextlib import closing
import json
import logging
import os
from pathlib import Path
import re
import sqlite3
import threading
import time
from uuid import UUID

import requests

from app.services import delivery_observations, moses_agent, pds_center_access, sdc_spending

# Restrict logs and answers to a fixed vocabulary. Never log message content or IDs.
STATES = {
    'delivered_to_recipient_server': 'delivered', 'delivered': 'delivered',
    'opened': 'delivered', 'clicked': 'delivered', 'sent': 'accepted',
    'sent_by_provider': 'accepted', 'delivery_delayed': 'delayed',
    'bounced': 'bounced', 'failed': 'failed', 'suppressed': 'suppressed',
    'spam_complaint': 'complaint', 'complained': 'complaint',
}
PROBLEM = {'delayed', 'bounced', 'failed', 'suppressed', 'complaint', 'uncertain'}
QUESTION = re.compile(
    r"(?:(?:hey|please|moses|atlas|can you|could you)[, ]+)*"
    r"(?:(?:check|review|show|verify|confirm|give me)(?: me)? (?:the |our |my )?(?:(?:outgoing|outbound) )?"
    r"(?:e-?mail|reply|message|delivery) (?:delivery|health|status|failures|bounces|report)(?: status| report)?|"
    r"(?:did|are|were|have) (?:all )?(?:the |our |my )?(?:outgoing )?(?:e-?mails|replies|messages) "
    r"(?:go (?:out|through)|been delivered|being (?:sent|delivered)|getting (?:sent|delivered)|delivered|sent|bounc(?:e|ed))"
    r"(?: off| properly| ok| successfully| correctly)*|(?:any|show me) (?:failed|bounced|delayed|unsent) (?:emails|messages|replies)|"
    r"(?:delivery|e-?mail) (?:report|health|status|delivery))", re.I)
META = re.compile(
    r"(?:(?:hey|please|atlas|can you|could you)[, ]+)*(?:(?:show|check|find|review|verify|where are|did|are|were|what happened to)(?: me)? )?"
    r"(?:all )?(?:our |my |the )?(?:meta|facebook|instagram)(?: ads?| advertising)? (?:receipts?|expenses?|charges?)"
    r"(?: (?:being |getting |get |go |automatically |auto[- ]?)*(?:uploaded|filed|posted|recorded|added|into|in|to|missing|pending)"
    r"(?: (?:to|as|in|into) (?:our )?expenses| expenses)?(?: automatically)?)?", re.I)


def _rows(path):
    if not path.is_file():
        return []
    value = json.loads(path.read_text())
    if not isinstance(value, list) or any(not isinstance(x, dict) for x in value):
        raise ValueError('Mail ledger unavailable')
    return value


# Document histories already maintained by the separate send workflows.
ACTION_LOGS = {
    'dispatch': ('moses_pds', 'moses_dispatch_email_actions.json', 'PDS dispatch'),
    'pds_orders': ('moses_pds', 'moses_po_delivery_actions.json', 'PDS purchase orders'),
    'sdc_orders': ('business_workspaces/sdc', 'moses_po_delivery_actions.json', 'SDC purchase orders'),
    'sdc_estimates': ('business_workspaces/sdc', 'moses_estimate_delivery_actions.json', 'SDC estimates'),
    'sdc_invoices': ('business_workspaces/sdc', 'moses_invoice_delivery_actions.json', 'SDC invoices'),
}


def _entries(root, name):
    if name == 'documents':
        for row in reversed(_rows(root / 'moses_pds_document_delivery_actions.json')):
            yield row.get('state'), row.get('provider_message_id')
    elif name in ACTION_LOGS:
        parent, path, _ = ACTION_LOGS[name]
        for row in reversed(_rows(root / parent / path)):
            yield row.get('state'), row.get('provider_message_id')
    elif name == 'moses':
        files = (root / 'pds_business_mail').glob('*/*.json')
        for path in sorted(files, key=lambda f:f.stat().st_mtime, reverse=True):
            row = json.loads(path.read_text())
            if row.get('case_id'):
                yield row.get('status'), row.get('provider_id')
    else:
        path = root / 'business_workspaces/sdc/atlas_inbox.sqlite'
        if path.is_file():
            with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro', uri=True, timeout=2)) as db:
                if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='replies'").fetchone():
                    yield from db.execute("""SELECT json_extract(data,'$.status'),json_extract(data,'$.provider_id')
                                            FROM replies ORDER BY rowid DESC""")


def _evidence(previous, observed):
    """An early submission event must not mask a bounce or a confirmed delivery."""
    for outcomes in (('bounced', 'failed', 'suppressed', 'complaint'), ('delivered',), ('delayed',)):
        if observed in outcomes:
            return observed
        if previous in outcomes:
            return previous
    return observed or previous


def _observations(root):
    rows = _rows(root / 'moses_resend_delivery_events.json')
    events = delivery_observations.load(root)
    for row in sorted(rows, key=lambda x:(x.get('occurred_at',''), x.get('event_id',''))):
        ref = row.get('provider_message_id')
        status = STATES.get(row.get('delivery_status'))
        if ref and status:
            events[ref] = _evidence(events.get(ref), status)
    return events


def _check(ref, key):
    # Only a UUID from a local provider receipt can select an outbound email.
    try:
        ident = str(UUID(str(ref)))
        if ident != ref:
            return None
        r = requests.get('https://api.resend.com/emails/'+ident, timeout=4,
                         allow_redirects=False, headers={'Authorization':'Bearer '+key})
        if r.status_code == 200:
            data = r.json()
            if data.get('id') == ident:
                return STATES.get(data.get('last_event'))
    except (ValueError, TypeError, AttributeError, requests.RequestException):
        pass
    return None


def report(app, platform, *, probe=False):
    """Snapshot of local evidence. Check only a bounded recent sample on boot."""
    root = Path(app.state.data_dir)
    names = (('moses','documents','dispatch','pds_orders') if platform == 'pds' else
             ('atlas','sdc_estimates','sdc_invoices','sdc_orders'))
    key = os.environ.get('RESEND_API_KEY','') if probe else ''
    if not hasattr(app.state, 'office_delivery_observations'):
        app.state.office_delivery_observations = {}
    cache = app.state.office_delivery_observations
    result = {}
    try:
        events = _observations(root)
    except (ValueError, KeyError, OSError, TypeError):
        events = {}
        result['event_ledger_error'] = 1
    for name in names:
        sample_limit = 2 if name in ACTION_LOGS else 4
        counts = Counter()
        seen = set()
        try:
            for status, ref in _entries(root, name):
                if status in ('Draft','draft','pending'):
                    counts['draft'] += 1
                elif status in ('needs_review','Check delivery','Sending','sending','uncertain'):
                    counts['uncertain'] += 1
                elif status == 'not_sent':
                    counts['not_sent'] += 1
                elif status in ('sent','submitted','Accepted'):
                    if not ref:
                        counts['uncertain'] += 1
                        continue
                    if ref in seen:
                        continue
                    seen.add(ref)
                    observed = _evidence(cache.get((name,ref)), events.get(ref))
                    if key and observed in (None, 'accepted', 'delayed') and counts['sampled'] < sample_limit:
                        counts['sampled'] += 1
                        latest = _check(ref,key)
                        if latest:
                            observed = cache[name,ref] = _evidence(observed, latest)
                            delivery_observations.remember(root,ref,observed)
                        else:
                            counts['lookup_unavailable'] += 1
                        time.sleep(.65)
                    counts[observed or 'accepted'] += 1
        except (OSError, ValueError, sqlite3.Error, TypeError, AttributeError):
            counts['unreadable'] += 1
        if counts or name not in ACTION_LOGS:
            result[name] = dict(counts)
    return result


def _inbox_counts(root, platform):
    """Apply the same reply-queue rules to a read-only projection of the two inboxes."""
    from app.services.office_followups import eligible
    if platform == 'pds':
        path = root / 'moses_intake.sqlite3'
        query = """SELECT json_extract(data,'$.state') AS state,
                    json_extract(data,'$.kind') AS kind,
                    json_extract(data,'$.channel') AS channel,
                    json_extract(data,'$.suggested_kind') AS suggested_kind,
                    json_extract(data,'$.inbox_folder') AS inbox_folder,
                    json_extract(data,'$.moses_cc') AS moses_cc,
                    json_extract(data,'$.reply_id') AS reply_id
                    FROM cases WHERE json_extract(data,'$.state')='Review'"""
    else:
        path = root / 'business_workspaces/sdc/atlas_inbox.sqlite'
        query = """SELECT state, kind,
                    (SELECT folder FROM inbox_folders WHERE ticket=tickets.id) AS inbox_folder,
                    (SELECT json_extract(data,'$.status') FROM replies WHERE ticket=tickets.id) AS reply_status,
                    json_extract(fields,'$.mail_signal') AS mail_signal,
                    json_extract(fields,'$.auto_filing.collection') AS filed_in,
                    json_extract(fields,'$.purchase_notice') AS purchase_notice
                    FROM tickets WHERE state='Review'"""
    if not path.is_file():
        return {'available': 0}
    try:
        with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro', uri=True, timeout=2)) as db:
            db.row_factory = sqlite3.Row
            return {'available': 1, 'reply_candidates': sum(
                bool(eligible(dict(row), platform)) for row in db.execute(query))}
    except (sqlite3.Error, OSError, ValueError, TypeError):
        return {'available': 0}


def _audit(app):
    from app.services import meta_ad_receipts, sdc_atlas_delivery, sdc_mail_intake
    output = {}
    for platform in ('pds','sdc'):
        try:
            output[platform] = report(app, platform, probe=True)
            output[platform]['inbox'] = _inbox_counts(Path(app.state.data_dir), platform)
            output[platform]['agent_ready'] = bool(moses_agent.readiness(platform)['ready_for_live_check'])
            output[platform]['web_enabled'] = moses_agent.web_enabled(platform)
        except Exception:
            output.setdefault(platform, {})['audit_incomplete'] = 1
    try:
        output['meta'] = meta_ad_receipts.diagnostics(app.state.data_dir, app=app)
        output['atlas_addresses_configured'] = bool(sdc_atlas_delivery.sender() and sdc_mail_intake.receiving_address())
    except Exception:
        output['atlas_audit_incomplete'] = 1
    try:
        from app.services.pds_roles import ACCOUNT_ROLES
        for name,records in [('users',app.state.users_store.list_users()),('employees',app.state.employees_store.list())]:
            counts=Counter(str(row.get('role') or '').casefold() for row in records)
            output[name]={role:counts[role] for role in ACCOUNT_ROLES}
            output[name]['legacy_field']=sum(counts[k] for k in ('lead','hybrid','lead tech','lead technician','technician'))
    except Exception:
        output['role_audit_incomplete']=1
    output['events_configured'] = bool(os.getenv('RESEND_WEBHOOK_SECRET','').startswith('whsec_'))
    logging.getLogger('uvicorn.error').info('Office delivery totals %s', json.dumps(output, sort_keys=True))
    if os.getenv('DOORKS_WORDING_CHECK'):
        from app.services import center_checks
        try:
            center_checks.verify_wording(app)
        except Exception:
            logging.getLogger('uvicorn.error').warning('PDS synthetic wording check unavailable')
    if os.getenv('DOORKS_CENTER_REVIEW_816'):
        from app.services import center_checks
        try:
            center_checks.verify_review(app)
        except Exception:
            logging.getLogger('uvicorn.error').warning('Center review incomplete')
    if os.getenv('DOORKS_CENTER_CHECK_814'):
        from app.services import center_checks
        try:
            center_checks.once(app)
        except Exception:
            logging.getLogger('uvicorn.error').warning('Center verification unavailable')


def start(app):
    if os.getenv('RENDER') == 'true' and not getattr(app.state, 'office_audit_started', False):
        app.state.office_audit_started = True
        threading.Thread(target=_audit, args=(app,), name='office-mail-check', daemon=True).start()


def chat(req, payload, platform):
    if platform not in ('pds','sdc') or getattr(payload.task_context,'attachment_id',None) or getattr(payload.job_context,'job_id',None):
        return
    text = ' '.join(payload.message.split()).strip(' .?!')
    if re.search(r'\b(?:atlas|sdc)\b' if platform=='pds' else r'\b(?:moses|pds)\b', text, re.I):
        return
    meta = platform == 'sdc' and META.fullmatch(text)
    if not meta and not QUESTION.fullmatch(text):
        return
    if platform == 'pds':
        pds_center_access.require(req)
        links = [dict(target='receptionist',label='Open Moses Center'),
                 dict(target='email_activity',label='Open Email workspace')]
    else:
        sdc_spending.guard(req)
        links = [dict(target='atlas_inbox',kind='',label='Open Atlas Center')]
    if meta:
        from app.services import meta_ad_receipts
        counts = meta_ad_receipts.diagnostics(req.app.state.data_dir)
        lines = ([f"Atlas found {counts['candidates']} possible ad receipts. {counts['expenses']} linked to expenses and {counts['review']} awaiting review."]
                 if counts.get('available') else ["I couldn’t verify the Atlas receipt records."])
        if counts.get('review'):
            if counts.get('recognized') or counts.get('unrecognized'):
                links[0].update(kind='Meta receipts',label='Review Meta receipts')
            if counts.get('unrecognized'):
                lines.append(f"Atlas couldn’t confirm {counts['unrecognized']} as receipts. They’re marked for an original email check.")
            if counts.get('sender_check'):
                lines.append(f"Check the sender on {counts['sender_check']} before using any payment details.")
            lines.append('Compare the date, payment ID and paid amount against the original before filing. Earlier receipts stay in review.')
            if counts.get('ready_for_review'):
                lines.append(f"{counts['ready_for_review']} have details ready to check.")
            lines.append('Other possible matches may be in the main inbox or already under review.')
        links.append(dict(target='sdc_expenses',label='Check expenses'))
    else:
        data = report(req.app, platform)
        lines = ['Recorded email activity across this workspace']
        labels = {'moses':'Moses replies', 'documents':'PDS estimates and invoices', 'atlas':'Atlas replies'}
        labels.update({key: spec[2] for key,spec in ACTION_LOGS.items()})
        for key, label in labels.items():
            if key not in data:
                continue
            counts = Counter(data[key])
            lines.append(f"{label} · {counts['delivered']} delivered to a mail server · {counts['accepted']} accepted without delivery confirmation · {counts['draft']} drafts")
            if problems := [f'{counts[k]} {k.replace("_"," ")}' for k in sorted(PROBLEM | {'not_sent'}) if counts[k]]:
                lines.append('Check before retrying · '+' · '.join(problems))
            if counts['unreadable'] or data.get('event_ledger_error'):
                lines.append('Some records were unavailable. These counts may be incomplete.')
        if data.get('documents',{}).get('uncertain'):
            lines.append('Check Resend before clearing a hold. In the Email workspace, include the original date and filter by “Check provider status”.')
        if data.get('documents',{}).get('bounced'):
            lines.append('Check the bounced address and any later sends in Email History. In the Email workspace, include the original date and filter by “Bounced”.')
        lines.append("Delivery to a mail server doesn’t confirm that someone read the email.")
    return dict(workspace=platform, read_only=True, answer='\n'.join(lines), navigation=links, matches=[])


def delivery(req, platform, case_id):
    """Use only the matching, authorized reply's receipt. No address lookup or retry."""
    from fastapi import HTTPException
    if platform=='pds':
        from app.routers import pds_moses_center as center
        actor=pds_center_access.require(req)
        with center.database(req) as db:
            item=db.execute('SELECT data FROM cases WHERE id=?',(case_id,)).fetchone()
        row=json.loads(item[0]) if item else {}
        reply=center._case_reply(req,row) if str(row.get('reply_owner'))==str(actor['id']) else None
        name='moses'
    elif platform=='sdc':
        from app.services import sdc_mail_intake as inbox
        sdc_spending.guard(req)
        with inbox.database(req) as db:
            reply=inbox.ticket(db,case_id)['reply']
        name='atlas'
    else:
        raise HTTPException(403,'Select a supported workspace.')
    if not reply or reply.get('status') not in ('Accepted','submitted') or not reply.get('provider_id'):
        raise HTTPException(404,'No accepted reply receipt available for this ticket.')
    ref=reply['provider_id']
    try:
        state=_observations(Path(req.app.state.data_dir)).get(ref)
    except (OSError,ValueError,KeyError,TypeError):
        state=None
    cache=getattr(req.app.state,'office_delivery_observations',{})
    state = _evidence(cache.get((name,ref)), state)
    if state not in {'delivered','bounced','failed','suppressed','complaint'}:
        if key:=os.environ.get('RESEND_API_KEY',''):
            latest=_check(ref,key)
            if latest:
                state = cache[name,ref] = _evidence(state, latest)
                req.app.state.office_delivery_observations=cache
                delivery_observations.remember(req.app.state.data_dir,ref,state)
    state=state or 'accepted'
    answer={'delivered':'Delivered to the recipient’s mail server. This does not confirm the message was read.',
            'accepted':'The provider accepted the message. Delivery is still unconfirmed.',
            'delayed':'Delivery is delayed. Check the provider before retrying.',
            'bounced':'The message bounced. Verify the recipient address before retrying.',
            'suppressed':'The provider suppressed the message. Review the address and suppression reason.',
            'failed':'Delivery failed. Check the provider for the reason.',
            'complaint':'A spam complaint was reported. Review it before contacting this recipient.'}
    return {'status':state,'answer':answer[state]}


def document_checks(req):
    """List affected sends only for Moses Center admins. All actions open history, never compose."""
    pds_center_access.require(req)
    root=Path(req.app.state.data_dir)
    try:
        rows=_rows(root/'moses_pds_document_delivery_actions.json')
        events=_observations(root)
    except (OSError,ValueError,TypeError,KeyError):
        return []
    cache=getattr(req.app.state,'office_delivery_observations',{})
    items=[]
    pending=[]
    seen=set()
    for row in reversed(rows):
        snap=row.get('snapshot') or {}
        if not isinstance(snap,dict):
            continue
        kind=snap.get('kind')
        number=str(snap.get('number') or '').upper()
        if kind not in ('estimate','invoice') or not re.fullmatch(('RE' if kind=='estimate' else 'JS')+r'\d{5,}',number):
            continue
        state=row.get('state')
        ref=row.get('provider_message_id')
        if not isinstance(ref,str):
            ref=None
        if state in ('uncertain','sending','needs_review') or state=='sent' and not ref:
            status='uncertain'
        elif state=='sent' and ref:
            status=_evidence(cache.get(('documents',ref)),events.get(ref))
        else:
            continue
        status=status or 'accepted'
        if (number,status) in seen:
            continue
        item=dict(kind=kind,number=number,status=status)
        if status in PROBLEM:
            items.append(item)
        elif status=='accepted' and len(pending)<5:
            pending.append(item)
        seen.add((number,status))
    items.sort(key=lambda r:r['status'] not in delivery_observations.BAD)
    return (items+pending)[:50]
