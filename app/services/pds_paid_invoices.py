"""Office view of fully paid invoices verified by the current Desktop connection."""
from decimal import Decimal, InvalidOperation

from app.services import pds_desktop_directory as directory
from app.services import pds_desktop_masters as masters
from app.services import pds_desktop_numbers as numbers
from app.services import pds_desktop_references as references
from app.services import pds_quickbooks_numbering as numbering


def settled_amount(ret, balance, payments):
    if Decimal(balance) != 0 or not payments:
        return None
    try:
        total = Decimal(ret.findtext('Subtotal')) + Decimal(ret.findtext('SalesTaxTotal') or '0')
        received = sum(Decimal(p['amount']) for p in payments)
        if total.is_finite() and total > 0 and received == total:
            return masters.money(total)
    except (TypeError, InvalidOperation, ValueError):
        return None


def paid_records(request, job_ids=None):
    record = references.profile(request)
    if not record:
        return []
    candidates = [row for row in record.get('portal_invoices', {}).values()
                  if row.get('settled_amount') and row.get('balance') == '0.00'
                  and row.get('payments') and row.get('as_of') and not row.get('error')]
    if not candidates or not directory.database(request).exists():
        return []
    scope = directory.company_scope(record)
    refs = numbering._references(request)
    docs = {d['number']:d for d in request.app.state.documents_store.list_indexed_documents()
            if d.get('type') == 'invoice' and (job_ids is None or d.get('job_id') in job_ids)}
    results = []
    with directory.connection(request) as db:
        for row in candidates:
            number = row['number']
            doc = docs.get(number)
            ref = refs.get('invoice:'+number, {})
            if not doc or row['scope'] != scope or ref.get('quickbooks_company_id') != scope:
                continue
            if (row['reference'] != ref.get('quickbooks_number') or row['txn'] != ref.get('quickbooks_record_id')
                    or doc.get('customer_id') != row['customer'] or numbers.source_hash('invoice',doc) != ref.get('source_hash')
                    or directory.link_row(db,scope,'customers',row['customer']) != row['party']):
                continue
            results.append(dict(local=number, number=row['reference'], customer=doc.get('customer',''),
                job_id=doc.get('job_id',''), job_number=doc.get('job_number',''), amount=row['settled_amount'],
                paid_date=max(p['date'] for p in row['payments']), as_of=row['as_of']))
    return sorted(results, key=lambda r:(r['paid_date'], r['local']), reverse=True)
