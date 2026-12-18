"""PDS supplier purchase order QuickBooks handoff; no external accounting writes.

Prepare-only queue, independent of customer PO numbers and invoice handoffs.
Office Admin only. POs are non-posting commitments, not vendor bills, payments,
or inventory movements. QB vendor/expense item matching is deferred to the adapter.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

from fastapi import HTTPException
from app.services import pds_quickbooks_bridge as qb

PO_RE = re.compile(r'PO-\d{5,}\Z', re.I)
CENT = Decimal('0.01')
MAX_ROWS = 10000
MAX_LINES = 100


def _path(request):
    return Path(request.app.state.data_dir) / 'pds_quickbooks_po_handoff.json'


def _source(request):
    path = Path(request.app.state.data_dir) / 'pds_purchase_orders' / 'records.json'
    if not path.is_file():
        return []
    try:
        orders = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise HTTPException(503, 'Supplier PO register unreadable; office review required') from exc
    if not isinstance(orders, list) or len(orders) > MAX_ROWS or any(not isinstance(x, dict) for x in orders):
        raise HTTPException(503, 'Supplier PO register invalid; office review required')
    return orders


def _lines(po):
    value = po.get('line_items') or ''
    try:
        if isinstance(value, str):
            value = json.loads(value) if value.strip() else []
    except ValueError as exc:
        raise ValueError('PO line items need review') from exc
    if not isinstance(value, list) or not value or len(value) > MAX_LINES:
        raise ValueError('PO needs valid line items')
    subtotal = Decimal(0)
    for line in value:
        if not isinstance(line, dict) or not str(line.get('item') or line.get('description') or '').strip():
            raise ValueError('PO item or description missing')
        qty = qb._money(line.get('quantity'))
        rate = qb._money(line.get('rate'))
        if qty <= 0 or rate < 0:
            raise ValueError('Invalid supplier quantity or purchase cost')
        subtotal += qty * rate
    return subtotal.quantize(CENT, rounding=ROUND_HALF_UP), len(value)


def _job(po, jobs):
    job_id = str(po.get('job_id') or '').strip()
    number = str(po.get('work_order') or po.get('work_order_number') or '').strip()
    if not (job_id or number):
        return None
    matches = [x for x in jobs if isinstance(x, dict) and (
        str(x.get('id') or '') == job_id if job_id else
        str(x.get('job_number') or '').casefold() == number.casefold())]
    if len(matches) != 1:
        return None
    job = matches[0]
    if number and str(job.get('job_number') or '').casefold() != number.casefold():
        return None
    if po.get('customer') and str(job.get('customer') or '').strip().casefold() != str(po.get('customer') or '').strip().casefold():
        return None
    return job


def standalone(po):
    """Only a saved supplier with no ticket reference can represent an unassigned order."""
    return (bool(str(po.get("supplier_id") or "").strip())
            and not any(str(po.get(k) or "").strip() for k in (
                "job_id", "job_number", "work_order", "work_order_number", "customer_id"))
            and not str(po.get("id") or "").startswith("qbpo-")
            and not any(po.get(k) for k in ("deleted_at", "archived_at", "voided_at", "quickbooks_number"))
            and (po.get("platform") or po.get("workspace") or "pds") == "pds")


def _row(po, jobs):
    number = str(po.get('po_number') or '').strip().upper()
    if not PO_RE.fullmatch(number):
        return None
    vendor = str(po.get('vendor') or '').strip()
    job = _job(po, jobs)
    source_id = str(po.get('id') or '').strip()
    status = str(po.get('status') or 'Draft').strip() or 'Draft'
    normalized = status.casefold().replace('_', ' ').replace('-', ' ')
    reasons = []
    if not source_id:
        reasons.append('Saved PO ID missing')
    if not vendor:
        reasons.append('Supplier is required')
    if not job and not standalone(po):
        reasons.append('Check the job reference or select a supplier for an unassigned order')
    if normalized not in ('ordered', 'shipped', 'en route', 'delivered', 'received'):
        reasons.append('PO must be ordered or later; draft/cancelled POs are excluded')
    subtotal = tax = shipping = total = Decimal('0')
    count = 0
    try:
        subtotal, count = _lines(po)
        tax = qb._money(po.get('tax'))
        shipping = qb._money(po.get('shipping'))
        saved_total = qb._money(po.get('total'))
        total = (subtotal + tax + shipping).quantize(CENT, rounding=ROUND_HALF_UP)
        if tax < 0 or shipping < 0 or total <= 0:
            raise ValueError('PO costs, tax and shipping must be valid')
        if abs(saved_total - total) > CENT:
            raise ValueError('Saved PO total does not match supplier lines plus tax and shipping')
    except (ValueError, TypeError) as exc:
        reasons.append(str(exc))
    row = {
        'number': number, 'source_id': source_id, 'vendor': vendor,
        'supplier_id': str(po.get('supplier_id') or ''),
        'job_number': str(job.get('job_number') or '') if job else str(po.get('work_order') or po.get('work_order_number') or ''),
        'customer': str(po.get('customer') or ''), 'date': str(po.get('date') or ''),
        'order_status': status, 'line_count': count,
        'subtotal': f'{subtotal:.2f}', 'tax': f'{tax:.2f}',
        'shipping': f'{shipping:.2f}', 'total': f'{total:.2f}',
        'needs_review': reasons, 'ready': not reasons,
        'vendor_mapping_required': True,
        'note': 'QuickBooks vendor and item matching are required before any future live synchronization.',
    }
    # Fingerprint includes the complete source record so any later change to
    # vendor, quantities, shipping, status, tracking or job invalidates stage.
    source_digest = hashlib.sha256(json.dumps(po, sort_keys=True, default=str).encode()).hexdigest()
    row['fingerprint'] = hashlib.sha256(json.dumps({'row': row, 'source_digest': source_digest}, sort_keys=True).encode()).hexdigest()
    row['can_prepare_without_email'] = normalized == 'draft' and len(reasons) == 1 and reasons[0].startswith('PO must be ordered')
    row['desktop_references'] = qb.desktop_references(job, po, invoice=False)
    return row


def _rows(request, *, handoffs=None):
    jobs = request.app.state.calendar_store.list_jobs()
    if not isinstance(jobs, list):
        raise HTTPException(503, 'Saved PDS jobs unavailable')
    from app.services import pds_sent_orders as sent
    accepted = sent.receipt_index(request)
    if handoffs is None:
        handoffs = qb._load(_path(request))['items']
    rows = []
    for po in _source(request):
        # Previously sent POs may still be marked Draft by the old email workflow.
        if (str(po.get("status") or "draft").casefold() in sent.OPEN_PO and
                any(sent.accepted(po, receipt) for receipt in accepted.get(po.get("id"), []))):
            po = dict(po, status="Ordered")
        row = _row(po, jobs)
        if row and row['ready'] and row['order_status'] == 'Ordered':
            entry = handoffs.get(row['number']) or {}
            if (entry.get('basis') == 'office_confirmed_order'
                    and any(sent.accepted(po, event) for event in accepted.get(po.get("id"), []))):
                # An approved order can be queued before the supplier email.
                # Preserve its version only when acceptance changed Draft to
                # Ordered and every other source field is still identical.
                approved = _row(dict(po, status="Draft"), jobs)
                if approved['fingerprint'] == entry.get('fingerprint'):
                    row.update(fingerprint=approved['fingerprint'], prepared_without_email=True)
        rows.append(row)
    # Duplicate supplier PO number is always an exception, not an arbitrary pick.
    numbers = [r['number'] for r in rows if r]
    if len(numbers) != len(set(numbers)):
        raise HTTPException(409, 'Duplicate supplier PO numbers require office reconciliation')
    result = {r['number']: r for r in rows if r is not None}
    for number, row in result.items():
        entry = handoffs.get(number) or {}
        if (row['can_prepare_without_email'] and entry.get('basis') == 'office_confirmed_order'
                and entry.get('fingerprint') == row['fingerprint']):
            row.update(ready=True, needs_review=[], can_prepare_without_email=False, prepared_without_email=True)
    return result


def review_exclusions(request):
    return Path(request.app.state.data_dir) / "pds_qb_po_review_exclusions.json"


def set_review_exclusion(request, number, fingerprint, excluded):
    from app.services import pds_desktop_posting as posting
    qb._admin(request, mutation=True)
    current = _rows(request).get(number)
    if not current or current["fingerprint"] != fingerprint:
        raise HTTPException(409,"The purchase order changed. Refresh its review.")
    order = next((p for p in _source(request) if p.get("po_number")==number), {})
    if excluded and (qb._money(order.get("total")) != 0 or current["ready"] or
            qb._load(posting.journal(request))["items"].get("supplier_po:"+number,{}).get("state") in ("queued","issued","uncertain")):
        raise HTTPException(409,"Only a zero-total PO without a pending Desktop transaction can be set aside.")
    path = review_exclusions(request)
    with qb._lock(path):
        ledger=qb._load(path)
        if excluded:
            ledger["items"][number]={"fingerprint":fingerprint,"by":request.state.auth_user["id"],"at":datetime.now(timezone.utc).isoformat()}
        else:
            ledger["items"].pop(number,None)
        qb._save(path,ledger)
    return {"excluded":excluded}


def preview(request):
    qb._admin(request)
    rows = _rows(request)
    ledger = qb._load(_path(request))['items']
    from app.services import pds_desktop_numbers as desktop
    excluded = qb._load(review_exclusions(request))["items"]
    refs = desktop.scoped_refs(request)
    for number, row in rows.items():
        row['review_excluded'] = excluded.get(number,{}).get('fingerprint')==row['fingerprint']
        link = refs.get('supplier_po:'+number)
        if link:
            row['quickbooks_number'] = link['quickbooks_number']
        item = ledger.get(number)
        state = item.get('state') if isinstance(item, dict) else None
        if item and item.get('fingerprint') != row['fingerprint']:
            row['previous_version'] = item.get('fingerprint')
            if item.get('vendor') and item['vendor'] != row['vendor']:
                row['previous_vendor'] = item['vendor']
            row['review_version'] = (row.get('document_version') if not row['ready'] and row.get('can_prepare_without_email') else None) or row['fingerprint']
            row['can_review_change'] = row['ready'] or row.get('can_prepare_without_email', False)
            state = 'changed_since_preparation'
            if 'Previously prepared PO changed; reconcile the handoff' not in row['needs_review']:
                row['needs_review'].append('Previously prepared PO changed; reconcile the handoff')
            row['ready'] = False
        row['handoff_status'] = state or 'not_prepared'
        row['prepared_at'] = item.get('prepared_at') if isinstance(item, dict) else None
    from app.services import pds_desktop_directory as directory
    directory.annotate_matches(request,rows,'suppliers')
    return {'purchase_orders': sorted(rows.values(), key=lambda r: r['number'], reverse=True),
            'ready_count': sum(r['ready'] and r['handoff_status'] == 'not_prepared' for r in rows.values()),
            'prepared_count': sum(r['handoff_status'] == 'prepared_for_review' for r in rows.values()),
            'connected_to_quickbooks': False, 'automatic_sync_enabled': False}


def prepared_entry(request, row):
    return dict(qb.prepared_entry(request, row['fingerprint']),
                **{key: row[key] for key in ('source_id', 'job_number', 'vendor', 'total')})


def prepare(request, number, fingerprint):
    qb._admin(request, mutation=True)
    number = str(number or '').upper()
    if not PO_RE.fullmatch(number) or not re.fullmatch('[a-f0-9]{64}', str(fingerprint or '')):
        raise HTTPException(422, 'Exact saved supplier PO and review fingerprint required')
    current = _rows(request).get(number)
    if current is None:
        raise HTTPException(404, 'Saved supplier PO not found')
    path = _path(request)
    with qb._lock(path):
        ledger = qb._load(path)
        existing = ledger['items'].get(number)
        if existing:
            if existing.get('fingerprint') != current['fingerprint']:
                raise HTTPException(409, 'Previously prepared PO changed; reconcile the existing handoff')
            return {'number': number, 'state': existing['state'], 'duplicate': True, 'pushed_to_quickbooks': False}
        if not current['ready']:
            raise HTTPException(409, '; '.join(current['needs_review']))
        if fingerprint != current['fingerprint']:
            raise HTTPException(409, 'PO changed since preview; refresh before preparing')
        ledger['items'][number] = prepared_entry(request, current)
        qb._save(path, ledger)
    return {'number': number, 'state': 'prepared_for_review', 'duplicate': False, 'pushed_to_quickbooks': False}


def export_review_csv(request):
    qb._admin(request)
    rows = _rows(request)
    ledger = qb._load(_path(request))['items']
    out = io.StringIO(newline='')
    writer = csv.writer(out)
    writer.writerow(['PDS Supplier PO', 'Supplier', 'PDS Job #', 'Customer', 'Date',
                     'Order Status', 'Line Count', 'Subtotal', 'Tax Amount', 'Shipping',
                     'PO Total', 'QuickBooks Handoff State', 'QuickBooks Vendor Mapping'])
    for number in sorted(ledger):
        item = ledger[number]
        row = rows.get(number)
        if not isinstance(item, dict) or row is None or item.get('fingerprint') != row['fingerprint']:
            continue
        writer.writerow([qb._excel_safe(row['number']), qb._excel_safe(row['vendor']),
                         qb._excel_safe(row['job_number']), qb._excel_safe(row['customer']),
                         qb._excel_safe(row['date']), qb._excel_safe(row['order_status']),
                         row['line_count'], row['subtotal'], row['tax'], row['shipping'], row['total'],
                         'Prepared for review (not synced)', 'Not connected'])
    return out.getvalue()
