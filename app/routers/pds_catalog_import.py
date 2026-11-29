"""PDS office-only CSV/XLSX preview, mapping and insert-only import.

Customer imports target existing PDS CRM, parts target existing shared master catalog.
No product changes, invoices, or supplier orders are performed by imports.
"""
from __future__ import annotations
import csv
import hashlib
import io
import json
import os
import re
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
from fastapi import APIRouter, HTTPException, Request, UploadFile, File
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

router=APIRouter(prefix='/pds/import',tags=['PDS imports'])
LOCK=RLock()
FIELDS={
 'parts':('manufacturer','part_number','name','description','category','store_segment','price','supplier_rate','supplier','image_url','product_url','core_return_required','core_charge','store_inquiry_only','starting_quantity','list_price_reference','price_basis','image_reference_url','source_url','source_date','review_status','function','finish','notes','ship_weight_lb','ship_length_in','ship_width_in','ship_height_in'),
 'customers':('company_name','address','city','state','zip_code','phone_number','email','invoice_email','notes'),
}
ALIASES={'brand':'manufacturer','mfg':'manufacturer','maker':'manufacturer','model':'part_number','model_number':'part_number','mpn':'part_number','manufacturer_part_number':'part_number','part':'part_number','sku':'part_number','item':'part_number','product_name':'name','item_name':'name','title':'name','details':'description','segment':'store_segment','storefront':'store_segment','section':'store_segment','retail_price':'price','customer_price':'price','cost':'supplier_rate','unit_cost':'supplier_rate','vendor':'supplier','weight_lb':'ship_weight_lb','length_in':'ship_length_in','width_in':'ship_width_in','height_in':'ship_height_in','company':'company_name','customer':'company_name','customer_name':'company_name','business_name':'company_name','name_customer':'company_name','phone':'phone_number','telephone':'phone_number','zip':'zip_code','postal_code':'zip_code','billing_email':'invoice_email','street':'address'}


def _guard(request):
    if not getattr(request.state,'auth_user',None):raise HTTPException(401,'Sign in required')
    if getattr(request.state,'auth_role',None)!='office_admin' or request.session.get('active_platform')!='pds':
        raise HTTPException(403,'PDS office administrator only')


def _folder(request):
    d=Path(request.app.state.data_dir)/'pds_import_staging';d.mkdir(parents=True,exist_ok=True)
    return d


def _stage_path(request,token):
    if not re.fullmatch(r'[a-f0-9]{32}',str(token)):raise HTTPException(422,'Invalid import token')
    return _folder(request)/(token+'.json')


def _write(path,data):
    path.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.NamedTemporaryFile(mode='w',encoding='utf-8',dir=path.parent,delete=False) as f:
        json.dump(data,f,ensure_ascii=False,indent=2);f.flush();os.fsync(f.fileno());tmp=f.name
    os.replace(tmp,path)


def _stage(request,token):
    path=_stage_path(request,token)
    if not path.is_file():raise HTTPException(404,'Import preview expired or not found')
    try: doc=json.loads(path.read_text(encoding='utf-8'))
    except (OSError,ValueError) as exc:raise HTTPException(503,'Import preview unavailable') from exc
    if doc.get('owner')!=str(request.state.auth_user.get('id')):raise HTTPException(403,'Not your import')
    if time.time()-doc.get('created_at',0)>86400:raise HTTPException(410,'Import preview expired; upload again')
    return path,doc


def _canonical(key):
    key=re.sub(r'[^a-z0-9]+','_',str(key).lower()).strip('_')
    return ALIASES.get(key,key)


def _rows_from_bytes(blob,filename):
    ext=Path(filename).suffix.lower()
    if ext in ('.csv','.tsv','.txt'):
        try: text=blob.decode('utf-8-sig')
        except UnicodeDecodeError:raise HTTPException(422,'CSV must use UTF-8 text')
        parsed=csv.DictReader(io.StringIO(text),delimiter='\t' if ext=='.tsv' or (ext=='.txt' and '\t' in text.partition('\n')[0]) else ',')
        if not parsed.fieldnames or len(parsed.fieldnames)>70:raise HTTPException(422,'CSV header missing or too wide')
        headers=[str(x or '').strip() for x in parsed.fieldnames]
        if len(set(headers))!=len(headers) or any(not x for x in headers):raise HTTPException(422,'CSV headers must be unique and nonblank')
        rows=[]
        for row in parsed:
            if len(rows)>=2500:raise HTTPException(413,'Import limit 2500 rows')
            if None in row:raise HTTPException(422,'CSV has extra columns in a row')
            item={h:str(row.get(h) or '').strip()[:2500] for h in headers}
            if any(item.values()):rows.append(item)
        return headers,rows
    if ext=='.json':
        try:
            obj=json.loads(blob.decode('utf-8-sig'))
            if isinstance(obj,dict):obj=obj.get('items',obj.get('rows'))
            if not isinstance(obj,list) or not obj or len(obj)>2500 or not all(isinstance(r,dict) for r in obj):raise ValueError('Expected a JSON array of objects')
            headers=list(dict.fromkeys(k for row in obj for k in row))
            if len(headers)>70 or any(not isinstance(h,str) or not h.strip() for h in headers):raise ValueError('Invalid JSON column names')
            rows=[{h:str(row.get(h) or '').strip()[:2500] for h in headers} for row in obj]
            return headers,[r for r in rows if any(r.values())]
        except (ValueError,UnicodeDecodeError,TypeError) as exc:raise HTTPException(422,'Invalid JSON list: '+str(exc)[:120]) from exc
    if ext=='.xlsx':
        try:from openpyxl import load_workbook
        except ImportError:raise HTTPException(503,'XLSX reader unavailable; export CSV')
        try:
            wb=load_workbook(io.BytesIO(blob),read_only=True,data_only=True)
            candidates=[]
            for sheet_candidate in wb.worksheets:
                first=next(sheet_candidate.iter_rows(max_row=1,values_only=True),None)
                columns={_canonical(str(v or '')) for v in first} if first else set()
                if {'manufacturer','part_number'} <= columns or 'company_name' in columns:
                    candidates.append(sheet_candidate)
            if len(candidates)>1:
                raise ValueError('Workbook contains multiple catalog tabs; import Commercial and Residential CSV files separately.')
            sheet=candidates[0] if candidates else wb.active
            sheet.reset_dimensions()
            iterator=sheet.iter_rows(values_only=True)
            top=next(iterator,None)
            if not top:raise ValueError('Empty worksheet')
            headers=[str(v or '').strip() for v in top]
            if len(headers)>70 or not all(headers) or len(headers)!=len(set(headers)):raise ValueError('Invalid column headers')
            rows=[]
            for vals in iterator:
                if len(rows)>=2500:raise ValueError('Import limit 2500 rows')
                item={h:str(vals[i]).strip()[:2500] if i<len(vals) and vals[i] is not None else '' for i,h in enumerate(headers)}
                if any(item.values()):rows.append(item)
            wb.close()
            return headers,rows
        except (ValueError,TypeError,IndexError,StopIteration) as exc:raise HTTPException(422,'Could not read XLSX: '+str(exc)[:100]) from exc
    raise HTTPException(422,'Upload CSV, TSV, TXT (tabular), XLSX, or JSON list')


def _mapping(headers,kind):
    out={};used=set()
    for header in headers:
        dest=_canonical(header)
        if dest in FIELDS[kind] and dest not in used:out[header]=dest;used.add(dest)
    return out


def _clean_row(row,mapping,kind):
    record={dest:str(row.get(src,'')).strip() for src,dest in mapping.items() if dest}
    if kind=='parts':
        if not record.get('manufacturer') or not (record.get('description') or record.get('name')):raise ValueError('Manufacturer and name/description required')
        record['description']=record.get('description') or record.get('name','')
        seg=record.get('store_segment','commercial').lower() or 'commercial'
        if seg not in ('commercial','residential','both'):raise ValueError('Invalid storefront section')
        record['store_segment']=seg
        category=record.get('category','')
        if category:
            from app.routers.pds_parts_store import CATEGORIES
            if category not in CATEGORIES:raise ValueError('Unknown category: '+category)
        # No SKU guesses. A source without manufacturer MPN is allowed only as a review record.
        if record.get('starting_quantity','') not in ('','0','0.0'):
            raise ValueError('Starting stock must be zero; use PDS inventory receiving for actual stock')
        record['starting_quantity']='0'
        for key in ('image_reference_url','source_url','product_url','image_url'):
            value=record.get(key,'')
            if value and not value.startswith('https://'):
                raise ValueError('Invalid external URL for '+key)
        for key in ('price','supplier_rate','core_charge','ship_weight_lb','ship_length_in','ship_width_in','ship_height_in'):
            raw=record.get(key,'')
            if raw:
                from decimal import Decimal,InvalidOperation
                try:d=Decimal(raw)
                except InvalidOperation:raise ValueError('Invalid '+key)
                if not d.is_finite() or d<0 or d>1000000 or d.as_tuple().exponent < -2:raise ValueError('Invalid '+key)
        for key in ('core_return_required','store_inquiry_only'):
            raw=record.get(key,'').lower()
            if raw not in ('','true','false','yes','no','1','0'):raise ValueError('Invalid '+key)
            record[key]=raw in ('true','yes','1')
        return record
    if not record.get('company_name'):raise ValueError('Customer/company name required')
    if record.get('email') and ('@' not in record['email'] or len(record['email'])>254):raise ValueError('Invalid customer email')
    return record


def _part_key(row):
    manufacturer=str(row.get('manufacturer') or '').strip().casefold()
    mpn=str(row.get('part_number') or '').strip().casefold()
    return ('mpn',manufacturer,mpn) if mpn else ('desc',manufacturer,str(row.get('description') or row.get('name') or '').strip().casefold())


def _customer_key(row):
    return str(row.get('company_name') or '').strip().casefold()


@router.get('')
def page(request:Request):
    _guard(request)
    return FileResponse(Path(request.app.state.project_root)/'static'/'pds_catalog_import.html',headers={'Cache-Control':'no-store','X-Robots-Tag':'noindex, nofollow'})


@router.post('/preview')
async def preview(request:Request,file:UploadFile=File(...),kind:str='parts'):
    _guard(request)
    if kind not in FIELDS:raise HTTPException(422,'Choose Parts or Customers')
    blob=await file.read(3*1024*1024+1)
    if not blob or len(blob)>3*1024*1024:raise HTTPException(413,'File limit 3 MB')
    headers,rows=_rows_from_bytes(blob,file.filename or '')
    if not rows:raise HTTPException(422,'No importable rows found')
    token=uuid.uuid4().hex
    doc={'kind':kind,'owner':str(request.state.auth_user.get('id')),'created_at':time.time(),'headers':headers,'rows':rows,'state':'preview'}
    _write(_stage_path(request,token),doc)
    auto=_mapping(headers,kind)
    return {'token':token,'kind':kind,'headers':headers,'fields':FIELDS[kind],'mapping':auto,'rows':rows[:100], 'total':len(rows),'note':'Preview only. Existing records unchanged.'}


class Commit(BaseModel):
    token:str
    mapping:dict[str,str]
    selected:list[int]=Field(default_factory=list,max_length=2500)
    confirm:bool=False
    overrides:dict[int,dict[str,str]]=Field(default_factory=dict)


class Analyze(BaseModel):
    token:str
    mapping:dict[str,str]
    overrides:dict[int,dict[str,str]]=Field(default_factory=dict)


def _corrected(doc,index,overrides):
    original=dict(doc['rows'][index]); edits=overrides.get(index,{})
    if len(edits)>70 or any(k not in doc['headers'] or not isinstance(v,str) or len(v)>2500 for k,v in edits.items()):
        raise HTTPException(422,'Invalid edited import row')
    original.update({k:v.strip() for k,v in edits.items()})
    return original


def _inspect(request,doc,mapping,overrides):
    kind=doc['kind']
    if not mapping or set(mapping)-set(doc['headers']) or len(mapping.values())!=len(set(mapping.values())) or set(mapping.values())-set(FIELDS[kind]):
        raise HTTPException(422,'Invalid import mapping')
    if any(not isinstance(i,int) or i<0 or i>=len(doc['rows']) for i in overrides):raise HTTPException(422,'Invalid row index')
    if kind=='parts':
        from app.routers import data
        current=data._read_json_file(data._parts_path(request),{'items':[]})
        if not isinstance(current,dict) or not isinstance(current.get('items'),list):raise HTTPException(503,'PDS parts catalog unavailable')
        known={_part_key(x) for x in current['items'] if isinstance(x,dict)}
        keyfn=_part_key
    else:
        current=request.app.state.crm_store.list_customers()
        known={_customer_key(x) for x in current if isinstance(x,dict)}
        keyfn=_customer_key
    statuses=[];counts={'new':0,'existing':0,'duplicate_in_upload':0,'invalid':0};seen=set()
    for i in range(len(doc['rows'])):
        try:
            row=_clean_row(_corrected(doc,i,overrides),mapping,kind);key=keyfn(row)
            if key in seen:state='duplicate_in_upload'
            elif key in known:state='existing'
            else:state='new'
            seen.add(key)
            status={'index':i,'state':state}
        except (ValueError,HTTPException) as exc:status={'index':i,'state':'invalid','issue':str(exc.detail if isinstance(exc,HTTPException) else exc)[:150]}
        counts[status['state']]+=1;statuses.append(status)
    return {'counts':counts,'rows':statuses,'total':len(statuses)}


@router.post('/analyze')
def analyze(request:Request,payload:Analyze):
    _guard(request)
    with LOCK:
        _,doc=_stage(request,payload.token)
        if doc['state']!='preview':raise HTTPException(409,'Preview already processed')
        return _inspect(request,doc,payload.mapping,payload.overrides)


@router.post('/commit')
def commit(request:Request,payload:Commit):
    _guard(request)
    if not payload.confirm:raise HTTPException(422,'Explicit approval required')
    with LOCK:
        path,doc=_stage(request,payload.token)
        if doc['state']=='completed':return {'duplicate':True,**doc['result']}
        if doc['state']!='preview':raise HTTPException(409,'Import requires review before retry')
        kind=doc['kind'];headers=doc['headers']
        if not payload.mapping or set(payload.mapping)-set(headers) or len(set(payload.mapping.values()))!=len(payload.mapping) or set(payload.mapping.values())-set(FIELDS[kind]):raise HTTPException(422,'Invalid column mapping')
        _inspect(request,doc,payload.mapping,payload.overrides)
        selected=payload.selected if payload.selected else list(range(len(doc['rows'])))
        if len(set(selected))!=len(selected) or any(i<0 or i>=len(doc['rows']) for i in selected):raise HTTPException(422,'Invalid row selection')
        accepted=[];bad=[]
        for i in selected:
            try:accepted.append((i,_clean_row(_corrected(doc,i,payload.overrides),payload.mapping,kind)))
            except ValueError as err:bad.append({'row':i+2,'issue':str(err)})
        if bad:return {'ready':False,'errors':bad[:50], 'message':'Fix invalid rows or deselect them before importing; no data changed.'}
        # Persist intent to avoid an ambiguous retry making duplicates.
        doc['state']='processing';_write(path,doc)
        added=skipped=0
        try:
            if kind=='parts':
                from app.routers import data
                catalog_path=data._parts_path(request)
                with LOCK:
                    current=data._read_json_file(catalog_path,{'items':[]})
                    if not isinstance(current,dict) or not isinstance(current.get('items'),list):raise RuntimeError('PDS catalog invalid')
                    rows=current['items'];known={_part_key(x) for x in rows if isinstance(x,dict)}
                    for _,row in accepted:
                        key=_part_key(row)
                        if key in known:skipped+=1;continue
                        from app.routers.data import PartPayload,_part_https_url,_core_amount
                        obj=PartPayload(**row)
                        new={'id':uuid.uuid4().hex,'item_type':'part','manufacturer':obj.manufacturer,'part_number':obj.part_number,'description':obj.description,'price':obj.price,'supplier_rate':obj.supplier_rate,'supplier':obj.supplier,'image_url':_part_https_url(obj.image_url) if obj.image_url else '', 'product_url':_part_https_url(obj.product_url) if obj.product_url else '', 'store_segment':row.get('store_segment','commercial'),'category':row.get('category',''),'opening_quantity':0,'core_return_required':obj.core_return_required,'core_charge':_core_amount(obj.core_charge),'store_inquiry_only':obj.store_inquiry_only or not bool(obj.part_number.strip())}
                        for field in ('ship_weight_lb','ship_length_in','ship_width_in','ship_height_in'):
                            val=getattr(obj,field,'')
                            if val not in ('',None):
                                from app.routers.data import _shipping_measurement
                                val=_shipping_measurement(val)
                            new[field]=val
                        if not new['part_number']:
                            new['store_inquiry_only']=True
                        new['starting_quantity']=0
                        for ref in ('list_price_reference','price_basis','image_reference_url','source_url','source_date','review_status','function','finish','notes'):
                            new[ref]=str(row.get(ref) or '')[:1500]
                        new['category']=row.get('category','')
                        rows.append(new);known.add(key);added+=1
                    _write(catalog_path,{'items':rows})
            else:
                store=request.app.state.crm_store
                existing=store.list_customers();known={_customer_key(x) for x in existing if isinstance(x,dict)}
                from app.routers.crm import CustomerCreate
                for _,row in accepted:
                    key=_customer_key(row)
                    if key in known:skipped+=1;continue
                    value=CustomerCreate(**row)
                    store.create_customer(value.model_dump() if hasattr(value,'model_dump') else value.dict())
                    known.add(key);added+=1
        except Exception as exc:
            doc['state']='needs_review';doc['error']='Partial write possible. Check imported records before retrying.';_write(path,doc)
            raise HTTPException(503,'Import interrupted; review imported records before retrying. Automatic retry disabled.') from exc
        doc['state']='completed';doc['result']={'added':added,'skipped_existing':skipped,'kind':kind,'selected':len(selected)};_write(path,doc)
        return doc['result']
