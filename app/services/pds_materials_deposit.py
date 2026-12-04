"""Issue the materials portion of a saved PDS estimate exactly once."""
from datetime import datetime
from decimal import Decimal
import hashlib
import json
import math
import re
from zoneinfo import ZoneInfo

from fastapi import HTTPException

from app.services.documents_store import document_amounts
from app.services.file_transaction import file_transaction
from app.services.job_history import editor_fields


def eligible(terms):
    return bool(re.fullmatch(r'100\s*%\s*materials?\s+deposit(?:\s*/\s*remainder upon complet(?:e|ion))?', str(terms or '').strip(), re.I))


def material(line):
    code = str(line.get('code', '')).strip().upper()
    kind = str(line.get('kind', '')).strip().lower()
    if code in ('LABOR', 'CREW', 'TRIP', 'FUEL') or kind in ('labor', 'trip', 'fuel'):
        return False
    return code in ('FREIGHT', 'SHIPPING') or kind in ('part', 'material', 'materials', 'freight')


def totals(lines, rate):
    normalized = []
    for line in lines:
        try:
            qty, price = float(line['qty']), float(line['rate'])
            if not all(math.isfinite(v) and v >= 0 for v in (qty, price, rate)) or not isinstance(line.get('taxable', True), bool):
                raise ValueError()
        except (ValueError, TypeError, KeyError):
            raise HTTPException(409, 'Review quantities, rates and tax on the estimate first.')
        normalized.append(dict(total=qty * price, taxable=line.get('taxable', True)))
    subtotal, _, tax, total = document_amounts(normalized, rate)
    return dict(subtotal=f'{subtotal:.2f}', tax=f'{tax:.2f}', total=f'{total:.2f}')


def linked(store, number):
    return [doc for doc in store.list_indexed_documents() if doc.get('source_estimate_number') == number]


def draft(request, number, reviewed=None):
    if request.session.get('active_platform', 'pds') != 'pds' or not re.fullmatch(r'RE\d+', number):
        raise HTTPException(404, 'PDS estimate not found.')
    store = request.app.state.documents_store
    with file_transaction(store.index_path):
        src = store.get_document(number + '.pdf') or {}
        if src.get('type') != 'estimate' or not eligible(src.get('terms')):
            raise HTTPException(409, 'Choose an estimate with 100% material deposit terms.')
        invoices = linked(store, number)
        existing = next((d for d in invoices if d.get('invoice_purpose') == 'materials_deposit'), None)
        if existing:
            return dict(saved_number=existing['number'])
        if invoices:
            raise HTTPException(409, 'An invoice already uses this estimate. Review it before billing materials.')
        if src.get('job_id'):
            job = request.app.state.calendar_store.get_job(src['job_id'])
            if not job or (src.get('job_number') and job.get('job_number') != src['job_number']):
                raise HTTPException(409, 'Review the linked job before invoicing.')
        lines = [line for line in src['items'] if material(line)]
        amounts = totals(lines, float(src.get('tax_rate') or 0))
        if Decimal(amounts['total']) <= 0:
            raise HTTPException(409, 'This estimate has no priced materials or freight.')
        signature = hashlib.sha256(json.dumps(src, sort_keys=True).encode()).hexdigest()
        labels = [f"{line['qty']} × {line.get('description') or line.get('code')}" for line in lines]
        work = (f'Invoice Includes - Materials deposit for estimate {number}\n\n'
                + 'This deposit covers the following charges:\n' + '\n'.join(labels)
                + '\n\nUpon receipt of payment, we will order materials and coordinate scheduling.')
        if reviewed is None:
            return dict(work=work, items=lines, digest=signature, **amounts)
        if reviewed != signature:
            raise HTTPException(409, 'The estimate changed. Reopen the deposit preview.')
        fields = ('job_id', 'job_number', 'customer', 'customer_id', 'address', 'service_address',
                  'ship_to', 'po_number', 'tax_rate', 'tax_exemption')
        payload = {key: src.get(key) for key in fields}
        doc = store.create_pdf('invoice', dict(payload, items=lines, work=work, terms='Due on receipt',
            completed_by=editor_fields(request).get('last_modified_by_name', ''),
            date=datetime.now(ZoneInfo('America/Los_Angeles')).date().isoformat(),
            source_estimate_number=number, invoice_purpose='materials_deposit'),
            command_id='materials-deposit:' + number)
        return dict(saved_number=doc['number'])


def apply_payment(request, record, row):
    from app.services import pds_desktop_numbers as numbers
    from app.services.pds_desktop_masters import confirmed_ref
    if Decimal(row['balance']) != 0 or not row['payments']:
        return
    doc = request.app.state.documents_store.get_document(row['number'] + '.pdf') or {}
    if doc.get('invoice_purpose') != 'materials_deposit' or not doc.get('job_id'):
        return
    ref = confirmed_ref(request, record, row['number'])
    if (ref['quickbooks_record_id'] != row['txn'] or ref.get('source_hash') != numbers.source_hash('invoice', doc)
            or doc.get('customer_id') != row['customer']):
        return
    amount = Decimal(totals(doc['items'], doc['tax_rate'])['total'])
    if amount > 0 and sum(Decimal(p['amount']) for p in row['payments']) >= amount:
        request.app.state.calendar_store.deposit_event(doc['job_id'], doc['job_number'], doc['number'], paid=True)
