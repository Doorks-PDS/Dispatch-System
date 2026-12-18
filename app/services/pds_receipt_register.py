"""Link exact supplier paperwork and allocate the paid amount once for audit."""
import hashlib
import json
from fastapi import HTTPException
from app.services import pds_receipt_lines as expenses


def read_rows(path):
    """A damaged register must never look empty to the next writer or report."""
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as exc:
        raise HTTPException(409, "Accounting register could not be read. Check the saved data before continuing.") from exc
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise HTTPException(409, "Unexpected accounting register format. Check the saved data before continuing.")
    return rows


def fingerprint(record, data):
    fields = {k:v for k,v in record.items() if k not in {"id","stored_file","created_at"}}
    return hashlib.sha256(json.dumps(fields, sort_keys=True).encode() + b"\0" + data).hexdigest()


def link_order(request, item, *, background=False):
    from app.routers import pds_purchase_orders as orders
    from app.services import pds_operations_settings, pds_quickbooks_purchase_orders
    ref = (item.get("po_number") or "").strip().casefold()
    tracking=str(item.get("tracking_number") or "").strip().upper() if item.get("document_type")=="Packing Slip" else ""
    if not (ref or tracking) or (not background and getattr(request,"session",{}).get("active_platform") != "pds"):
        return
    rules = pds_operations_settings.read(request)["rules"]
    match_po = bool(ref and rules["link_receipt_po"])
    match_tracking = bool(tracking and rules["link_slip_tracking"])
    if not (match_po or match_tracking):
        return
    path, _ = orders._paths(request, create=False)
    available = [po for po in orders._read(path, []) if po.get("id") and po.get("po_number")
                 and not po.get("deleted_at") and str(po.get("status","")).strip().casefold()
                 not in {"archived","cancelled","canceled","rejected","draft","void","voided","deleted"}]
    parcel_orders = [po for po in available if tracking and tracking in {
        str(n).strip().upper() for n in [po.get("tracking_number") or "",*(po.get("shipment_notices") or {})]}]
    matches = [po for po in available if str(po.get("po_number","")).strip().casefold()==ref] if match_po else parcel_orders
    if ref and parcel_orders and not any(po in matches for po in parcel_orders):
        return
    if len(matches)!=1:
        return
    order=matches[0]
    from app.services.statement_review import merchant
    supplier = order.get('vendor') or order.get('supplier')
    if supplier and item.get('vendor') and merchant(supplier) != merchant(item['vendor']):
        return
    if ref and str(order.get("po_number") or "").strip().casefold()!=ref:
        return
    calendar=getattr(request.app.state,"calendar_store",None)
    job=pds_quickbooks_purchase_orders._job(order,calendar.list_jobs()) if calendar else None
    if job and any(item.get(k) and str(item[k]).strip().casefold()!=str(job.get(k,"")).strip().casefold() for k in ("job_number","customer")):
        return
    if (order.get("job_id") or order.get("work_order") or order.get("work_order_number")) and not job:
        return
    item.update(po_id=order["id"],po_number=order["po_number"])
    if job:
        item["job_id"]=job["id"]
        if background or getattr(request.state,"auth_role","") in ("office","office_admin") or item.get("job_number"):
            item.update(job_number=job.get("job_number",""),customer=job.get("customer",""))


def allocations(item):
    if item.get("deleted_at") or item.get("document_type","Receipt")!="Receipt":
        return
    total=expenses.cents(item.get("amount") or 0)
    lines=item.get("expense_lines") or []
    for line in lines:
        cents=expenses.cents(line["amount"])
        total-=cents
        yield line["description"],line.get("category") or item.get("category","Other"),cents
    if total or not lines:
        yield ("Unallocated balance" if lines else "Receipt total"),item.get("category") or "Other",total


def csv_text(value):
    text=str(value or "")
    return "'"+text if text.lstrip().startswith(("=","+","-","@")) or text.startswith(("\r","\n","\t")) else text


def infer_order(request, item, text):
    """Use printed PO evidence or an exact job, merchant and amount together."""
    import re
    from app.routers import pds_purchase_orders as orders
    from app.services import pds_supplier_notices as notices, pds_shipment_inbox as inbox
    from app.services import pds_operations_settings, pds_quickbooks_purchase_orders as qb, statement_review
    if item.get('po_id') or not pds_operations_settings.read(request)['rules']['link_receipt_po']:
        return
    if re.search(r"(?i)\b(?:wrong|cancelled|dispute|ignore|personal|do not|don.t|instead|refund|credit memo|reversed)\b",text):
        return
    vendor=str(item.get('vendor') or '').strip().casefold()
    if not vendor:
        return
    available=orders._read(orders._paths(request,create=False)[0],[])
    candidates=[o for o in available if notices.billable_order(o) and not o.get('deleted_at') and
                str(o.get('vendor') or o.get('supplier') or '').strip().casefold()==vendor]
    numbers=set(notices.PO.findall(text))
    if item.get('po_number'):
        numbers.add(notices.reference(item['po_number']))
    jobs=set(re.findall(r'(?i)\b(?:job|work order)\s*(?:number|no\.|#|:)?\s*(\d{4}-\d+)\b',text))
    if item.get('job_number'):
        jobs.add(str(item['job_number']).strip())
    if len(numbers)>1 or len(jobs)>1 or re.search(r'(?i)\b(?:multiple|split|several) (?:orders|jobs|POs)\b',text):
        return
    if numbers:
        number=next(iter(numbers))
        local=[o for o in available if notices.reference(o.get('po_number'))==number]
        match=inbox.find(request,available,dict(subject=text,body='',kind='Supplier bill',
                      po_number=item.get('po_number') or number)) if getattr(request,'state',None) else None
        if match:
            if match.status!='linked' or match.external or local:
                return
            local=[match.order]
        if len(local)!=1 or local[0] not in candidates:
            return
        candidates=local
    elif not jobs or not statement_review.cents(item.get('amount')) or re.search(r'(?i)\b(?:PO|purchase order)\b',text):
        return
    else:
        candidates=[o for o in candidates if statement_review.cents(o.get('total'))==statement_review.cents(item['amount'])]
    calendar=getattr(request.app.state,'calendar_store',None)
    if jobs:
        if not calendar:
            return
        job_list=calendar.list_jobs()
        candidates=[o for o in candidates if (qb._job(o,job_list) or {}).get('job_number') in jobs]
    if len(candidates)!=1:
        return
    order=candidates[0]
    if item.get('job_id') and item['job_id']!=order.get('job_id'):
        return
    result=dict(item,po_number=order['po_number'])
    link_order(request,result,background=True)
    if result.get('po_id')==order['id']:
        item.update(result,order_match='Printed PO and supplier' if numbers else 'Job, supplier and total')
