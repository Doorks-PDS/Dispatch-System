"""PDS purchase sources. Standalone search can also show non-itemized saved estimates."""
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


def approved_parts(job, jobs, documents, approvals, catalog, *, include_sales=False, all_jobs=False, browse=False):
    browse = browse and all_jobs and not job and include_sales
    target = job or {}
    job_map = {j.get("id"): j for j in jobs}
    def same_customer(doc):
        if not target:
            return True
        cid, other = target.get("customer_id"), doc.get("customer_id")
        if cid and other and cid != other:
            return False
        return bool(target.get("customer") and str(target["customer"]).strip().casefold() == str(doc.get("customer") or "").strip().casefold())
    estimates = [doc for doc in documents if doc.get('type') == 'estimate'
                 and (doc.get('platform') or 'pds') == 'pds'
                 and not doc.get('deleted_at') and not doc.get('deleted')]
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
    seen = set()
    for doc in estimates:
        number = str(doc.get('number') or '').strip().upper()
        if not number or number in seen:
            continue
        seen.add(number)
        if numbers[number] != 1:
            if browse:
                result.append(dict(number=number,lines=[],source="sales",customer="",address="",approved=False,
                                   blocked="Duplicate number. Check Saved Estimates first."))
            continue
        linked = _linked_job(doc, jobs) if doc.get('job_id') or doc.get('job_number') else None
        same_job = bool(linked and linked['id'] == target.get('id') and same_customer(doc))
        sales = not (doc.get('job_id') or doc.get('job_number')) or (linked and
            job_map[linked['id']].get('kind') == 'sales_lead')
        job_source = same_job or bool(all_jobs and not target and linked and not sales)
        if not browse and not job_source and not (include_sales and sales and same_customer(doc)):
            continue
        approved = _approved('estimate', number, linked, approvals)
        if not browse and not approved and (not include_sales or 'approved' in approvals.get('estimate:'+number, {})):
            continue
        blocked = ''
        if browse:
            if doc.get('_read_only_pdf_fallback'):
                blocked = 'PDF only. Enter the parts from the original estimate.'
            elif not (linked or sales):
                blocked = 'Job or customer link needs review.'
            elif not str(doc.get('customer') or '').strip():
                blocked = 'Missing customer. Check Saved Estimates first.'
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
        if browse and not lines and not blocked:
            blocked = 'No itemized parts. Add materials from the catalog.'
        if lines or browse:
            result.append(dict(number=number, lines=[] if blocked else lines, source="job" if job_source else "sales",
                               job_id=(linked or {}).get("id", ""), job_number=(linked or {}).get("job_number", ""),
                               address=(linked or {}).get("address") or doc.get("service_address") or doc.get("job_address") or doc.get("address") or "",
                               customer=doc.get("customer") or "", approved=approved))
            if browse:
                result[-1].update(blocked=blocked,reference=doc.get('reference') or '',
                                  customer_po=doc.get('po_number') or '',date=doc.get('date') or '')
    if browse:
        return sorted(result,key=lambda r:(bool(r.get('blocked')),not r['approved']))
    return sorted(result, key=lambda r: (r['source'] != 'job', not r['approved'], r['number']))
