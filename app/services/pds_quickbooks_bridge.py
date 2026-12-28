"""PDS QuickBooks invoice handoff -- read-only preview and explicit staging.

This is NOT a QuickBooks connector, invoice creation, or payment posting. It is
an edition-neutral, idempotent queue for a later QBO or Desktop adapter.
Resend-accepted invoices qualify, or an office admin can explicitly prepare
a verified invoice without email. This exception is local to the handoff.
No estimates, customer PO numbers, supplier POs, payments or stock are changed.
"""
from __future__ import annotations

import csv
import fcntl
import hashlib
import io
import json
import os
import re
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from app.services.pds_invoice_purpose import is_invoice_copy
from app.services.pds_roles import can_view_prices

INVOICE_RE = re.compile(r"JS\d{5,}\Z", re.I)
MONEY = Decimal('0.01')
MAX_INVOICES = 100


def _admin(request, *, mutation=False):
    # Every QuickBooks endpoint (including previews and CSV) is administrator only.
    if (not getattr(request.state, 'auth_user', None)
            or request.session.get('active_platform') != 'pds'
            or getattr(request.state, 'auth_role', '') != 'office_admin'
            or not can_view_prices(request)):
        raise HTTPException(403, 'PDS Office Admin access required')


def _settings_path(request):
    return Path(request.app.state.data_dir) / 'pds_quickbooks_settings.json'


def _mode(request):
    return mode_for_directory(Path(request.app.state.data_dir))


def mode_for_directory(directory):
    # The environment setting, if present, takes priority over the saved choice.
    value = os.getenv('PDS_QUICKBOOKS_EDITION', '').strip().lower()
    if value in ('online', 'desktop'):
        return value
    path = directory / 'pds_quickbooks_settings.json'
    if not path.exists():
        return 'not_selected'
    try:
        record = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise HTTPException(503, 'QuickBooks setup needs administrator review') from exc
    if not isinstance(record, dict) or record.get('edition') not in ('online', 'desktop', 'not_selected'):
        raise HTTPException(503, 'QuickBooks setup needs administrator review')
    return record['edition']


def select_edition(request, edition):
    _admin(request)
    if edition not in ('online', 'desktop', 'not_selected'):
        raise HTTPException(422, 'Select Online or Desktop')
    if os.getenv('PDS_QUICKBOOKS_EDITION', '').strip().lower() in ('online', 'desktop'):
        raise HTTPException(409, 'Edition is managed in Render settings')
    path = _settings_path(request)
    with _lock(path):
        _save(path, {'edition': edition, 'updated_at': datetime.now(timezone.utc).isoformat(),
                     'updated_by': str((request.state.auth_user or {}).get('id') or '')[:120]})
    return status(request)


def _ledger_path(request):
    return Path(request.app.state.data_dir) / 'pds_quickbooks_invoice_handoff.json'


@contextmanager
def _lock(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(str(path) + '.lock', 'a+b') as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def _load(path):
    if not path.exists():
        return {'version': 1, 'items': {}}
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise HTTPException(503, 'QuickBooks handoff ledger needs office review') from exc
    if not isinstance(value, dict) or value.get('version') != 1 or not isinstance(value.get('items'), dict):
        raise HTTPException(503, 'QuickBooks handoff ledger needs office review')
    return value


def _save(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix='.qb-handoff-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(payload, stream, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(name, 0o600)
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def _money(value):
    try:
        number = Decimal(str(value if value is not None else '0'))
        if not number.is_finite() or abs(number) > Decimal('10000000'):
            raise ValueError('Invalid amount')
        return number
    except (ValueError, InvalidOperation, TypeError) as exc:
        raise ValueError('Invalid amount') from exc


def _invoice_snapshots_sent(request):
    """Only Resend-accepted invoice actions. Never imply inbox delivery."""
    path = Path(request.app.state.data_dir) / 'moses_pds_document_delivery_actions.json'
    if not path.exists():
        return {}
    try:
        actions = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise HTTPException(503, 'Invoice delivery ledger unreadable') from exc
    if not isinstance(actions, list):
        raise HTTPException(503, 'Invoice delivery ledger invalid')
    snapshots = {}
    for row in actions:
        if not isinstance(row, dict) or row.get('state') != 'sent':
            continue
        snap = row.get('snapshot')
        if not isinstance(snap, dict) or snap.get('kind') != 'invoice' or is_invoice_copy(snap):
            continue
        number = str(snap.get('number') or '').upper()
        if INVOICE_RE.fullmatch(number):
            snapshots.setdefault(number, []).append(snap)
    return snapshots


def _row(request, doc, jobs, issued, *, reporting=False):
    number = str(doc.get('number') or '').upper()
    if not INVOICE_RE.fullmatch(number) or doc.get('type') != 'invoice':
        return None
    job_id = str(doc.get('job_id') or '').strip()
    job_number = str(doc.get('job_number') or '').strip()
    matches = [j for j in jobs if isinstance(j, dict) and (
        (job_id and str(j.get('id') or '') == job_id) or
        (not job_id and job_number and str(j.get('job_number') or '').casefold() == job_number.casefold()))]
    valid_job = (len(matches) == 1 and (not job_number or str(matches[0].get('job_number') or '').casefold() == job_number.casefold())
                 and str(matches[0].get('customer') or '').strip().casefold() == str(doc.get('customer') or '').strip().casefold())
    pdf_dir = request.app.state.documents_store.dir
    path = pdf_dir / (number + '.pdf')
    raw_pdf = b''
    if (not doc.get('_read_only_pdf_fallback') and str(doc.get('filename') or '') == path.name
            and path.is_file() and 5 < path.stat().st_size <= 10 * 1024 * 1024):
        raw_pdf = path.read_bytes()
    valid_pdf = raw_pdf.startswith(b'%PDF')
    pdf_hash = hashlib.sha256(raw_pdf).hexdigest() if valid_pdf else ''
    # Only the exact previously accepted PDF, not an older version of this
    # invoice number, can be queued for accounting. Check the linked job too.
    issued_exact = bool(valid_pdf and any(
        str(snap.get('source_pdf_sha256') or snap.get('pdf_sha256') or '') == pdf_hash
        and str(snap.get('job_id') or '') == job_id
        and str(snap.get('job_number') or '').casefold() == job_number.casefold()
        for snap in issued.get(number, ())))
    lines = doc.get('items') or []
    subtotal = Decimal('0')
    taxable = Decimal('0')
    error = ''
    try:
        if not isinstance(lines, list) or not lines:
            raise ValueError('No priced invoice items')
        if len(lines) > 150:
            raise ValueError('Too many invoice items')
        for item in lines:
            if not isinstance(item, dict):
                raise ValueError('Invalid invoice line')
            quantity, rate = _money(item.get('qty')), _money(item.get('rate'))
            if quantity <= 0 or rate < 0:
                raise ValueError('Invalid invoice quantity or price')
            amount = quantity * rate
            subtotal += amount
            if bool(item.get('taxable', True)):
                taxable += amount
        rate = _money(doc.get('tax_rate'))
        if not 0 <= rate <= 15:
            raise ValueError('Tax rate needs review')
        tax = (taxable * rate / 100).quantize(MONEY, rounding=ROUND_HALF_UP)
        total = subtotal.quantize(MONEY, rounding=ROUND_HALF_UP) + tax
        if total <= 0:
            raise ValueError('No positive invoice total')
    except (ValueError, InvalidOperation) as exc:
        error = str(exc)
        subtotal = tax = total = Decimal('0')
    reasons = []
    if not valid_job:
        reasons.append('Job/customer linkage needs review')
    if not valid_pdf:
        reasons.append('Saved PDF is missing or not verified')
    if not issued_exact:
        reasons.append('Current PDF not confirmed accepted by Resend')
    if error:
        reasons.append(error)
    payload = {'number': number, 'job_number': str(matches[0].get('job_number') or '') if valid_job else job_number,
               'customer': str(doc.get('customer') or ''), 'date': str(doc.get('date') or ''),
               'subtotal': f'{subtotal:.2f}', 'tax': f'{tax:.2f}', 'total': f'{total:.2f}',
               'terms': str(doc.get('terms') or ''), 'pdf_verified': valid_pdf,
               'resend_accepted': issued_exact, 'ready': not reasons, 'needs_review': reasons,
               'invoice_created_at': str(doc.get('created_at') or '')}
    if reporting:
        # Accounting reads the invoice calculation without opening a connector or handoff.
        fields = ('number', 'job_number', 'customer', 'date', 'subtotal', 'tax', 'total',
                  'pdf_verified', 'resend_accepted', 'needs_review')
        row = {key: payload[key] for key in fields}
        complete = not error and doc.get('tax_rate') not in (None, '') and all(
            item.get('rate') not in (None, '') and item.get('qty') not in (None, '') for item in lines)
        row['calculation_verified'] = complete
        if complete:
            taxable_sales = taxable.quantize(MONEY, rounding=ROUND_HALF_UP)
            row.update(taxable_sales=str(taxable_sales),
                       nontaxable_sales=str(subtotal.quantize(MONEY, rounding=ROUND_HALF_UP) - taxable_sales),
                       tax_rate=str(rate))
        elif not error:
            row['needs_review'].append('Check the saved invoice rates and tax rate')
        return row
    # Description, line item, customer or payment-term changes must invalidate
    # a prepared handoff even if the numeric total happens to be unchanged.
    payload['source_sha256'] = hashlib.sha256(
        json.dumps(doc, sort_keys=True, default=str).encode('utf-8')).hexdigest()
    fingerprint = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    payload['fingerprint'] = fingerprint
    # A saved invoice owns its payer. Older invoices can inherit the verified job's selection.
    payload['customer_id'] = doc.get('customer_id') or (matches[0].get('customer_id') if valid_job else '') or ''
    # A manual review must bind the exact PDF as well as the saved line items.
    # Keep the existing fingerprint for previously prepared emailed invoices.
    payload['document_version'] = hashlib.sha256(
        (pdf_hash + payload['source_sha256']).encode('ascii')).hexdigest()
    payload['can_prepare_without_email'] = bool(
        not issued_exact and valid_pdf and valid_job and not error
        and str(doc.get('customer') or '').strip() and doc.get('tax_rate') not in (None, '')
        and all(line.get('rate') not in (None, '') for line in lines))
    payload['desktop_references'] = desktop_references(matches[0] if valid_job else {}, doc, invoice=True, request=request)
    payload['filename'] = doc.get('filename', '')
    payload['displayed_at'] = doc.get('updated_at') or doc.get('created_at') or ''
    return payload


def _rows(request, *, reporting=False, handoffs=None):
    docs = request.app.state.documents_store.list_documents()
    jobs = request.app.state.calendar_store.list_jobs()
    if not isinstance(docs, list) or not isinstance(jobs, list):
        raise HTTPException(503, 'PDS document or job store unavailable')
    issued = _invoice_snapshots_sent(request)
    rows = [_row(request, d, jobs, issued, reporting=reporting) for d in docs if isinstance(d, dict)]
    numbers = [r['number'] for r in rows if r is not None]
    if len(numbers) != len(set(numbers)):
        raise HTTPException(409, 'Duplicate PDS invoice numbers require office reconciliation')
    result = {r['number']: r for r in rows if r is not None}
    if not reporting:
        if handoffs is None:
            handoffs = _load(_ledger_path(request))['items']
        for number, row in result.items():
            entry = handoffs.get(number) or {}
            if (isinstance(entry, dict) and entry.get('basis') == 'office_review_without_email'
                    and entry.get('fingerprint') == row['document_version']
                    and (row['can_prepare_without_email'] or row['ready'])):
                row.update(ready=True, needs_review=[], can_prepare_without_email=False,
                           prepared_without_email=True, fingerprint=row['document_version'])
    return result


def status(request):
    _admin(request)
    p = _ledger_path(request)
    ledger = _load(p)
    result = {'edition': _mode(request), 'connected_to_quickbooks': False,
            'automatic_sync_enabled': False, 'invoices_only': True,
            'prepared_count': len(ledger['items']),
            'payments_modified': False, 'inventory_modified': False,
            'note': 'Invoice handoff prepared locally. Live QuickBooks sync requires the correct Online or Desktop adapter and one-time account authorization.'}
    if result['edition'] == 'desktop':
        from app.services import pds_qbwc
        desktop = pds_qbwc.status(request)
        result.update(desktop=desktop, connected_to_quickbooks=bool(desktop['verified_at']),
                      note='Desktop can verify the company, read name lists and match existing invoice and purchase order numbers.')
    return result


def preview(request):
    _admin(request)
    ledger = _load(_ledger_path(request))['items']
    rows = _rows(request, handoffs=ledger)
    from app.services import pds_desktop_numbers as desktop
    refs = desktop.scoped_refs(request)
    for number, row in rows.items():
        item = ledger.get(number)
        state = (item.get('state') if isinstance(item, dict) else 'not_prepared')
        if isinstance(item, dict) and item.get('fingerprint') != row['fingerprint']:
            row['previous_version'] = item.get('fingerprint')
            row['review_version'] = (row.get('document_version') if not row['ready'] and row.get('can_prepare_without_email') else None) or row['fingerprint']
            row['can_review_change'] = row['ready'] or row.get('can_prepare_without_email', False)
            state = 'changed_since_preparation'
            row['ready'] = False
            row['needs_review'].append('Previously prepared invoice changed; reconcile the handoff')
        row['handoff_status'] = state
        link = refs.get('invoice:'+number)
        if link:
            row['quickbooks_number'] = link['quickbooks_number']
        row['prepared_at'] = (item.get('prepared_at') if isinstance(item, dict) else None)
    from app.services import pds_desktop_directory as directory
    directory.annotate_matches(request,rows,'customers')
    return {'invoices': sorted(rows.values(), key=lambda r:r['number'], reverse=True),
            'ready_count': sum(bool(r['ready']) for r in rows.values()), 'edition': _mode(request)}


def prepared_entry(request, fingerprint):
    actor = getattr(request.state, 'auth_user', {}) or {}
    return {'state': 'prepared_for_review', 'fingerprint': fingerprint,
            'prepared_at': datetime.now(timezone.utc).isoformat(), 'prepared_by': str(actor.get('id') or '')[:120]}


def desktop_references(job, source, *, invoice, request=None):
    job = job or {}
    customer_po = str(job.get('po_number') or job.get('po_no') or (source.get('po_number') if invoice and 'po_number' not in job and 'po_no' not in job else '') or '').strip()
    if re.fullmatch(r'PO-\d{5,}', customer_po, re.I) and customer_po != job.get('customer_po_confirmed'):
        verified = False
        if request and job.get('customer_po_confirmed') is True and job.get('customer_po_cases'):
            # Older approved tickets stored a boolean. Verify the exact number against their original approval.
            import sqlite3
            from contextlib import closing
            path = Path(request.app.state.data_dir) / 'moses_intake.sqlite3'
            if path.is_file():
                with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)) as db:
                    for case in job['customer_po_cases']:
                        row = db.execute("SELECT data FROM cases WHERE id=?", (case,)).fetchone()
                        record = json.loads(row[0]) if row else {}
                        if record.get('state')=='Approved' and record.get('job_id')==job.get('id') and record.get('po_number')==customer_po:
                            verified = True
                            break
        if not verified:
            customer_po = ''
    return {'job': str(job.get('job_number') or ''), 'customer_po': customer_po,
            'customer_work_order': str(job.get('customer_work_order') or ''),
            'service_customer': str(job.get('customer') or ''),
            'source_estimate': str(source.get('source_estimate_number') or source.get('external_estimate_number') or ''),
            'ticket_estimate': str(job.get('sent_quote_number') or job.get('estimate_number') or ''),
            'local_customer': str((source.get('customer_id') if invoice else '') or job.get('customer_id') or '')}


def prepare(request, number, fingerprint, *, without_email=False):
    _admin(request, mutation=True)
    if not INVOICE_RE.fullmatch(number or '') or len(fingerprint or '') != 64:
        raise HTTPException(422, 'Exact saved invoice and review fingerprint required')
    path = _ledger_path(request)
    with _lock(path):
        ledger = _load(path)
        current = _rows(request, handoffs=ledger['items']).get(number.upper())
        if not current:
            raise HTTPException(404, 'Saved PDS invoice not found')
        manual = without_email and current['can_prepare_without_email']
        if not current['ready'] and not manual:
            raise HTTPException(409, '; '.join(current['needs_review']))
        expected = current['document_version'] if manual else current['fingerprint']
        if expected != fingerprint:
            raise HTTPException(409, 'Invoice changed since preview; refresh before preparing')
        existing = ledger['items'].get(current['number'])
        if existing:
            if existing.get('fingerprint') != fingerprint:
                raise HTTPException(409, 'Previously prepared invoice changed; reconcile the existing handoff')
            return {'number': current['number'], 'state': existing['state'], 'duplicate': True,
                    'pushed_to_quickbooks': False}
        ledger['items'][current['number']] = prepared_entry(request, fingerprint)
        if manual:
            ledger['items'][current['number']]['basis'] = 'office_review_without_email'
        _save(path, ledger)
    return {'number': current['number'], 'state': 'prepared_for_review', 'duplicate': False,
            'pushed_to_quickbooks': False}


def _excel_safe(value):
    s = str(value or '')
    # No cell from a customer or imported document can be evaluated as a formula.
    return "'" + s if s.startswith(('=', '+', '-', '@', '\t', '\r')) else s


def export_review_csv(request):
    _admin(request)
    ledger = _load(_ledger_path(request))['items']
    rows = _rows(request, handoffs=ledger)
    out = io.StringIO(newline='')
    writer = csv.writer(out)
    writer.writerow(['PDS Invoice', 'Customer', 'Job #', 'Date', 'Subtotal', 'Tax',
                     'Total', 'Terms', 'QuickBooks Handoff State'])
    for number in sorted(ledger):
        item = ledger[number]
        row = rows.get(number)
        if not row or not isinstance(item, dict) or item.get('fingerprint') != row['fingerprint']:
            continue
        writer.writerow([_excel_safe(row['number']), _excel_safe(row['customer']),
                         _excel_safe(row['job_number']), _excel_safe(row['date']),
                         row['subtotal'], row['tax'], row['total'],
                         _excel_safe(row['terms']), item.get('state', '')])
    return out.getvalue()


def accounting_invoice_register(request):
    return sorted(_rows(request, reporting=True).values(), key=lambda row: row['number'], reverse=True)


def handoff_counts(request):
    """Read the same eligible invoice and PO rows shown in the QuickBooks Hub."""
    from app.services import pds_quickbooks_purchase_orders as po
    invoices = preview(request)["invoices"]
    orders = po.preview(request)["purchase_orders"]
    return {
        "invoices": sum(bool(r.get("ready")) and r.get("handoff_status") != "prepared_for_review" for r in invoices),
        "purchase_orders": sum(bool(r.get("ready")) and r.get("handoff_status") == "not_prepared" for r in orders),
    }


def job_flow_queue(request):
    """Current PDS handoffs and the connector's company-scoped posting receipts."""
    from app.services import pds_qbwc, pds_quickbooks_purchase_orders
    invoices = preview(request)
    orders = pds_quickbooks_purchase_orders.preview(request)
    desktop = pds_qbwc.status(request) if invoices["edition"] == "desktop" else {}
    receipts = desktop.get("postings", {}) if not desktop.get("setup_issue") else {}
    checks = desktop.get("number_checks", {}) if not desktop.get("setup_issue") else {}
    rows = []
    for kind, records in (("invoice", invoices["invoices"]), ("po", orders["purchase_orders"])):
        for doc in records:
            number = doc["number"]
            key = ("supplier_po" if kind == "po" else kind) + ":" + number
            post = receipts.get(key, {})
            check = checks.get(key, {})
            reason = list(doc.get("needs_review") or [])
            if doc.get("quickbooks_number") or post.get("state") == "created":
                continue
            if post.get("state") in {"issued", "queued"}:
                phase = "With Web Connector"
            elif post.get("state") in {"uncertain", "blocked"} or check.get("state") in {"review", "matched", "queued"}:
                phase = "Check posting activity"
                if post.get("message"):
                    reason.append(post["message"])
            elif not doc.get("ready"):
                phase = "Needs document review"
            elif not doc.get("matched_account") and invoices["edition"] == "desktop":
                phase = "Needs customer match" if kind == "invoice" else "Needs vendor match"
            elif doc.get("handoff_status") == "prepared_for_review":
                phase = "Review items and queue"
            else:
                phase = "Ready for handoff"
            rows.append(dict(kind=kind, number=number, party=doc.get("vendor" if kind=="po" else "customer") or "",
                             job_number=doc.get("job_number", ""), phase=phase, reasons=reason))
    return {"items": rows, "count": len(rows)}
