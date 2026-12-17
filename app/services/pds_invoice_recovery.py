"""Office-only reconciliation of local invoice copies, never a Desktop write."""
from contextlib import ExitStack
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
from uuid import uuid4

from fastapi import HTTPException
from app.routers import accounting_ledger
from app.services import (pds_desktop_directory as directory, pds_desktop_numbers as numbers,
                          pds_desktop_posting as posting, pds_invoice_removal as removal,
                          pds_invoice_tracker as tracker, pds_native_receivables as native,
                          pds_qbwc as desktop, pds_quickbooks_bridge as qb,
                          pds_quickbooks_numbering as numbering)
from app.services.file_transaction import file_transaction
from app.services.pds_supplier_archive import write_guard


def version_of(*values):
    return sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


def conflict_for(key, scope, check, refs, posts):
    """Never take another document's active number, including an unconfirmed Add receipt."""
    if not check.get('reference'):
        return ''
    for table in (refs, posts):
        for k, row in table.items():
            if k == key or not k.startswith('invoice:'):
                continue
            if table is posts and row.get('state') != 'created':
                continue
            if (row.get('quickbooks_company_id') or row.get('scope')) != scope:
                continue
            if ((row.get('quickbooks_number') or row.get('reference')) == check['reference']
                    or (check.get('txn') and (row.get('quickbooks_record_id') or row.get('txn')) == check['txn'])):
                return f"QuickBooks #{check['reference']} is held by {k.split(':')[1]}. Review that copy first."
    return ''


def blocker_for(number, scope, post, ref, check, portal, settings, payments, live):
    if ((ref and ref.get('quickbooks_company_id') != scope) or (post and post.get('scope') != scope)
            or (check and check.get('scope') != scope) or any(x.get('scope') != scope for x in portal.values())):
        return 'A different Desktop company owns this record. Verify the connection first.'
    if post and post.get('state') not in ('created', 'blocked', 'cancelled'):
        return 'Cancel the queued posting or reconcile its pending result in QuickBooks first.'
    if check.get('state') == 'queued':
        return 'Run Web Connector to finish the current number check.'
    events = settings.get('office_payments', {}).get(number, [])
    if payments or (events and events[-1]['paid']):
        return 'Reconcile the received payment before changing this invoice.'
    for entry in [live, *portal.values()]:
        if entry.get('payments') or entry.get('settled_amount') or entry.get('pay_url'):
            return 'Review the invoice payments or clear the active Pay Now link first.'
        if entry.get('balance') is not None:
            amount = Decimal(str(entry['balance']))
            if amount <= 0 or (entry.get('total') and amount != Decimal(str(entry['total']))):
                return 'Review the QuickBooks payment or credit on this invoice first.'
    history = settings.get(scope, {}).get('history', {}).get(number, {})
    if any(r.get('state') in ('Sending', 'Check delivery') for r in history.values()):
        return 'Resolve the outstanding reminder delivery first.'
    return ''


def reconcile(request, number, decision=None):
    desktop._guard(request)
    if not qb.INVOICE_RE.fullmatch(number) or number != number.upper():
        raise HTTPException(422, 'Select the original Doorks invoice number.')
    state = request.app.state
    store = state.documents_store
    key = 'invoice:' + number
    profile = desktop._path(request)
    journal = posting.journal(request)
    links = numbering._links_path(request)
    handoff = qb._ledger_path(request)
    reminders = tracker.ledger(request)
    audit = Path(state.data_dir) / 'pds_invoice_corrections.json'
    with ExitStack() as locks:
        # Same advisory locks as Desktop, reminders, and ordinary local invoice removal.
        locks.enter_context(file_transaction(profile))
        locks.enter_context(file_transaction(reminders))
        locks.enter_context(write_guard(request, 'pds'))
        for path in (handoff, links, journal, store.index_path, getattr(state.calendar_store, 'path', None)):
            if path:
                locks.enter_context(file_transaction(path))
        record = qb._load(profile)['items']
        if not record.get('verified_at') or record.get('origin') != desktop._origin():
            raise HTTPException(409, 'Verify the Desktop company first.')
        scope = directory.company_scope(record)
        row = qb._rows(request).get(number)
        if not row or row.get('filename') != number + '.pdf':
            raise HTTPException(404, 'Refresh Saved Invoices. This Doorks copy is unavailable.')
        refs, posts = qb._load(links), qb._load(journal)
        ref = refs['items'].get(key, {})
        post = posts['items'].get(key, {})
        check = record.get('number_checks', {}).get(key, {})
        portal = {k:r for k,r in record.get('portal_invoices', {}).items() if r.get('number') == number}
        settings = qb._load(reminders)
        payments = [p for p in accounting_ledger.load(accounting_ledger.path(request, 'pds', 'payments'))
                    if p.get('direction') == 'received' and str(p.get('reference_id') or '').strip().upper() == number]
        live = native.linked_amounts(request, record).get(number, {})
        blocker = blocker_for(number, scope, post, ref, check, portal, settings['items'], payments, live)
        current = ref.get('quickbooks_number') or post.get('reference') or ''
        match = bool(check.get('recovery') and check.get('state') == 'matched' and check.get('txn'))
        conflict = conflict_for(key, scope, check, refs['items'], posts['items'])
        ledger = qb._load(handoff)
        previous = ledger['items'].get(number)
        version = version_of(scope, row['document_version'], row['fingerprint'], previous, ref, post, check, portal,
                             live, conflict, blocker)
        if not decision:
            message = check.get('message', '') if check.get('recovery') else ''
            if live.get('missing'):
                message = ('The last complete Desktop read no longer showed the old transaction. ' + message).strip()
            return dict(number=number, customer=row['customer'], total=row['total'], quickbooks_number=current,
                        state=check.get('state') or post.get('state') or ('linked' if ref else 'unlinked'),
                        blocker=blocker, reference=check.get('reference', ''), message=message, matched=match,
                        conflict=conflict, version=version)
        if not decision.confirm or decision.version != version or blocker:
            raise HTTPException(409, blocker or 'Refresh this invoice before confirming the correction.')
        actor = request.state.auth_user['id']
        history = qb._load(audit)
        if decision.action == 'check':
            reference = decision.reference.strip()
            if not reference or not reference.isprintable():
                raise HTTPException(422, 'Enter the exact invoice number in QuickBooks.')
            _, values = numbers.source_and_check(request, record, 'invoice', number, recovery=True, auto_match=True)
            # A Desktop memo can still name an archived duplicate. Only permit that exact
            # historical transaction on the same job and never use this shortcut for shared payers.
            retired = store._load().get('retired_invoice_numbers', [])
            source = store.get_document(row['filename'])
            matches = {h['number']:h['txn'] for h in history['items'].values()
                       if h['action'] == 'remove' and h['scope'] == scope and h['number'] in retired
                       and h['txn'] and h['reference'] == reference and h['job_id']
                       and h['job_id'] == source.get('job_id')}
            record.setdefault('number_checks', {})[key] = dict(values, id=uuid4().hex, scope=scope, kind='invoice',
                shared_payer=numbers.shared_customer(request, record, values['party']), recovery=True,
                retired_matches=matches, reference=reference, state='queued',
                message='Run Web Connector, then reopen Fix QuickBooks link to confirm the match.')
            desktop._store(profile, record)
            return {'message':record['number_checks'][key]['message']}
        if decision.action == 'confirm':
            if conflict or not match or (decision.reference and decision.reference != check['reference']):
                raise HTTPException(409, conflict or 'Check the existing invoice in Web Connector first.')
        elif decision.action != 'remove':
            raise HTTPException(422, 'Unknown invoice action.')
        # Preserve receipts and local records before modifying the active projections.
        txn = ref.get('quickbooks_record_id') or post.get('txn') or ''
        source = store.get_document(row['filename']) or {}
        history['items'][version] = dict(number=number, action=decision.action, scope=scope, actor=actor,
            at=datetime.now(timezone.utc).isoformat(), job_id=source.get('job_id'), txn=txn, reference=current,
            previous=ref, handoff=previous, receipt=post, check=check, portal=portal)
        qb._save(audit, history)
        # An unlinked transaction can reappear in Desktop-only receivables. Prevent
        # an automatic second reminder until the office explicitly resumes it.
        if txn and (decision.action == 'remove' or txn != check.get('txn')):
            native_key = 'QB-' + sha256((scope+'|'+txn).encode()).hexdigest()
            paused = settings['items'].setdefault('paused_invoices', [])
            if native_key not in paused:
                paused.append(native_key)
                qb._save(reminders, settings)
        if decision.action == 'remove':
            removal.remove(request, row['filename'], row.get('displayed_at'), reconciled=True)
            if refs['items'].pop(key, None):
                qb._save(links, refs)
            record.get('number_checks', {}).pop(key, None)
            message = number + ' archived in Doorks. QuickBooks was unchanged.'
        else:
            numbers.save_checked_reference(request, record, 'invoice', number, check, actor,
                                           'office_correction', replacing=ref)
            entry = qb.prepared_entry(request, check['version'])
            if check['version'] == row['document_version']:
                entry['basis'] = 'office_review_without_email'
            ledger['items'][number] = entry
            qb._save(handoff, ledger)
            message = number + ' linked to QuickBooks #' + check['reference'] + '. No invoice was created.'
        if posts['items'].pop(key, None):
            qb._save(journal, posts)
        for ident in portal:
            del record['portal_invoices'][ident]
        desktop._store(profile, record)
        return {'message':message}
