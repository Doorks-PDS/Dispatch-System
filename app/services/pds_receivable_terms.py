"""Keep the saved invoice, delivered copy and verified Desktop record distinct."""
from datetime import date, timedelta
import logging

from fastapi import HTTPException

from app.services.invoice_terms import due_date, payment_days
from app.services.pds_desktop_learning import terms_key


def on_edit(request, before, doc):
    if (doc.get('type') != 'invoice' or doc.get('platform', 'pds') not in ('', 'pds')
            or request.session.get('active_platform') != 'pds'
            or terms_key(doc.get('terms')) == terms_key(before.get('terms'))):
        return None
    if getattr(request.state, 'auth_role', '') != 'office_admin':
        return {'state':'review', 'message':'Terms saved. An office admin can review any QuickBooks link in Receivables.'}
    try:
        from app.services.pds_desktop_invoice_terms import queue
        return queue(request, doc['number'], expected_terms=doc['terms'],
                     expected_due=doc.get('due_date',''), before=before)
    except HTTPException as exc:
        if exc.status_code in {404,409,422} and isinstance(exc.detail,str):
            return {'state':'review','message':exc.detail}
    except Exception:
        # The local edit committed. A second save could now replace newer work.
        logging.getLogger(__name__).exception('Unable to queue the edited invoice terms')
    return {'state':'review','message':'Check the QuickBooks terms in Accounts Receivable before sending.'}


def invoice_basis(doc, snapshot, sent):
    """Legacy emails without a printed date retain their original cadence."""
    printed = snapshot.get('due_date')
    days = payment_days(doc.get('terms'))
    current = due_date(doc.get('terms'), doc.get('date'))
    if days is None:
        return None, bool(printed)
    if current and (printed or not sent):
        return date.fromisoformat(doc['date']), bool(printed and current != printed)
    if printed:
        try:
            return date.fromisoformat(printed) - timedelta(days=days), False
        except (TypeError, ValueError, OverflowError):
            return None, True
    return sent, False


def reconcile(row, balance, stale_copy, changed_source):
    """An invoice edit should be visible even while the connector is offline."""
    header = balance.get('desktop_header') or {}
    sync = balance.get('terms_sync') or {}
    if sync:
        row['terms_sync'] = sync
    mismatch = False
    if header and not header.get('missing'):
        row.update(qb_terms=header.get('terms') or '', qb_due=header.get('due') or '')
        if row.get('terms') and row['qb_terms']:
            mismatch = terms_key(row['terms']) != terms_key(row['qb_terms'])
        if row['qb_due'] and row.get('due') and row['qb_due'] != row['due']:
            mismatch = True
    state = sync.get('state')
    if row.get('closed') or header.get('missing'):
        return
    pending = state in ('queued','issued')
    unresolved = state in ('review','stopped') or (state == 'synced' and (
        terms_key(sync.get('terms')) != terms_key(row.get('terms'))
        or sync.get('due_date') != row.get('due')))
    if row.get('qb_number') and row.get('due') and row.get('terms') and not pending:
        if mismatch or unresolved or changed_source:
            row['terms_can_sync'] = True
    if pending or mismatch or unresolved or stale_copy:
        row['terms_review'] = True
        row['reissue_required'] = stale_copy
        row['terms_mismatch'] = mismatch
        row.update(next_date='', days_left=None, sync_review=True, status='Review invoice terms')
        row.pop('payment_url',None)
