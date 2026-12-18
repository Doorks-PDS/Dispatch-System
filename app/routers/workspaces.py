"""Isolated Doorks/SDC workspace records. PDS stores are never read or written."""
from __future__ import annotations
import json, os, uuid, re
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo
from pathlib import Path
from threading import RLock
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from app.services.workspace_retirement import require_active_workspace

router=APIRouter(prefix="/workspaces",tags=["workspaces"])
_lock=RLock()
KINDS={"doorks":("customers","vendors","addresses","work_orders","estimates_invoices","purchase_orders","customer_inquiries","vendor_assignments","expenses","receivables","inventory","employees","payroll","stock_adjustments"),"sdc":("customers","vendors","addresses","purchase_orders","estimates_invoices","orders","software_leads","products","expenses","receivables","inventory")}
class Record(BaseModel):
    data:dict

def guard(request:Request,platform:str,kind:str, *, read_only:bool=False):
    require_active_workspace(platform)
    if platform not in KINDS or kind not in KINDS[platform]:raise HTTPException(404,"Unknown workspace collection")
    user=getattr(request.state,"auth_user",None)
    if not user:raise HTTPException(401,"Login required")
    role=getattr(request.state,"auth_role",None)
    # The SDC workspace is Office Admin-only, including purchase orders. A
    # previously selected SDC session must not survive a role downgrade.
    if platform=='sdc' and role!='office_admin':
        raise HTTPException(403,"SDC workspace requires Office Admin")
    if kind == 'purchase_orders':
        roles = ('office_admin', 'office', 'lead', 'tech') if read_only else ('office_admin', 'office')
        if role not in roles:raise HTTPException(403,"Purchase order permission denied")
    elif role != 'office_admin':
        raise HTTPException(403,"Office Admin only during setup")
    if request.session.get("active_platform")!=platform:raise HTTPException(403,"Switch to this workspace first")

def location(request:Request,platform:str,kind:str):
    base=Path(request.app.state.data_dir)/"business_workspaces"/platform
    base.mkdir(parents=True,exist_ok=True)
    return base/(kind+".json")

def load(path):
    if not path.exists():return []
    data=json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data,list):raise HTTPException(500,"Invalid workspace storage")
    return data

def save(path,records):
    temp=path.with_name(path.name+".tmp")
    with temp.open("w",encoding="utf-8") as f:
        json.dump(records,f,indent=2,ensure_ascii=False)
        f.flush();os.fsync(f.fileno())
    os.replace(temp,path)

def clean(data):
    if not isinstance(data,dict) or len(data)>30:raise HTTPException(400,"Invalid record")
    out={}
    for key,value in data.items():
        if not isinstance(key,str) or not key.replace("_","").isalnum() or len(key)>40:raise HTTPException(400,"Invalid field")
        if not isinstance(value,(str,int,float,bool,type(None))):raise HTTPException(400,"Invalid field value")
        if isinstance(value,str) and len(value)>4000:raise HTTPException(400,"Field too long")
        out[key]=value
    return out

@router.get("/{platform}/{kind}")
def listing(platform:str,kind:str,request:Request):
    guard(request,platform,kind, read_only=(kind == 'purchase_orders'))
    with _lock:return {"items":load(location(request,platform,kind))}

@router.post("/{platform}/{kind}")
def create(platform:str,kind:str,payload:Record,request:Request):
    return _create(platform,kind,payload,request)


def _create(platform,kind,payload,request,*,source_id=None):
    guard(request,platform,kind)
    if platform=='doorks' and kind=='payroll':raise HTTPException(409,'Use calculated Doorks timecard endpoint')
    from app.services.doorks_po_lock import po_write_lock
    from contextlib import nullcontext
    po_guard = po_write_lock(request, platform) if kind == 'purchase_orders' else nullcontext()
    with po_guard, _lock:
        path=location(request,platform,kind);items=load(path)
        data=clean(payload.data)
        for k in ("authorization_status","authorized_by","authorized_at","unauthorized_by","unauthorized_at"):data.pop(k,None)
        if source_id:
            if platform!="sdc" or kind not in {"orders","software_leads"}:
                raise ValueError("Unsupported chat collection")
            prior=next((r for r in items if r.get("id")==source_id),None)
            if prior:
                if any(prior.get(key)!=value for key,value in data.items() if key!="order_date"):
                    raise HTTPException(409,"This form already created a different version of the record. Review it in SDC.")
                return {"item":prior}
        if platform=='sdc':
            # Stable IDs anchor ticket links. Never accept client identity or
            # creation metadata over the server-generated values.
            for key in ('id','created_at','updated_at'):data.pop(key,None)
            if kind=='expenses':
                from app.services.sdc_spending import validate_fields
                data=validate_fields(request,data,records=items)
            from app.services.sdc_order_documents import validate_link, assign_document_number
            validate_link(request,kind,data)
            if kind=='estimates_invoices':assign_document_number(request,data,items)
        if platform=='doorks' and kind=='employees':
            from decimal import Decimal,InvalidOperation
            history=data.pop('wage_history',None)
            if history is not None: raise HTTPException(400,'Wage history cannot be supplied directly')
            if data.get('hourly_rate') not in (None,''):
                try:
                    rate=Decimal(str(data['hourly_rate']))
                    if not rate.is_finite() or rate<0 or rate>100000: raise ValueError()
                except (InvalidOperation,ValueError):raise HTTPException(400,'Invalid wage rate')
                effective=str(data.pop('wage_effective_date','') or datetime.now(timezone.utc).date().isoformat())
                try:date.fromisoformat(effective)
                except ValueError:raise HTTPException(400,'Invalid wage effective date')
                data['wage_history']=[{'effective_date':effective,'hourly_rate':str(rate),'recorded_at':datetime.now(timezone.utc).isoformat()}]
        if kind=="purchase_orders":
            # PO numbers are assigned server-side and are never reused after deletion.
            counter_path=path.parent/"purchase_order_sequence.json"
            current=0
            if counter_path.exists():
                current=int(json.loads(counter_path.read_text(encoding="utf-8")).get("last",0))
            for existing in items:
                match=re.fullmatch(r"PO-(\d+)",str(existing.get("po_number","")))
                if match:current=max(current,int(match.group(1)))
            data.pop("po_number",None)
            data["po_number"]=f"PO-{current+1:05d}"
            tmp=counter_path.with_suffix(".tmp")
            with tmp.open("w",encoding="utf-8") as f:
                json.dump({"last":current+1},f);f.flush();os.fsync(f.fileno())
            os.replace(tmp,counter_path)
        if platform=="doorks" and kind=="work_orders":
            # Calendar-month sequence, date prefix in workspace-local time.
            # Reserve before writing the record to prevent number reuse after deletion.
            now_local=datetime.now(ZoneInfo("America/Los_Angeles"))
            month_key=now_local.strftime("%Y-%m")
            counter_path=path.parent/"work_order_monthly_sequence.json"
            state={}
            if counter_path.exists():
                state=json.loads(counter_path.read_text(encoding="utf-8"))
                if not isinstance(state,dict):raise HTTPException(500,"Invalid work order counter")
            current=int(state.get(month_key,0))
            # Account for records created with this scheme even if counter was lost.
            for existing in items:
                created=str(existing.get("created_at",""))
                if not str(existing.get("job_number", "")).startswith(now_local.strftime("%m%y")+"-"):continue
                match=re.fullmatch(r"\d{4}-(\d+)",str(existing.get("job_number", "")))
                if match:current=max(current,int(match.group(1)))
            current+=1
            data.pop("work_order_number",None)
            data.pop("job_number",None)
            data["job_number"]=f"{now_local:%m%y}-{current:02d}"
            state[month_key]=current
            tmp=counter_path.with_suffix(".tmp")
            with tmp.open("w",encoding="utf-8") as f:
                json.dump(state,f);f.flush();os.fsync(f.fileno())
            os.replace(tmp,counter_path)
        item={"id":source_id or uuid.uuid4().hex,"created_at":datetime.now(timezone.utc).isoformat(),**data}
        
        if kind in ("work_orders","orders") and data.get("source_estimate_id"):
            existing=next((x for x in items if x.get("source_estimate_id")==data["source_estimate_id"]),None)
            if existing:raise HTTPException(409,"This estimate already has a linked fulfillment record")
        if kind=="expenses":item["authorization_status"]="Pending Authorization"
        items.append(item);save(path,items)
    return {"item":item}

@router.post("/{platform}/estimates/{record_id}/create-fulfillment")
def create_estimate_fulfillment(platform:str,record_id:str,request:Request):
    """Create one linked Doorks job or SDC product order from an approved estimate."""
    guard(request,platform,"estimates_invoices")
    target_kind="work_orders" if platform=="doorks" else "orders"
    guard(request,platform,target_kind)
    with _lock:
        estimates=load(location(request,platform,"estimates_invoices"))
        estimate=next((x for x in estimates if x.get("id")==record_id and str(x.get("document_type","")).casefold()=="estimate"),None)
        if estimate is None:raise HTTPException(404,"Estimate not found")
        if str(estimate.get("status","")).casefold()!="approved":raise HTTPException(409,"Approve estimate first")
        target_path=location(request,platform,target_kind)
        records=load(target_path)
        if platform=='sdc' and estimate.get('source_order_id'):
            from app.services.sdc_order_documents import require_order
            linked=require_order(request,str(estimate['source_order_id']),orders=records)
            return {"item":linked,"already_exists":True,"collection":target_kind}
        existing=next((x for x in records if x.get("source_estimate_id")==record_id),None)
        if existing:return {"item":existing,"already_exists":True,"collection":target_kind}
        fields={k:estimate[k] for k in ("customer","customer_name","contact","address","description","total","amount","notes") if k in estimate and isinstance(estimate[k],(str,int,float,bool,type(None)))}
        fields.update(source_estimate_id=record_id,source_estimate_number=str(estimate.get("document_number","")),status="Pending",fulfillment_status="Pending")
        if platform=="doorks":
            now_local=datetime.now(ZoneInfo("America/Los_Angeles"))
            month_key=now_local.strftime("%Y-%m")
            counter_path=target_path.parent/"work_order_monthly_sequence.json"
            state=json.loads(counter_path.read_text(encoding="utf-8")) if counter_path.exists() else {}
            if not isinstance(state,dict):raise HTTPException(500,"Invalid work order counter")
            current=int(state.get(month_key,0))
            for row in records:
                if str(row.get("job_number","")).startswith(now_local.strftime("%m%y")+"-"):
                    m=re.fullmatch(r"\d{4}-(\d+)",str(row.get("job_number","")))
                    if m:current=max(current,int(m.group(1)))
            current+=1
            fields["job_number"]=f"{now_local:%m%y}-{current:02d}"
            state[month_key]=current
            tmp=counter_path.with_suffix(".tmp")
            with tmp.open("w",encoding="utf-8") as f:
                json.dump(state,f);f.flush();os.fsync(f.fileno())
            os.replace(tmp,counter_path)
        item={"id":uuid.uuid4().hex,"created_at":datetime.now(timezone.utc).isoformat(),**fields}
        records.append(item)
        save(target_path,records)
        return {"item":item,"already_exists":False,"collection":target_kind}

@router.post("/{platform}/estimates/{record_id}/fulfillment")
def set_estimate_fulfillment(platform:str,record_id:str,payload:dict,request:Request):
    """Record an approval-linked service or product milestone without creating an invoice."""
    guard(request,platform,"estimates_invoices")
    stage=payload.get("stage")
    track=payload.get("track")
    if track not in ("Service","Product") or stage not in ("Pending","In Progress","Completed"):
        raise HTTPException(400,"Choose Service/Product and Pending/In Progress/Completed")
    with _lock:
        path=location(request,platform,"estimates_invoices");items=load(path)
        item=next((x for x in items if x.get("id")==record_id and str(x.get("document_type","")).casefold()=="estimate"),None)
        if item is None:raise HTTPException(404,"Estimate not found")
        if str(item.get("status","")).casefold()!="approved":raise HTTPException(409,"Approve the estimate first")
        item["fulfillment_track"]=track
        item["fulfillment_status"]=stage
        item["fulfillment_updated_at"]=datetime.now(timezone.utc).isoformat()
        save(path,items)
        return {"item":item}

@router.post("/{platform}/estimates/{record_id}/convert-to-invoice")
def convert_estimate_to_invoice(platform:str,record_id:str,request:Request):
    """Atomically create one draft invoice linked to a saved approved estimate."""
    guard(request,platform,"estimates_invoices")
    with _lock:
        path=location(request,platform,"estimates_invoices")
        items=load(path)
        source=next((x for x in items if x.get("id")==record_id),None)
        if source is None or str(source.get("document_type","")).casefold()!="estimate":
            raise HTTPException(404,"Estimate not found")
        if str(source.get("status","")).casefold()!="approved":
            raise HTTPException(409,"Approve the estimate before converting it")
        if source.get("source_moses_proposal_id") and (source.get("requires_number_assignment") or source.get("pricing_required") or not re.fullmatch(r"RE\d{5,}", str(source.get("document_number") or ""))):
            raise HTTPException(409,"AI-prepared estimate requires verified pricing and an official estimate number")
        existing=next((x for x in items if x.get("document_type","").casefold()=="invoice" and x.get("source_estimate_id")==record_id),None)
        if existing:return {"item":existing,"already_exists":True}
        # Use existing invoice numbers when deriving next sequence; never reuse a deleted
        # number because the monotonic sequence file persists separately.
        counter=path.parent/"invoice_sequence.json"
        current=0
        if counter.exists():current=int(json.loads(counter.read_text(encoding="utf-8")).get("last",0))
        for row in items:
            match=re.fullmatch(r"INV-(\d+)",str(row.get("document_number", "")))
            if match:current=max(current,int(match.group(1)))
        number=f"INV-{current+1:05d}"
        tmp=counter.with_suffix(".tmp")
        with tmp.open("w",encoding="utf-8") as f:
            json.dump({"last":current+1},f);f.flush();os.fsync(f.fileno())
        os.replace(tmp,counter)
        now=datetime.now(timezone.utc).isoformat()
        excluded={"id","created_at","updated_at","document_number","status","paid","source_estimate_id","source_estimate_number"}
        invoice={k:v for k,v in source.items() if k not in excluded}
        invoice.update(id=uuid.uuid4().hex,created_at=now,document_type="Invoice",document_number=number,status="Draft",paid=0,source_estimate_id=record_id,source_estimate_number=source.get("document_number", ""),fulfillment_track=source.get("fulfillment_track",""),fulfillment_status=source.get("fulfillment_status","Pending"))
        items.append(invoice)
        save(path,items)
    return {"item":invoice,"already_exists":False}


def _moses_estimate_review_fingerprint(item):
    from hashlib import sha256
    fields = ("customer_id", "source_work_order_id", "description", "notes",
              "amount", "total", "line_items", "tax_rate", "terms", "address")
    fields_json = json.dumps({key: item.get(key) for key in fields}, sort_keys=True, default=str)
    return sha256(fields_json.encode("utf-8")).hexdigest()


@router.post("/doorks/estimates/{record_id}/finalize-draft")
def finalize_ai_estimate(record_id:str,payload:dict,request:Request):
    """Number a reviewed Moses draft; never approve, issue, or send it.

    Numbering is reserved in a separate monotonic file using existing RE numbers
    as the floor. No external delivery or invoice creation occurs here.
    """
    guard(request,"doorks","estimates_invoices")
    if payload.get("confirm_pricing") is not True:
        raise HTTPException(422,"Confirm reviewed estimate pricing before finalizing")
    with _lock:
        path=location(request,"doorks","estimates_invoices")
        items=load(path)
        item=next((x for x in items if x.get("id")==record_id),None)
        if item is None or str(item.get("document_type","")).casefold()!="estimate" or not item.get("source_moses_proposal_id"):
            raise HTTPException(404,"Moses estimate draft not found")
        if not item.get("requires_number_assignment") and re.fullmatch(r"RE\d{5,}",str(item.get("document_number") or "")):
            # A priced Ready estimate may have been edited after finalization.
            # Explicit reconfirmation re-stamps the reviewed figures without
            # consuming a new estimate number or approving the document.
            if str(item.get("status") or "").casefold() != "ready":
                raise HTTPException(409,"Only Ready estimates can be re-reviewed")
            from decimal import Decimal, InvalidOperation
            try:
                total = Decimal(str(item.get("total", item.get("amount", ""))))
                if not total.is_finite() or total <= 0: raise ValueError()
            except (InvalidOperation, ValueError, TypeError):
                raise HTTPException(409,"Enter a valid positive estimate total before confirming")
            if not str(item.get("description") or "").strip():
                raise HTTPException(409,"Review estimate scope before confirming")
            item["pricing_review_fingerprint"] = _moses_estimate_review_fingerprint(item)
            item["pricing_reviewed_at"] = datetime.now(timezone.utc).isoformat()
            item["updated_at"] = item["pricing_reviewed_at"]
            save(path,items)
            return {"item":item,"already_numbered":True,"review_updated":True}
        if str(item.get("status","")).casefold()!="draft":
            raise HTTPException(409,"Only draft estimates can be finalized")
        if not str(item.get("description") or "").strip():
            raise HTTPException(409,"Review the estimate scope first")
        from decimal import Decimal, InvalidOperation
        amount=item.get("total",item.get("amount",None))
        try:
            value=Decimal(str(amount))
            if not value.is_finite() or value<=0:raise ValueError()
        except (InvalidOperation,ValueError,TypeError):
            raise HTTPException(409,"Enter a valid positive estimate total before finalization")
        seq=path.parent/"estimate_sequence.json"
        try:
            last=int(json.loads(seq.read_text(encoding="utf-8")).get("last",0)) if seq.exists() else 0
        except (ValueError,TypeError,KeyError,json.JSONDecodeError):
            raise HTTPException(500,"Invalid estimate sequence file; review before proceeding")
        last=max(last,75)  # Known legacy Doorks estimate range RE00001 through RE00075.
        for row in items:
            match=re.fullmatch(r"RE(\d{5,})",str(row.get("document_number") or ""))
            if match:last=max(last,int(match.group(1)))
        number=f"RE{last+1:05d}"
        temp=seq.with_suffix(".tmp")
        with temp.open("w",encoding="utf-8") as f:
            json.dump({"last":last+1},f);f.flush();os.fsync(f.fileno())
        os.replace(temp,seq)
        item.update(document_number=number,status="Ready",pricing_required=False,
                    requires_number_assignment=False,pricing_reviewed_at=datetime.now(timezone.utc).isoformat(),
                    pricing_reviewed_by=str(getattr(request.state,"auth_user",{}).get("id") or "office_admin"),
                    updated_at=datetime.now(timezone.utc).isoformat())
        item["pricing_review_fingerprint"] = _moses_estimate_review_fingerprint(item)
        save(path,items)
        return {"item":item,"already_numbered":False,"sent":False,"approved":False}

@router.post("/doorks/estimates/{record_id}/approve-reviewed")
def approve_reviewed_ai_estimate(record_id: str, payload: dict, request: Request):
    """Explicit office-admin approval of a numbered, priced Moses estimate.

    This does not create an invoice or send a document. The next Moses action
    remains another independently reviewed/approved proposal.
    """
    guard(request, "doorks", "estimates_invoices")
    if payload.get("approve") is not True or not isinstance(record_id, str) or not 1 <= len(record_id) <= 80:
        raise HTTPException(422, "Explicit approval and exact estimate ID required")
    from decimal import Decimal, InvalidOperation
    with _lock:
        path = location(request, "doorks", "estimates_invoices")
        items = load(path)
        matches = [row for row in items if isinstance(row, dict) and row.get("id") == record_id]
        if len(matches) != 1:
            raise HTTPException(404, "Estimate not found")
        item = matches[0]
        if (str(item.get("document_type") or "").casefold() != "estimate"
                or not item.get("source_moses_proposal_id")):
            raise HTTPException(409, "This approval route is for Moses estimates only")
        if str(item.get("status") or "").casefold() != "ready":
            raise HTTPException(409, "Finalize the reviewed draft before approval")
        if (item.get("requires_number_assignment") or item.get("pricing_required")
                or not re.fullmatch(r"RE[0-9]{5,}", str(item.get("document_number") or ""))
                or not item.get("pricing_reviewed_at")
                or not item.get("pricing_review_fingerprint")
                or item.get("pricing_review_fingerprint") != _moses_estimate_review_fingerprint(item)):
            raise HTTPException(409, "Pricing or scope changed since last review; reconfirm the estimate")
        try:
            amount = Decimal(str(item.get("total", item.get("amount", ""))))
            if not amount.is_finite() or amount <= 0: raise ValueError()
        except (ValueError, TypeError, InvalidOperation):
            raise HTTPException(409, "Estimate total must be positive and verified")
        work = load(location(request, "doorks", "work_orders"))
        source = next((w for w in work if isinstance(w, dict)
                       and w.get("id") == item.get("source_work_order_id")), None)
        if (not source or not item.get("customer_id") or
                str(source.get("customer_id") or "") != str(item.get("customer_id") or "")):
            raise HTTPException(409, "Source work order or customer has changed")
        from app.services import moses_actions
        _, proposal_path, _ = moses_actions._paths(request, "doorks")
        proposals = moses_actions._read(proposal_path)
        parent = next((p for p in proposals if isinstance(p, dict)
                       and p.get("id") == item.get("source_moses_proposal_id")
                       and p.get("kind") == "draft_work_order_estimate"
                       and p.get("state") == "executed"
                       and p.get("estimate_id") == record_id
                       and p.get("record_id") == source.get("id")), None)
        if not parent:
            raise HTTPException(409, "Original Moses estimate approval could not be verified")
        if any(isinstance(d, dict) and d.get("source_estimate_id") == record_id
               and str(d.get("document_type") or "").casefold() == "invoice" for d in items):
            raise HTTPException(409, "A linked invoice already exists")
        actor = getattr(request.state, "auth_user", {})
        item["status"] = "Approved"
        item["approved_by"] = str(actor.get("id") or actor.get("username") or "office_admin") if isinstance(actor, dict) else "office_admin"
        item["approved_at"] = datetime.now(timezone.utc).isoformat()
        item["updated_at"] = item["approved_at"]
        save(path, items)
        return {"item": item, "approved": True, "invoice_created": False, "sent": False}


@router.patch("/{platform}/{kind}/{record_id}")
def update(platform:str,kind:str,record_id:str,payload:Record,request:Request):
    guard(request,platform,kind)
    if platform=='doorks' and kind=='payroll':raise HTTPException(409,'Calculated timecards are immutable; approval has a separate endpoint')
    from app.services.doorks_po_lock import po_write_lock
    from contextlib import nullcontext
    po_guard = po_write_lock(request, platform) if kind == 'purchase_orders' else nullcontext()
    with po_guard, _lock:
        path=location(request,platform,kind);items=load(path)
        for item in items:
            if item.get("id")==record_id:
                data=clean(payload.data)
                for k in ("authorization_status","authorized_by","authorized_at","unauthorized_by","unauthorized_at"):data.pop(k,None)
                if platform=='sdc':
                    for key in ('id','created_at'):data.pop(key,None)
                    if kind=='expenses':
                        from app.services.sdc_spending import validate_fields
                        data=validate_fields(request,data,item,items)
                    if kind=='estimates_invoices':
                        stamp=data.pop('_review_stamp',None)
                        if stamp is not None:
                            from app.services.document_requests import check
                            if not isinstance(stamp,str) or not re.fullmatch('[a-f0-9]{64}',stamp):
                                raise HTTPException(409,'Reopen the document before saving.')
                            check(stamp,item)
                        data.pop('document_number',None)
                        if 'document_type' in data and str(data['document_type']).casefold()!=str(item.get('document_type') or '').casefold():
                            raise HTTPException(409,'Create a separate document to change its type')
                        # The editor submits amount including tax. Keep the legacy
                        # total in sync when the office resaves estimate lines.
                        if (str(item.get('document_type') or '').casefold() == 'estimate'
                                and 'line_items' in data and data.get('amount') not in ('', None)
                                and 'total' in item and 'total' not in data):
                            data['total'] = data['amount']
                    from app.services.sdc_order_documents import validate_link
                    validate_link(request,kind,data,item)
                if platform=='doorks' and kind=='employees':
                    if 'hourly_rate' in data and str(data['hourly_rate']) != str(item.get('hourly_rate','')):
                        from decimal import Decimal, InvalidOperation
                        try:
                            new_rate=Decimal(str(data['hourly_rate']))
                            if not new_rate.is_finite() or new_rate<0 or new_rate>100000: raise ValueError()
                        except (InvalidOperation,ValueError):
                            raise HTTPException(400,'Invalid wage rate')
                        effective=str(data.pop('wage_effective_date', '') or datetime.now(timezone.utc).date().isoformat())
                        try: datetime.fromisoformat(effective)
                        except ValueError: raise HTTPException(400,'Wage effective date must be YYYY-MM-DD')
                        history=list(item.get('wage_history') or [])
                        if any(h.get('effective_date')==effective for h in history):
                            raise HTTPException(409,'A wage rate already exists on that effective date; review wage history')
                        history.append({'effective_date':effective,'hourly_rate':str(new_rate),'recorded_at':datetime.now(timezone.utc).isoformat()})
                        data['wage_history']=history
                    else:
                        data.pop('wage_effective_date',None)
                    # Wage history is system-maintained; never accept arbitrary replacement from the client.
                    if 'wage_history' in data and 'hourly_rate' not in data:
                        data.pop('wage_history',None)
                    # Employment records stay on disk. Disabling a linked employee
                    # immediately revokes login access at the authentication store.
                    data.pop('auth_user_id',None)
                    data.pop('access_active',None)
                    linked=item.get('auth_user_id')
                    if linked and str(data.get('status',item.get('status','Active'))).lower()!='active':
                        if linked==request.state.auth_user.get('id'):
                            raise HTTPException(409,'Cannot deactivate your own login')
                        try:request.app.state.users_store.set_active(linked,False)
                        except ValueError as exc:raise HTTPException(409,str(exc))
                        item['access_active']=False
                if platform=="doorks" and kind=="estimates_invoices" and item.get("source_moses_proposal_id") and str(item.get("document_type", "")).casefold()=="estimate":
                    # AI-prepared quotes cannot self-issue, self-number, or erase the review flags
                    # through the generic editor's PATCH endpoint.
                    for protected in ("document_number", "requires_number_assignment", "pricing_required", "source_moses_proposal_id", "source_work_order_id", "document_type", "source_estimate_id", "pricing_review_fingerprint", "pricing_reviewed_at", "pricing_reviewed_by"):
                        data.pop(protected, None)
                    next_status=str(data.get("status", item.get("status", "Draft"))).casefold()
                    if next_status not in ("draft", "ready"):
                        raise HTTPException(409,"Use the reviewed estimate workflow before approval or issuance")
                    if next_status=="ready" and (item.get("requires_number_assignment") or item.get("pricing_required")):
                        raise HTTPException(409,"Finalize pricing and assign the estimate number first")
                if kind=="purchase_orders":data.pop("po_number",None)
                if kind in ("work_orders","orders"):
                    data.pop("source_estimate_id",None)
                    data.pop("source_estimate_number",None)
                if platform=="doorks" and kind=="work_orders":
                    data.pop("job_number",None)
                    data.pop("work_order_number",None)
                    data.pop("id",None)
                    data.pop("created_at",None)
                item.update(data);
                if kind=="expenses":
                    item["authorization_status"]="Pending Authorization"
                    item.pop("authorized_by",None);item.pop("authorized_at",None)
                item["updated_at"]=datetime.now(timezone.utc).isoformat()
                save(path,items);return {"item":item}
    raise HTTPException(404,"Record not found")

@router.post("/{platform}/expenses/{record_id}/authorization")
def authorize_expense(platform:str,record_id:str,payload:dict,request:Request):
    guard(request,platform,"expenses")
    if not isinstance(payload.get("authorized"),bool):raise HTTPException(400,"authorized must be boolean")
    with _lock:
        path=location(request,platform,"expenses");items=load(path)
        for item in items:
            if item.get("id")==record_id:
                user=getattr(request.state,"auth_user",None)
                actor=str(user.get("name") or user.get("username") or user.get("id") or "office_admin") if isinstance(user,dict) else "office_admin"
                item["authorization_status"]="Authorized" if payload["authorized"] else "Pending Authorization"
                if payload["authorized"]:
                    item["authorized_by"]=actor
                    item["authorized_at"]=datetime.now(timezone.utc).isoformat()
                else:
                    item.pop("authorized_by",None);item.pop("authorized_at",None)
                    item["unauthorized_by"]=actor
                    item["unauthorized_at"]=datetime.now(timezone.utc).isoformat()
                save(path,items);return {"item":item}
    raise HTTPException(404,"Record not found")

@router.patch("/{platform}/{kind}/{record_id}/status")
def set_status(platform:str,kind:str,record_id:str,payload:dict,request:Request):
    guard(request,platform,kind)
    if kind not in ("customers","vendors"):raise HTTPException(400,"Status applies to customers and vendors")
    if not isinstance(payload.get("active"),bool):raise HTTPException(400,"active must be boolean")
    with _lock:
        path=location(request,platform,kind);items=load(path)
        for item in items:
            if item.get("id")==record_id:
                if payload["active"]:item.pop("deactivated_at",None)
                else:item["deactivated_at"]=datetime.now(timezone.utc).isoformat()
                item["updated_at"]=datetime.now(timezone.utc).isoformat()
                save(path,items);return {"item":item}
    raise HTTPException(404,"Record not found")

@router.delete("/{platform}/{kind}/{record_id}")
def delete(platform:str,kind:str,record_id:str,request:Request):
    guard(request,platform,kind)
    if platform=='doorks' and kind in ('payroll','employees'):
        raise HTTPException(409,'Retain employee and payroll history; deactivate employee access instead')
    from app.services.doorks_po_lock import po_write_lock
    from contextlib import nullcontext
    po_guard = po_write_lock(request, platform) if kind == 'purchase_orders' else nullcontext()
    with po_guard, _lock:
        path=location(request,platform,kind);items=load(path)
        if platform=='sdc' and kind=='orders':
            from app.services.sdc_order_documents import guard_order_delete
            guard_order_delete(request,record_id)
        if kind in ("customers","vendors"):
            target=next((x for x in items if x.get("id")==record_id),None)
            if target:
                name=str(target.get("name") or "").strip().casefold()
                # Conservative link check: do not delete if referenced by another collection.
                for other_kind in KINDS[platform]:
                    if other_kind==kind:continue
                    for linked in load(location(request,platform,other_kind)):
                        for key in (("customer","customer_name") if kind=="customers" else ("vendor","supplier")):
                            if name and str(linked.get(key) or "").strip().casefold()==name:
                                raise HTTPException(409,"Record is linked to existing work. Deactivate it instead.")
        remaining=[item for item in items if item.get("id")!=record_id]
        if len(items)==len(remaining):raise HTTPException(404,"Record not found")
        save(path,remaining)
    return {"ok":True}

@router.delete('/{platform}/{kind}/{record_id}/contact')
def delete_contact_record(platform:str,kind:str,record_id:str,request:Request):
    """Remove only one contact row, preserving company and linked business history."""
    guard(request,platform,kind)
    if kind not in ('customers','vendors'):
        raise HTTPException(400,'Contact deletion is available for customer and supplier directories')
    with _lock:
        path=location(request,platform,kind)
        items=load(path)
        target=next((x for x in items if x.get('id')==record_id),None)
        if not target:raise HTTPException(404,'Contact not found')
        company=str(target.get('name') or '').strip().casefold()
        if not any(x.get('id')!=record_id and str(x.get('name') or '').strip().casefold()==company for x in items):
            raise HTTPException(409,'This is the last record for the company. Deactivate instead to preserve the company profile.')
        person=str(target.get('contact') or '').strip().casefold()
        email=str(target.get('email') or '').strip().casefold()
        for other_kind in KINDS[platform]:
            if other_kind==kind:continue
            for linked in load(location(request,platform,other_kind)):
                if person and str(linked.get('contact') or '').strip().casefold()==person and str(linked.get('customer') or linked.get('vendor') or linked.get('supplier') or '').strip().casefold()==company:
                    raise HTTPException(409,'Contact is referenced by existing records. Deactivate instead.')
                if email and str(linked.get('email') or linked.get('contact_email') or '').strip().casefold()==email:
                    raise HTTPException(409,'Contact email is referenced by existing records. Deactivate instead.')
        save(path,[x for x in items if x.get('id')!=record_id])
    return {'ok':True}


@router.get("/sdc/{kind}/{record_id}/related")
def sdc_directory_links(kind:str,record_id:str,request:Request):
    from app.services.sdc_directory_links import links
    return links(request,kind,record_id)
