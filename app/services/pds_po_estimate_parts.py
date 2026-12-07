"""Purchasable material lines from a PDS job's approved, itemized estimates."""
from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation

from app.services.pds_document_activity import _approved, _linked_job


def _amount(value, *, positive=False):
    try:
        amount = Decimal(str(value))
        if amount.is_finite() and (amount > 0 if positive else amount >= 0):
            return str(amount)
    except InvalidOperation:
        pass
    return None


def approved_parts(job, jobs, documents, approvals, catalog):
    estimates = [doc for doc in documents if doc.get('type') == 'estimate'
                 and (doc.get('platform') or 'pds') == 'pds']
    numbers = Counter(str(doc.get('number') or '').strip().upper() for doc in estimates)
    by_id, by_code = {}, defaultdict(list)
    for part in catalog:
        if part.get('catalog_archived'):
            continue
        if part.get('id'):
            by_id[str(part['id'])] = part
        code = str(part.get('part_number') or '').strip().casefold()
        if code:
            by_code[code].append(part)

    result = []
    for doc in estimates:
        if doc.get('job_id') and doc['job_id'] != job['id']:
            continue
        if not doc.get('job_id') and doc.get('job_number') != job.get('job_number'):
            continue
        number = str(doc.get('number') or '').strip().upper()
        if not number or numbers[number] != 1:
            continue
        linked = _linked_job(doc, jobs)
        if not linked or linked['id'] != job['id'] or not _approved('estimate', number, linked, approvals):
            continue
        lines = []
        for index, line in enumerate(doc.get('items') or []):
            if not isinstance(line, dict):
                continue
            kind = str(line.get('kind') or '').strip().lower()
            if kind not in ('part', 'material', 'materials', 'other', ''):
                continue
            code = str(line.get('code') or line.get('part_number') or '').strip()
            sku = code.casefold()
            if sku in {'labor', 'crew', 'trip', 'fuel', 'freight', 'shipping', 'tax', 'discount', 'subtotal', 'total'}:
                continue
            part_id = line.get('catalog_part_id')
            part = by_id.get(str(part_id)) if part_id else (
                by_code[sku][0] if len(by_code.get(sku, ())) == 1 else None)
            if (part and part.get('item_type') == 'service') or (not part and kind not in ('part', 'material', 'materials')):
                continue
            part = part or {}
            description = str(line.get('description') or part.get('description') or '').strip()
            if not code and not description:
                continue
            lines.append(dict(index=index, part_id=part.get('id') or '',
                              item=code or part.get('part_number') or '', description=description,
                              quantity=_amount(line.get('qty', line.get('quantity')), positive=True),
                              unit=str(line.get('unit') or ''), supplier_rate=_amount(part.get('supplier_rate')),
                              supplier_id=part.get('supplier_id') or '', supplier=part.get('supplier') or ''))
        if lines:
            result.append(dict(number=number, lines=lines))
    return sorted(result, key=lambda record: record['number'])
