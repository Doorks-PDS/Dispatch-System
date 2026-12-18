"""Workspace-isolated manual AP/AR ledger. No external payment processing.
All payment records are manual/unverified; no bank settlement claims.
"""
from __future__ import annotations
import json, os, uuid, re, shutil, tempfile
from fastapi.responses import FileResponse
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from threading import RLock
from app.services.pds_roles import can_view_prices
from fastapi import APIRouter, HTTPException, Request, File, Form, UploadFile
from pydantic import BaseModel
from app.services.pds_supplier_archive import write_guard, validate_references

router = APIRouter(prefix='/accounting-ledger', tags=['accounting-ledger'])
LOCK = RLock()
PLATFORMS = {'pds', 'doorks', 'sdc'}
KINDS = {'bills', 'payments'}
class Payload(BaseModel):
    data: dict

def guard(request: Request, platform: str):
    if platform not in PLATFORMS: raise HTTPException(404, 'Unknown workspace')
    if not getattr(request.state, 'auth_user', None): raise HTTPException(401, 'Login required')
    if getattr(request.state, 'auth_role', None) != 'office_admin': raise HTTPException(403, 'Office Admin required')
    if request.session.get('active_platform', 'pds') != platform: raise HTTPException(403, 'Switch workspace first')
    # Reuse the existing PDS Accounting Hub PIN session; never create a second PIN.
    # Locking accounting in /accounting/lock immediately revokes access here too.
    if platform == 'pds':
        if not can_view_prices(request): raise HTTPException(403, 'PDS accounting access required')
        user = getattr(request.state, 'auth_user', None) or {}
        uid = str(user.get('id') or '') if isinstance(user, dict) else ''
        if not uid or request.session.get('accounting_pin_user') != uid:
            raise HTTPException(403, 'PDS accounting PIN required')

def path(request, platform, kind):
    base = Path(request.app.state.data_dir) / 'accounting_ledger' / platform
    base.mkdir(parents=True, exist_ok=True)
    return base / (kind + '.json')

def load(p):
    if not p.exists(): return []
    data=json.loads(p.read_text(encoding='utf-8'))
    if not isinstance(data,list): raise HTTPException(500,'Invalid ledger store')
    return data

def write(p, data):
    tmp=p.with_suffix('.tmp')
    with tmp.open('w',encoding='utf-8') as f:
        json.dump(data,f,indent=2);f.flush();os.fsync(f.fileno())
    os.replace(tmp,p)

def money(value, field):
    try: n=Decimal(str(value))
    except (InvalidOperation,ValueError): raise HTTPException(422,f'Invalid {field}')
    if not n.is_finite() or n<0 or n.as_tuple().exponent < -2: raise HTTPException(422,f'Invalid {field}')
    return n

def payment_reference(data):
    """The manual form and imported evidence have different names for the same field."""
    return str(data.get("payment_reference") or data.get("confirmation") or "").strip().casefold()


def normalize(kind,data):
    data=dict(data)
    fields = ("supplier", "bill_number", "po_number", "po_id") if kind == "bills" else (
        "party", "reference_id", "payment_reference", "confirmation")
    for key in fields:
        if key in data:
            data[key] = str(data[key] or "").strip()
    if kind=='bills':
        if not str(data.get('supplier','')).strip(): raise HTTPException(422,'Supplier required')
        if not str(data.get('bill_number','')).strip(): raise HTTPException(422,'Bill number required')
        data['amount']=str(money(data.get('amount',0),'bill amount'))
        if data.get('freight'):
            data['freight']=str(money(data['freight'],'freight'))
        data['status']=str(data.get('status') or 'Open')
        if data['status'] not in ('Open','On Hold','Voided'):raise HTTPException(422,'Invalid bill status')
    else:
        if data.get('direction') not in ('received','sent'):raise HTTPException(422,'Invalid payment direction')
        if data.get('method') not in ('Check','Cash','ACH','E-Check','Card','Wire','Other'):raise HTTPException(422,'Invalid payment method')
        if not str(data.get('reference_id','')).strip():raise HTTPException(422,'Invoice or bill reference required')
        data['amount']=str(money(data.get('amount',0),'payment amount'))
        if money(data['amount'],'payment amount')==0:raise HTTPException(422,'Payment must be greater than zero')
        if (data.get('confirmation') and data.get('payment_reference')
                and data['confirmation'].casefold() != data['payment_reference'].casefold()):
            raise HTTPException(422, 'Check the conflicting payment references.')
        data['verification']='Manual entry — unverified'
    return data

def bill_balances(bills, payments):
    """Read-only reconciliation of manual supplier bills by supplier + bill number.

    Legacy/unmatched payment references remain untouched and unallocated.
    """
    result = []
    for bill in bills:
        supplier = str(bill.get('supplier') or '').strip().casefold()
        number = str(bill.get('bill_number') or '').strip().casefold()
        paid = sum((Decimal(str(payment.get('amount', 0))) for payment in payments
                    if payment.get('direction') == 'sent'
                    and str(payment.get('reference_id') or '').strip().casefold() == number
                    and str(payment.get('party') or '').strip().casefold() == supplier), Decimal('0'))
        amount = Decimal(str(bill.get('amount', 0)))
        result.append({**bill, 'paid_amount': str(paid),
                       'balance': str(amount - paid),
                       'payment_status': 'Voided' if bill.get('status') == 'Voided' else
                       ('Paid' if paid >= amount else 'Partially paid' if paid else 'Unpaid')})
    return result


def validate_supplier_allocation(record, bills, payments):
    """Prevent overpayment when a manual supplier payment identifies a known bill.

    References to other/legacy bills are allowed but are not automatically allocated.
    """
    if record.get('direction') != 'sent':
        return
    number = str(record.get('reference_id') or '').strip().casefold()
    supplier = str(record.get('party') or '').strip().casefold()
    matches = [bill for bill in bills if str(bill.get('bill_number') or '').strip().casefold() == number
               and str(bill.get('supplier') or '').strip().casefold() == supplier]
    if not matches:
        return
    if len(matches) != 1:
        raise HTTPException(409, 'Resolve the duplicate supplier bill before allocating a payment.')
    bill = matches[0]
    if bill.get('status') == 'Voided':
        raise HTTPException(409, 'Cannot allocate a payment to a voided supplier bill')
    existing = sum((Decimal(str(payment.get('amount', 0))) for payment in payments
                    if payment.get('direction') == 'sent'
                    and str(payment.get('reference_id') or '').strip().casefold() == number
                    and str(payment.get('party') or '').strip().casefold() == supplier), Decimal('0'))
    if existing + Decimal(str(record['amount'])) > Decimal(str(bill['amount'])):
        raise HTTPException(409, 'Payment exceeds remaining balance for this supplier bill')


@router.get('/{platform}/summary')
def summary(platform:str,request:Request):
    guard(request,platform)
    with LOCK:
        bills=load(path(request,platform,'bills'));payments=load(path(request,platform,'payments'))
    totals={'bills':len(bills),'payments':len(payments),'billed':0.0,'paid_to_suppliers':0.0,'received_from_customers':0.0}
    totals['billed']=round(sum(float(x['amount']) for x in bills if x.get('status')!='Voided'),2)
    for item in payments:
        key='paid_to_suppliers' if item['direction']=='sent' else 'received_from_customers'
        totals[key]=round(totals[key]+float(item['amount']),2)
    reconciled = bill_balances(bills, payments)
    totals['manual_supplier_balance'] = round(sum(float(b['balance']) for b in reconciled if b.get('status') != 'Voided'), 2)
    totals['unpaid_supplier_bills'] = sum(b['payment_status'] in ('Unpaid', 'Partially paid') for b in reconciled)
    return totals


@router.get('/pds/desktop-supplier-bills')
def desktop_supplier_bills(request: Request):
    guard(request,"pds")
    from app.services import pds_desktop_references as refs, pds_native_supplier_bills as bills
    profile = refs.profile(request)
    remote = bills.snapshot(request,profile)
    with LOCK:
        local = bill_balances(load(path(request,'pds','bills')), load(path(request,'pds','payments')))
    return dict(remote, combined=bills.combined(request,profile,local,remote=remote))


class DesktopBillLink(BaseModel):
    scope: str
    local_id: str
    txn: str


@router.post('/pds/desktop-supplier-bills/link')
def link_desktop_bill(request: Request, payload: DesktopBillLink):
    guard(request, "pds")
    from app.services import pds_desktop_references as refs, pds_native_supplier_bills as bills
    with LOCK:
        local = next((b for b in load(path(request,"pds","bills")) if b["id"] == payload.local_id), None)
        if not local:
            raise HTTPException(404, "Doorks supplier bill unavailable")
        try:
            bills.link(request, refs.profile(request), payload.scope, local, payload.txn)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
    return {"local_id": local["id"]}


@router.get('/{platform}/{kind}')
def listing(platform:str,kind:str,request:Request):
    guard(request,platform)
    if kind not in KINDS:raise HTTPException(404,'Unknown collection')
    with LOCK:
        items = load(path(request, platform, kind))
        if kind == 'bills':
            items = bill_balances(items, load(path(request, platform, 'payments')))
        return {'items': items}

@router.post('/{platform}/{kind}')
def create(platform:str,kind:str,request:Request,payload:Payload):
    return _create(platform, kind, request, payload.data)


def _create(platform, kind, request, data, *, original=None):
    guard(request,platform)
    return _store_record(platform,kind,request,data,request.state.auth_user,original=original)


def resolve_bill_order(request, platform, record):
    """Verify the chosen ID, or fill it from one matching local number and supplier."""
    from app.services.sdc_paid_receipts import merchant_key
    number = record.get('po_number', '').casefold()
    selected = record.get('po_id')
    if platform not in ('pds', 'sdc') or not (number or selected):
        return
    if platform == 'sdc':
        from app.routers import workspaces
        orders = workspaces.load(workspaces.location(request, platform, 'purchase_orders'))
    elif selected and selected.startswith('qbpo-'):
        from app.services import pds_desktop_references as refs, pds_native_purchase_orders as desktop
        orders = desktop.snapshot(request, refs.company_profile(request))
    else:
        from app.routers import pds_purchase_orders
        orders = load(pds_purchase_orders._paths(request, create=False)[0])
    matches = [order for order in orders if order.get('id') and number and
               str(order.get('po_number') or '').strip().casefold() == number]
    if not matches and not selected:
        return  # A handwritten reference may precede Web Connector. Do not guess its ID.
    if len(matches) != 1 or (selected and matches[0]['id'] != selected):
        raise HTTPException(409, "The selected purchase order changed. Reopen it before saving this bill.")
    order = matches[0]
    if (order.get('deleted_at') or str(order.get('status') or '').strip().casefold() in
            {'deleted', 'archived', 'rejected', 'cancelled', 'canceled', 'voided', 'void', 'draft'}):
        raise HTTPException(409, 'Check the inactive purchase order before attaching this bill.')
    vendor = str(order.get('vendor') or order.get('supplier') or '').strip()
    if platform == 'sdc':
        same = bool(merchant_key(vendor)) and merchant_key(record['supplier']) == merchant_key(vendor)
    else:
        same = bool(vendor) and vendor.casefold() == record['supplier'].casefold()
    if not same:
        raise HTTPException(409, "The supplier must match the selected purchase order.")
    record.update(po_id=order['id'], po_number=order['po_number'])


def _store_record(platform,kind,request,data,actor,*,original=None):
    if kind not in KINDS:raise HTTPException(404,'Unknown collection')
    protected = {"id", "original_filename", "has_original","cost_history", "created_at", "created_by","created_by_id"}
    record=normalize(kind,{k:v for k,v in data.items() if k not in protected})
    with write_guard(request,platform), LOCK:
        if kind == 'bills':
            resolve_bill_order(request, platform, record)
        if platform=='pds':validate_references(request,record,platform=platform)
        p=path(request,platform,kind);items=load(p)
        if kind == 'payments':
            key = payment_reference(record)
            if key and any(payment_reference(old) == key and old.get('direction') == record['direction']
                           and all(str(old.get(k) or '').strip().casefold() == record.get(k, '').casefold()
                                   for k in ('party', 'reference_id')) for old in items):
                raise HTTPException(409, 'This payment reference is already recorded for this invoice or bill.')
            validate_supplier_allocation(record, load(path(request, platform, 'bills')), items)
        if kind == 'bills' and any(all(str(x.get(k) or '').strip().casefold() == record[k].casefold()
                                       for k in ('bill_number','supplier')) for x in items):
            raise HTTPException(409,'Duplicate supplier bill number')
        record.update(id=uuid.uuid4().hex,created_at=datetime.now(timezone.utc).isoformat(),created_by=str(actor.get('name') or actor.get('id') or ''),created_by_id=str(actor.get('id') or ''))
        if original:
            meta, source = original
            # Server-owned bill ID determines the path. A reviewer can reopen it after the chat ends.
            target = p.parent / 'originals' / record['id']
            target.parent.mkdir(exist_ok=True)
            try:
                shutil.copyfile(source / 'original', target)
                record.update(has_original=True, original_filename=meta['name'])
                write(p, items + [record])
            except Exception:
                target.unlink(missing_ok=True)
                raise
        else:
            write(p,items + [record])
    return {'item':record}

@router.post("/pds/bills/upload")
async def upload_bill(request: Request, data: str = Form(...), file: UploadFile = File(...)):
    guard(request,"pds")
    try:
        fields = json.loads(data)
    except ValueError:
        raise HTTPException(422,"Invalid bill details")
    if not isinstance(fields,dict):
        raise HTTPException(422,"Invalid bill details")
    name = Path(file.filename or "").name
    if Path(name).suffix.lower() not in {".jpg",".jpeg",".png",".webp",".pdf",".heic"}:
        raise HTTPException(422,"Choose a bill image or PDF")
    raw = await file.read(16*1024*1024+1)
    if not raw or len(raw)>16*1024*1024:
        raise HTTPException(422,"Choose a nonempty bill up to 16 MB")
    with tempfile.TemporaryDirectory() as directory:
        folder=Path(directory)
        (folder/"original").write_bytes(raw)
        return _create("pds","bills",request,fields,original=({"name":name},folder))


@router.patch('/{platform}/bills/{record_id}')
def update_bill(platform:str,record_id:str,request:Request,payload:Payload):
    guard(request,platform)
    with write_guard(request,platform), LOCK:
        p=path(request,platform,'bills');items=load(p)
        for index,item in enumerate(items):
            if item['id']==record_id:
                merged={**item,**{k:v for k,v in payload.data.items() if k not in
                                 {'id','original_filename','has_original','cost_history','created_by','created_by_id','created_at'}}};normalized=normalize('bills',merged)
                if any(str(normalized.get(k) or '').strip().casefold() != str(item.get(k) or '').strip().casefold()
                       for k in ('supplier', 'po_number', 'po_id')):
                    if 'po_number' in payload.data and 'po_id' not in payload.data:
                        normalized.pop('po_id', None)
                    resolve_bill_order(request, platform, normalized)
                if platform=='pds':validate_references(request,normalized,platform=platform)
                # Existing payments are immutable manual records. Do not let edits silently
                # invalidate their supplier/bill allocation or duplicate another bill.
                if any(other.get('id') != record_id and
                       str(other.get('supplier', '')).strip().casefold() == str(normalized['supplier']).strip().casefold() and
                       str(other.get('bill_number', '')).strip().casefold() == str(normalized['bill_number']).strip().casefold()
                       for other in items):
                    raise HTTPException(409, 'Duplicate supplier bill number')
                payments=load(path(request,platform,'payments'))
                paid=sum((Decimal(str(payment.get('amount',0))) for payment in payments
                          if payment.get('direction')=='sent'
                          and str(payment.get('party') or '').strip().casefold()==str(item.get('supplier') or '').strip().casefold()
                          and str(payment.get('reference_id') or '').strip().casefold()==str(item.get('bill_number') or '').strip().casefold()), Decimal('0'))
                if paid and (str(normalized['supplier']).strip().casefold()!=str(item.get('supplier') or '').strip().casefold()
                             or str(normalized['bill_number']).strip().casefold()!=str(item.get('bill_number') or '').strip().casefold()):
                    raise HTTPException(409, 'Cannot change supplier or bill number after payments are allocated')
                if normalized['status']=='Voided' and paid:
                    raise HTTPException(409, 'Cannot void a bill with allocated payments')
                if Decimal(str(normalized['amount']))<paid:
                    raise HTTPException(409, 'Bill amount cannot be lower than allocated payments')
                changes={k:{"before":item.get(k,""),"after":normalized.get(k,"")} for k in ("amount","freight","po_number","po_id") if str(item.get(k,""))!=str(normalized.get(k,""))}
                if changes:
                    normalized.setdefault("cost_history",[]).append({"at":datetime.now(timezone.utc).isoformat(),"by":request.state.auth_user.get("name") or request.state.auth_user.get("id"),"changes":changes})
                normalized['id']=item['id'];normalized['created_at']=item['created_at'];normalized['created_by']=item['created_by']
                normalized['updated_at']=datetime.now(timezone.utc).isoformat();items[index]=normalized;write(p,items)
                return {'item':normalized}
    raise HTTPException(404,'Bill not found')


@router.get('/pds/bills/{record_id}/original')
def bill_original(record_id: str, request: Request):
    guard(request, 'pds')
    if not re.fullmatch(r'[a-f0-9]{32}', record_id):
        raise HTTPException(404, 'Original unavailable')
    index = path(request, 'pds', 'bills')
    with LOCK:
        item = next((r for r in load(index) if r.get('id') == record_id and r.get('has_original')), None)
    target = index.parent / 'originals' / record_id
    if not item or not target.is_file():
        raise HTTPException(404, 'Original unavailable')
    return FileResponse(target, filename=item['original_filename'], headers={'Cache-Control':'private, no-store'})

@router.get('/pds/bills/export.csv')
def bills_csv(request: Request, period: str="month", month: str="", year: str="", start: str="", end: str=""):
    from app.services.moses_pds_accounts import csv_report
    guard(request, "pds")
    with LOCK:
        bills=bill_balances(load(path(request,"pds","bills")),load(path(request,"pds","payments")))
    return csv_report("supplier-bills",bills,("supplier","bill_number","bill_date","due_date","po_number","status",
                      "amount","balance","payment_status"),dict(period=period,month=month,year=year,start=start,end=end),"bill_date")
