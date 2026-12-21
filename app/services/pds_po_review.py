"""Order details and stale-selection checks for office-reviewed incoming mail."""
from collections import Counter
import hashlib
import json

from fastapi import HTTPException

INVALID = {'cancelled','canceled','archived','deleted','voided','void','rejected','closed','manually closed'}
FIELDS = ('id','po_number','vendor','supplier','supplier_id','vendor_id','work_order','work_order_number',
          'customer','date','po_date','description','job_id','ship_to','service_address','status','received_status',
          'line_items','lines','total','tracking_number','shipment_notices','sro_number','txn','reference',
          'notes','memo','vendor_order_number')


def _key(value):
    return str(value or '').strip().casefold()


def _source(order):
    return {k:order[k] for k in FIELDS if order.get(k) is not None}


def _version(order):
    values = [_source(order), _source(order.get('desktop_order') or {}), order.get('quickbooks_number'),
              order.get('shipping_updates') or [], order.get('desktop_order_missing'), order.get('quickbooks_returned_number')]
    return hashlib.sha256(json.dumps(values,sort_keys=True,default=str).encode()).hexdigest()


def _hold(order):
    if not order.get('id') or not order.get('po_number'):
        return 'Missing PO reference'
    if order.get('desktop_order_missing'):
        return 'Missing in QuickBooks'
    for item in (order,order.get('desktop_order') or {}):
        if _key(item.get('status')) in INVALID or item.get('deleted') or item.get('deleted_at'):
            return 'Inactive order'
        if item.get('platform') and item['platform']!='pds':
            return 'Unavailable'
    return ''


def annotate(request,orders):
    """Only on the PDS Accounting guard path. Keep view-only fields out of order storage."""
    calendar=getattr(request.app.state,'calendar_store',None)
    jobs={job['id']:job for job in calendar.list_jobs() if job.get('id')} if calendar else {}
    counts=Counter(order.get('id') for order in orders)
    for order in orders:
        job=jobs.get(order.get('job_id')) or {}
        order['link_review']=dict(
            version=_version(order), job_number=job.get('job_number') or '',
            customer=job.get('customer') or '', site=job.get('address') or '',
            blocked='Duplicate record' if counts[order.get('id')]!=1 else _hold(order))


def _check_tracking(orders, ident, tracking):
    def code(value):
        return ''.join(c for c in _key(value) if c.isalnum())
    wanted=code(tracking)
    if not wanted:
        return
    for other in orders:
        if other.get('id')==ident:
            continue
        markers = [other.get('tracking_number'), *(other.get('shipment_notices') or {}),
                   *(row.get('tracking') for row in other.get('shipping_updates') or [])]
        if any(code(value)==wanted for value in markers):
            raise HTTPException(409, 'This tracking number is already on another PO. Check the original shipment.')


def selected(orders, ident, version, tracking=''):
    found=[order for order in orders if order.get('id')==ident]
    if len(found)!=1 or _hold(found[0]):
        raise HTTPException(409, 'Choose a current purchase order.')
    if version and _version(found[0])!=version:
        raise HTTPException(409, 'The purchase order changed. Reopen this email and check the latest details.')
    _check_tracking(orders,ident,tracking)
    return found[0]


def locked_selection(orders, reviewed, tracking):
    order=selected(orders,reviewed['id'],'',tracking)
    if _source(order)!=_source(reviewed):
        raise HTTPException(409,'The purchase order changed. Review the latest details.')
    return order
