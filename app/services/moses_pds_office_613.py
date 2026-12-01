"""Bounded PDS office discovery from saved records, with no data backfills.

Legacy CRM, calendar and several accounting getters can create or rewrite data
on reads. This adapter reads their current files strictly, then reuses verified
briefing/priority logic with an immutable snapshot. Finance keeps the PDS PIN.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from app.services.moses_pds_document_sources_613 import _guard


COLLECTIONS = ('jobs', 'customers', 'contacts', 'suppliers', 'documents', 'purchase_orders', 'receipts')
_FIELDS = {
    'jobs': ('id', 'job_number', 'customer', 'customer_name', 'address', 'status', 'date',
             'start_time', 'scheduled_time', 'assigned_to', 'estimate_number', 'invoice_number', 'po_number'),
    'customers': ('id', 'company_name', 'address', 'city', 'state', 'zip_code', 'phone_number', 'email'),
    'contacts': ('id', 'name', 'company_name', 'customer_id', 'title', 'phone_number', 'cell_phone', 'email'),
    'suppliers': ('id', 'name', 'contact', 'phone', 'email', 'city', 'state', 'status'),
    'documents': ('id', 'type', 'number', 'job_id', 'job_number', 'customer', 'date', 'created_at',
                  'total', 'subtotal', 'status'),
    'purchase_orders': ('id', 'po_number', 'vendor', 'supplier_id', 'job_id', 'work_order', 'customer',
                        'date', 'needed_by', 'status', 'received_status', 'quantity', 'received_quantity', 'total'),
    'receipts': ('id', 'vendor', 'date', 'amount', 'category', 'job_number', 'po_number', 'authorized'),
}


def _text(value, limit=240):
    return ' '.join(value.split())[:limit] if isinstance(value, str) else str(value)[:limit] if isinstance(value, (int, float)) and not isinstance(value, bool) else ''


def _read(path, key=None):
    path = Path(path)
    if not path.is_file():
        return None
    try:
        if path.stat().st_size > 64 * 1024 * 1024:
            raise ValueError('Store too large')
        data = json.loads(path.read_text(encoding='utf-8'))
        rows = data.get(key) if isinstance(data, dict) and key else data
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise ValueError('Invalid store format')
        return rows
    except (OSError, ValueError, UnicodeError) as exc:
        raise HTTPException(503, 'Saved records could not be verified') from exc


def _rows(request, collection):
    _guard(request)
    if collection not in COLLECTIONS:
        raise HTTPException(403, 'That collection is not exposed to Moses')
    state = request.app.state
    root = Path(state.data_dir)
    crm = getattr(state, 'crm_store', None)
    if collection == 'jobs':
        path = getattr(getattr(state, 'calendar_store', None), 'path', root / 'calendar_jobs.json')
        rows = _read(path, 'jobs')
    elif collection in ('customers', 'contacts'):
        path = getattr(crm, collection + '_path', root / (collection + '_db.json'))
        # Both lists and {items:[...]} occur in the existing CRM store.
        rows = _read(path, 'items')
    elif collection == 'documents':
        path = getattr(getattr(state, 'documents_store', None), 'index_path', root / 'documents_index.json')
        rows = _read(path, 'items')
    elif collection == 'suppliers':
        rows = _read(root / 'pds_suppliers' / 'records.json')
        if rows is not None:
            from app.services.pds_supplier_archive import is_archived
            rows = [row for row in rows if not is_archived(row)]
    elif collection == 'purchase_orders':
        rows = _read(root / 'pds_purchase_orders' / 'records.json')
    else:
        from app.routers.accounting import require_office
        require_office(request)
        rows = _read(root / 'receipts' / 'receipts.json')
        if rows is not None:
            rows = [row for row in rows if not row.get('deleted_at')]
    return rows


def _safe(collection, row):
    result = {}
    for field in _FIELDS[collection]:
        value = row.get(field)
        if isinstance(value, (str, int, float)) and not isinstance(value, bool):
            result[field] = _text(value, 500 if field == 'address' else 240)
        elif field == 'authorized' and isinstance(value, bool):
            result[field] = value
    if collection == 'documents' and not result.get('id'):
        filename = _text(row.get('filename'), 160)
        if filename and Path(filename).name == filename and '/' not in filename and '\\' not in filename:
            result['id'] = filename
    return result


def _status_error(exc):
    return {'available': False, 'locked': exc.status_code in (401, 403), 'count': None,
            'reason': 'Unlock the PDS Accounting Hub to view these records' if exc.status_code == 403
                      else 'Saved records are currently unavailable'}


def _collection_section(request, collection):
    try:
        rows = _rows(request, collection)
    except HTTPException as exc:
        return _status_error(exc)
    if rows is None:
        return {'available': False, 'locked': False, 'count': None, 'reason': 'No saved source could be verified'}
    return {'available': True, 'count': len(rows), 'source': 'PDS saved ' + collection,
            'examples': [_safe(collection, row) for row in rows[:4]], 'limited_to': 4}


def search_records(request, collection, query):
    _guard(request)
    if not isinstance(query, str) or not 1 <= len(query.strip()) <= 200:
        raise HTTPException(422, 'Use a search of 1–200 characters')
    try:
        rows = _rows(request, collection)
    except HTTPException as exc:
        if exc.status_code == 403 and collection not in COLLECTIONS:
            raise
        return {'workspace': 'pds', 'collection': collection, 'read_only': True,
                'matches': [], **_status_error(exc)}
    if rows is None:
        return {'workspace': 'pds', 'collection': collection, 'read_only': True,
                'available': False, 'matching_count': None, 'matches': [],
                'reason': 'Saved source is unavailable; this does not mean zero records'}
    terms = re.findall(r'[\w@.+-]+', query.casefold())
    if not terms:
        raise HTTPException(422, 'Enter a name, address or record number')
    safe = [_safe(collection, row) for row in rows]
    matches = [row for row in safe if all(term in ' '.join(str(v) for v in row.values()).casefold() for term in terms)]
    return {'workspace': 'pds', 'collection': collection, 'read_only': True, 'available': True,
            'matching_count': len(matches), 'matches': matches[:12], 'truncated': len(matches) > 12,
            'note': 'Search suggestions only. Use an exact record ID and review ambiguous matches before an action.'}


def record_detail(request, collection, record_id):
    _guard(request)
    if not isinstance(record_id, str) or not 1 <= len(record_id) <= 200:
        raise HTTPException(422, 'Exact record ID required')
    rows = _rows(request, collection)
    if rows is None:
        raise HTTPException(503, 'Saved source is unavailable')
    matches = [_safe(collection, row) for row in rows if _safe(collection, row).get('id') == record_id]
    if not matches:
        raise HTTPException(404, 'Record was not found in the active PDS workspace')
    if len(matches) != 1:
        raise HTTPException(409, 'Record identity is ambiguous')
    return {'workspace': 'pds', 'collection': collection, 'read_only': True,
            'verified': True, 'record': matches[0]}


def _amount(value):
    if isinstance(value, bool) or value in (None, ''):
        raise ValueError('Missing amount')
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError('Invalid amount') from None
    if not amount.is_finite() or amount < 0 or amount > 100000000:
        raise ValueError('Invalid amount')
    return amount


def _accounting(request):
    from app.routers.accounting import require_office
    from app.routers.accounting_ledger import guard, bill_balances
    try:
        require_office(request)
        guard(request, 'pds')
    except HTTPException as exc:
        return _status_error(exc)
    root = Path(request.app.state.data_dir)
    result = {'available': True, 'source': 'PDS saved manual accounting records',
              'bank_verified': False, 'note': 'Manual records are not bank-confirmed. Uploaded receipts are not posted expenses; '
              'these source totals are separate and must not be added together as revenue or profit.'}
    snapshots = {}
    for name, path in [('receivables', root / 'accounting' / 'receivables.json'),
                       ('bills', root / 'accounting_ledger' / 'pds' / 'bills.json'),
                       ('payments', root / 'accounting_ledger' / 'pds' / 'payments.json')]:
        try:
            rows = _read(path)
            if rows is None:
                result[name] = {'available': False, 'count': None}
                continue
            snapshots[name] = rows
            if name == 'receivables':
                total = sum((_amount(row.get('invoice_total')) for row in rows), Decimal(0))
                paid = sum((_amount(row.get('paid_amount')) for row in rows), Decimal(0))
                result[name] = {'available': True, 'count': len(rows), 'recorded_invoice_total': str(total),
                                'recorded_paid_amount': str(paid), 'recorded_balance': str(total - paid)}
            elif name == 'bills':
                total = sum((_amount(row.get('amount')) for row in rows if row.get('status') != 'Voided'), Decimal(0))
                result[name] = {'available': True, 'count': len(rows), 'recorded_supplier_bill_total': str(total)}
            else:
                if any(row.get('direction') not in ('sent', 'received') for row in rows):
                    raise ValueError('Invalid direction')
                received = sum((_amount(row.get('amount')) for row in rows if row['direction'] == 'received'), Decimal(0))
                sent = sum((_amount(row.get('amount')) for row in rows if row['direction'] == 'sent'), Decimal(0))
                result[name] = {'available': True, 'count': len(rows), 'recorded_received': str(received),
                                'recorded_sent': str(sent), 'verification': 'Manual entries; unverified'}
        except (HTTPException, ValueError, TypeError):
            result[name] = {'available': False, 'count': None, 'reason': 'Saved financial values require review'}
    if all(result[name]['available'] for name in ('bills', 'payments')):
        # Existing allocation rules are reused only after amounts were checked.
        bills = snapshots['bills']
        payments = snapshots['payments']
        try:
            reconciled = bill_balances(bills, payments)
            result['bills']['recorded_balance'] = str(sum((Decimal(row['balance']) for row in reconciled
                                                          if row.get('status') != 'Voided'), Decimal(0)))
            result['bills']['with_recorded_balance'] = sum(Decimal(row['balance']) > 0 for row in reconciled
                                                          if row.get('status') != 'Voided')
        except (InvalidOperation, KeyError, TypeError, ValueError):
            result['bills']['balance_available'] = False
    return result


def overview(request):
    _guard(request)
    from app.services.moses_briefing import brief
    from app.services.moses_priorities import priorities
    from app.services.moses_pds_timecards import pending_approvals
    result = {'workspace': 'pds', 'read_only': True, 'records_changed': False,
              'generated_at': datetime.now(ZoneInfo('America/Los_Angeles')).isoformat(),
              'collections': {collection: _collection_section(request, collection) for collection in COLLECTIONS}}
    try:
        jobs = _rows(request, 'jobs')
        if jobs is None:
            raise HTTPException(503, 'Saved jobs unavailable')
        proxy = SimpleNamespace(state=request.state, session=request.session,
            app=SimpleNamespace(state=SimpleNamespace(calendar_store=SimpleNamespace(list_jobs=lambda: jobs))))
        result['work_queues'] = {'available': True, **brief(proxy)}
        result['priorities'] = {'available': True, **priorities(proxy)}
        today = datetime.now(ZoneInfo('America/Los_Angeles')).date()
        end = today + timedelta(days=14)
        upcoming = []
        for row in jobs:
            try:
                date = datetime.fromisoformat(str(row.get('date') or '')[:10]).date()
            except ValueError:
                continue
            if today <= date <= end and str(row.get('status') or '').casefold() not in ('cancelled', 'canceled'):
                upcoming.append(row)
        upcoming.sort(key=lambda row: (str(row.get('date')), str(row.get('start_time') or '')))
        result['schedule'] = {'available': True, 'start': str(today), 'end': str(end),
                              'count': len(upcoming), 'items': [_safe('jobs', row) for row in upcoming[:12]],
                              'truncated': len(upcoming) > 12, 'note': 'Saved job dates; confirm appointments and staff availability.'}
    except HTTPException as exc:
        for key in ('work_queues', 'priorities', 'schedule'):
            result[key] = _status_error(exc)
    try:
        result['timecards'] = {'available': True, **pending_approvals(request)}
    except HTTPException as exc:
        result['timecards'] = _status_error(exc)
    result['accounting'] = _accounting(request)
    return result


def capabilities(request):
    _guard(request)
    from app.services.moses_butler_flow import capabilities as existing
    return {'workspace': 'pds', 'read_only_collections': list(COLLECTIONS),
            'read_only_overviews': ['work_queues', 'priorities', 'schedule', 'accounting', 'timecard_approval_counts'],
            'drafts': ['estimate', 'invoice', 'purchase_order'], 'work_plans': True,
            'existing_approval_actions': existing(request)['actions'],
            'financial_access': 'PDS Accounting Hub unlock required',
            'external_execution_from_chat': False, 'payroll_details_exposed': False,
            'note': 'Moses can research, prepare saved drafts, and coordinate review steps. '
                    'Approved actions keep their existing permission and execution screens.'}
