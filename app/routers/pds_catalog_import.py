"""PDS reviewed imports with durable provenance and reversible batch archiving.

Existing catalog entries are always skipped. Undo archives only unchanged,
unreferenced rows created by the selected batch; it never deletes part IDs.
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
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
from fastapi import APIRouter, HTTPException, Request, UploadFile, File
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from app.services.pds_catalog_guard import atomic_bytes, atomic_json, catalog_lock, durable_directory, json_bytes
from app.services.pds_roles import can_view_prices

router=APIRouter(prefix='/pds/import',tags=['PDS imports'])
LOCK=RLock()
FIELDS={
 'parts':('manufacturer','part_number','name','description','item_type','category','store_segment','price','supplier_rate','supplier','image_url','product_url','core_return_required','core_charge','store_inquiry_only','starting_quantity','list_price_reference','price_basis','image_reference_url','source_url','source_date','review_status','function','finish','notes','ship_weight_lb','ship_length_in','ship_width_in','ship_height_in','price_source_url','price_source_date','price_kind','price_unit','ship_profile','ship_profile_basis','verification_status'),
 'customers':('company_name','address','city','state','zip_code','phone_number','email','invoice_email','invoice_cc','notes'),
}
ALIASES={'brand':'manufacturer','mfg':'manufacturer','maker':'manufacturer','model':'part_number','model_number':'part_number','mpn':'part_number','manufacturer_part_number':'part_number','part':'part_number','sku':'part_number','item':'part_number','product_name':'name','item_name':'name','title':'name','details':'description','segment':'store_segment','storefront':'store_segment','section':'store_segment','retail_price':'price','customer_price':'price','cost':'supplier_rate','unit_cost':'supplier_rate','vendor':'supplier','weight_lb':'ship_weight_lb','length_in':'ship_length_in','width_in':'ship_width_in','height_in':'ship_height_in','company':'company_name','customer':'company_name','customer_name':'company_name','business_name':'company_name','name_customer':'company_name','phone':'phone_number','telephone':'phone_number','zip':'zip_code','postal_code':'zip_code','billing_email':'invoice_email','main_email':'invoice_email','quickbooks_email':'invoice_email','ap_email':'invoice_email','cc':'invoice_cc','cc_email':'invoice_cc','street':'address'}
REFERENCE_FIELDS = ('list_price_reference','price_basis','image_reference_url','source_url','source_date',
                    'review_status','function','finish','notes','price_source_url','price_source_date',
                    'price_kind','price_unit','ship_profile','ship_profile_basis','verification_status')
PRICE_UNITS = {'each','pair','set','kit','foot','inch','roll','box','case','pack','sheet','unknown'}
SHIP_PROFILES = {'hardware_small','lockset','closer','closer_arm','exit_device','power_hardware','quote_only'}
UNIT_ALIASES = {'ea':'each','ea.':'each','ft':'foot','ft.':'foot','feet':'foot','in':'inch','in.':'inch',
                'st':'set','st.':'set','bx':'box','bx.':'box','pr':'pair','pr.':'pair','pk':'pack'}
ARCHIVE_FIELDS = ('catalog_archived','catalog_archived_at','catalog_archive_batch_id','catalog_archive_reason')
DETAIL_REVIEW_SECONDS = 30 * 60
HISTORY_KINDS = {'parts':'Parts','customers':'Customers','vendors':'Suppliers',
                 'contacts':'Contacts','addresses':'Addresses','service_vendors':'Service vendors'}


def _guard(request):
    user=getattr(request.state,'auth_user',None)
    if not isinstance(user,dict) or not user.get('id'):raise HTTPException(401,'Sign in required')
    if (getattr(request.state,'auth_role',None)!='office_admin' or not can_view_prices(request)
            or request.session.get('active_platform')!='pds'):
        raise HTTPException(403,'PDS office administrator only')


def _root(request):
    configured = getattr(request.app.state, 'data_dir', None)
    if not configured:raise HTTPException(503,'Durable PDS data storage is not configured')
    root = Path(configured).resolve()
    durable_directory(root)
    return root


def _folder(request):
    d=_root(request)/'pds_import_staging';durable_directory(d)
    return d


def _stage_path(request,token):
    if not re.fullmatch(r'[a-f0-9]{32}',str(token)):raise HTTPException(422,'Invalid import token')
    return _folder(request)/(token+'.json')


def _write(path,data):
    atomic_json(path, data)


def _stage(request,token):
    path=_stage_path(request,token)
    if not path.is_file():raise HTTPException(404,'Import preview expired or not found')
    try: doc=json.loads(path.read_text(encoding='utf-8'))
    except (OSError,ValueError) as exc:raise HTTPException(503,'Import preview unavailable') from exc
    if doc.get('owner')!=str(request.state.auth_user.get('id')):raise HTTPException(403,'Not your import')
    if doc.get('state') == 'preview' and time.time()-doc.get('created_at',0)>7*86400:
        raise HTTPException(410,'Preview is over seven days old; upload again or restage its batch')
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
        item_type=record.get('item_type','part').strip().lower() or 'part'
        if item_type not in ('part','service'):raise ValueError('Item type must be part or service')
        record['item_type']=item_type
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
        for key in ('image_reference_url','source_url','product_url','image_url','price_source_url'):
            value=record.get(key,'')
            if value and not value.startswith('https://'):
                raise ValueError('Invalid external URL for '+key)
        for key in REFERENCE_FIELDS:
            if len(record.get(key,'')) > 1500:raise ValueError(key+' exceeds 1500 characters')
        for key,limit in (('manufacturer',140),('part_number',120),('description',400),('name',400)):
            if len(record.get(key,'')) > limit:raise ValueError(key+' exceeds '+str(limit)+' characters')
        unit=record.get('price_unit','').strip().lower()
        unit=UNIT_ALIASES.get(unit,unit)
        if unit and unit not in PRICE_UNITS:raise ValueError('Unknown price unit; use each, pair, set, kit, foot, inch, roll, box, case, pack, sheet or unknown')
        if 'price_unit' in record:record['price_unit']=unit
        profile=record.get('ship_profile','').strip().lower()
        if profile and profile not in SHIP_PROFILES:raise ValueError('Unknown shipping profile; use a supported profile or quote_only')
        if 'ship_profile' in record:record['ship_profile']=profile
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
    if record.get('invoice_email') or record.get('invoice_cc'):
        from app.services.pds_billing_import import parsed_fields
        try:
            record.update(parsed_fields(record.get('invoice_email', ''),record.get('invoice_cc', '')))
        except HTTPException as exc:
            raise ValueError(str(exc.detail)) from exc
    return record


def _part_key(row):
    manufacturer=str(row.get('manufacturer') or '').strip().casefold()
    mpn=str(row.get('part_number') or '').strip().casefold()
    return ('mpn',manufacturer,mpn) if mpn else ('desc',manufacturer,str(row.get('description') or row.get('name') or '').strip().casefold())


def _service_pack_key(row):
    # Supplier exports vary the spacing and punctuation of these manufacturer names.
    key = _part_key(row)
    if key[0] != "mpn":
        return key
    maker = re.sub(r"[^a-z0-9]", "", key[1])
    maker = {"internationaldoorclosersinc":"internationaldoorclosers", "beainc":"bea"}.get(maker, maker)
    return key[0], maker, key[2]


def _customer_key(row):
    return str(row.get('company_name') or '').strip().casefold()




def _now():
    return datetime.now(timezone.utc).isoformat()


def _uploader(request):
    """Snapshot only the authenticated user's safe display identity."""
    user=getattr(request.state,'auth_user',None) or {}
    return {'id':str(user.get('id') or '')[:200],
            'display_name':str(user.get('display_name') or user.get('name') or user.get('full_name') or user.get('username') or '').strip()[:200],
            'email':str(user.get('email') or '').strip()[:254]}


def _recorded_uploader(doc):
    recorded=doc.get('uploader')
    if isinstance(recorded,dict):
        return {key:str(recorded.get(key) or '') for key in ('id','display_name','email')}
    # Older batches recorded only an owner ID. Do not attribute them to the
    # administrator currently opening Import History or invent a name/email.
    return {'id':str(doc.get('owner') or ''),'display_name':'','email':''}


def _hash(blob):
    return hashlib.sha256(blob).hexdigest()


def _fingerprint(value):
    return _hash(json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False,
                            allow_nan=False).encode('utf-8'))


def _catalog_path(request):
    from app.routers.data import _parts_path
    return Path(_parts_path(request))


def _catalog(path):
    try:
        blob=path.read_bytes() if path.exists() else json_bytes({'items':[]})
        obj=json.loads(blob)
        if not isinstance(obj,dict) or not isinstance(obj.get('items'),list) or not all(isinstance(x,dict) for x in obj['items']):
            raise ValueError('Invalid parts document')
        ids=[str(x.get('id')) for x in obj['items'] if x.get('id')]
        if len(ids)!=len(set(ids)):raise ValueError('Duplicate part IDs')
        return obj,blob
    except (OSError,ValueError,TypeError) as exc:
        raise HTTPException(503,'PDS parts catalog requires review; no import changes made') from exc


def _batch_dir(request,batch_id):
    if not re.fullmatch(r'[a-f0-9]{32}',str(batch_id)):raise HTTPException(422,'Invalid batch ID')
    return _root(request)/'pds_import_batches'/batch_id


def _save_manifest(path,manifest):
    manifest['updated_at']=_now()
    manifest['integrity_sha256']=_fingerprint({k:v for k,v in manifest.items() if k!='integrity_sha256'})
    _write(path,manifest)


def _manifest(request,batch_id):
    folder=_batch_dir(request,batch_id);path=folder/'manifest.json'
    if not path.is_file():raise HTTPException(404,'Batch manifest unavailable; no parts changed')
    try:
        doc=json.loads(path.read_text(encoding='utf-8'))
        if doc.get('version')!=1 or doc.get('batch_id')!=batch_id or doc.get('kind') not in HISTORY_KINDS:
            raise ValueError('Invalid manifest identity')
        if doc.get('integrity_sha256')!=_fingerprint({k:v for k,v in doc.items() if k!='integrity_sha256'}):
            raise ValueError('Manifest checksum mismatch')
        before=(folder/'before-import.json').read_bytes()
        if _hash(before)!=doc['catalog_before_sha256']:raise ValueError('Backup checksum mismatch')
        prior=json.loads(before)
        if not isinstance(prior,dict) or not isinstance(prior.get('items'),list):raise ValueError('Invalid backup')
        prior_ids={str(r.get('id')) for r in prior['items'] if isinstance(r,dict) and r.get('id')}
        created=doc['created'];ids=[r['id'] for r in created]
        if not isinstance(created,list) or len(ids)!=len(set(ids)) or prior_ids.intersection(ids):
            raise ValueError('Created part proof invalid')
        if any(not re.fullmatch(r'[a-f0-9]{32}',r['id']) or not re.fullmatch(r'[a-f0-9]{64}',r['fingerprint']) for r in created):
            raise ValueError('Created part proof invalid')
        return path,doc
    except (OSError,ValueError,KeyError,TypeError) as exc:
        raise HTTPException(503,'Batch manifest or backup requires review; no parts changed') from exc


def _removable_parts(doc):
    return doc.get('kind')=='parts' and doc.get('history_only') is not True


def _removable_batch(doc):
    return _removable_parts(doc) or doc.get('kind')=='vendors'


def _batch_snapshot(request,doc):
    if doc.get('kind')=='vendors':
        from app.services.pds_supplier_archive import snapshot
        return snapshot(request)
    return _catalog(_catalog_path(request))


def _batch_json(doc,value):
    return value['items'] if doc.get('kind')=='vendors' else value


def _batch_target(request,doc):
    if doc.get('kind')=='vendors':
        from app.services.pds_supplier_archive import path
        return path(request)
    return _catalog_path(request)


def _archive_keys(doc):
    if doc.get('kind')=='vendors':
        from app.services.pds_supplier_archive import ARCHIVE_FIELDS as fields
        return fields
    return ARCHIVE_FIELDS


def _summary(doc):
    parts=_removable_parts(doc);removable=_removable_batch(doc)
    result=doc.get('result') or {}
    return {**{k:doc.get(k) for k in ('batch_id','kind','source','created_at','updated_at','state','result','last_action')},
            'uploader':_recorded_uploader(doc),'uploaded_at':doc.get('uploaded_at') or '',
            'removal_supported':removable,'history_only':not removable,
            'can_undo':removable and doc.get('state')=='completed' and result.get('added',0)>len(doc.get('archived_fingerprints',{})),
            'can_restore':removable and doc.get('state')=='completed' and bool(doc.get('archived_fingerprints')),
            'can_restage':parts and doc.get('state')=='completed',
            'removal_note':('Removal archives only unchanged, unused '+('suppliers' if doc.get('kind')=='vendors' else 'parts')+' created by this upload; existing, edited and used records are protected.'
                            if removable else 'History only. Batch removal is unavailable for this upload; existing records and links are retained.'),
            'recovery_issue':doc.get('recovery_issue','')}


def _complete_pending(path,doc,*,applied,recovered=False):
    pending=doc.pop('pending')
    pending['status']='applied' if applied else 'not_applied'
    pending['completed_at']=_now();pending['recovered']=recovered
    doc.setdefault('operations',[]).append(pending)
    if applied:
        doc['archived_fingerprints']=pending.get('archive_fingerprints_after',doc.get('archived_fingerprints',{}))
        doc['last_action']=pending['action']
        doc['state']='completed'
        if pending['action']=='import':doc['result']=pending['result']
    elif pending['action']=='import':doc['state']='not_applied'
    else:doc['state']='completed'
    doc.pop('recovery_issue',None)
    doc.pop('action_preview',None)
    doc.pop('detail_review',None)
    _save_manifest(path,doc)
    return pending


def _recover(request,path,doc,current,blob):
    pending=doc.get('pending')
    if not pending:return
    try:
        backup_name=pending['before_backup']
        if Path(backup_name).name!=backup_name:raise ValueError('Invalid recovery backup')
        backup=(path.parent/backup_name).read_bytes()
        if _hash(backup)!=pending['before_sha256']:raise ValueError('Recovery backup checksum mismatch')
        rows={str(x.get('id')):x for x in current['items']}
        matches_after=all(r['id'] in rows and _fingerprint(rows[r['id']])==r['after_fingerprint'] for r in pending['rows'])
        matches_before=all((r['id'] not in rows if r['before_fingerprint'] is None else
                            r['id'] in rows and _fingerprint(rows[r['id']])==r['before_fingerprint']) for r in pending['rows'])
        # Exact file digest handles zero-row imports; row proof also tolerates unrelated later writes.
        if _hash(blob)==pending['after_sha256'] or (pending['rows'] and matches_after):
            _complete_pending(path,doc,applied=True,recovered=True)
        elif _hash(blob)==pending['before_sha256'] or (pending['rows'] and matches_before):
            _complete_pending(path,doc,applied=False,recovered=True)
        else:
            doc['state']='needs_review';doc['recovery_issue']='Interrupted batch has changed rows; no automatic changes were made.'
            _save_manifest(path,doc)
    except (OSError,ValueError,KeyError,TypeError) as exc:
        raise HTTPException(503,'Batch recovery proof unavailable; no parts changed') from exc


def _selection(doc,selected,*,allow_empty=False):
    chosen=list(range(len(doc['rows']))) if selected is None else list(selected)
    if not chosen and not allow_empty:raise HTTPException(422,'Select at least one row; an empty selection imports nothing')
    if len(chosen)!=len(set(chosen)) or any(isinstance(i,bool) or not isinstance(i,int) or i<0 or i>=len(doc['rows']) for i in chosen):
        raise HTTPException(422,'Invalid row selection')
    return sorted(chosen)


def _review_digest(doc,mapping,overrides,selected):
    return _fingerprint({'mapping':mapping,'overrides':overrides,'selected':_selection(doc,selected,allow_empty=True)})


def _review_flags(row):
    flags=[]
    if row.get('price','') in ('',None):flags.append('selling_price_unknown')
    if row.get('supplier_rate','') in ('',None):flags.append('supplier_cost_unknown')
    status=' '.join(str(row.get(k) or '') for k in ('review_status','verification_status','notes'))
    if not row.get('part_number') or re.search(r'family|series_reference|profile_reference|unverified|configuration_review',status,re.I):
        flags.append('configuration_review')
    if row.get('price') and row.get('price_unit','') in ('','unknown'):flags.append('price_unit_review')
    return flags


def _part_record(row,batch_id):
    from app.routers.data import PartPayload,_part_https_url,_core_amount,_shipping_measurement
    obj=PartPayload(**row)
    new={'id':uuid.uuid4().hex,'item_type':obj.item_type,'manufacturer':obj.manufacturer,'part_number':obj.part_number,
         'name':str(row.get('name') or ''),'description':obj.description,'price':obj.price,'supplier_rate':obj.supplier_rate,'supplier':obj.supplier,
         'image_url':_part_https_url(obj.image_url) if obj.image_url else '',
         'product_url':_part_https_url(obj.product_url) if obj.product_url else '',
         'store_segment':row.get('store_segment','commercial'),'category':row.get('category',''),
         'opening_quantity':0,'starting_quantity':0,'core_return_required':obj.core_return_required,
         'core_charge':_core_amount(obj.core_charge),'store_inquiry_only':obj.store_inquiry_only or not bool(obj.part_number.strip()),
         'import_batch_id':batch_id,'imported_at':_now()}
    for field in ('ship_weight_lb','ship_length_in','ship_width_in','ship_height_in'):
        value=getattr(obj,field,'');new[field]=_shipping_measurement(value) if value not in ('',None) else ''
    for field in REFERENCE_FIELDS:new[field]=str(row.get(field) or '')
    return new


def _stage_response(token,doc):
    return {'token':token,'kind':doc['kind'],'headers':doc['headers'],'fields':FIELDS[doc['kind']],
            'mapping':_mapping(doc['headers'],doc['kind']),'rows':doc['rows'],'total':len(doc['rows']),
            'source':doc.get('source',{}),'state':doc['state'],
            'note':'Review every selected row. Matching records are skipped. Parts imports can be archived and restored by batch.'}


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
    filename=Path((file.filename or 'upload.csv').replace('\\','/')).name[:240]
    return _stage_preview(request, kind, filename, blob)


def _stage_preview(request, kind, filename, blob, *, service_pack=False):
    headers,rows=_rows_from_bytes(blob,filename)
    if not rows:raise HTTPException(422,'No importable rows found')
    token=uuid.uuid4().hex
    doc={'kind':kind,'owner':str(request.state.auth_user.get('id')),'uploader':_uploader(request),
         'uploaded_at':_now(),'created_at':time.time(),
         'headers':headers,'rows':rows,'state':'preview',
         'source':{'filename':filename,'sha256':_hash(blob),'bytes':len(blob),'rows':len(rows)}}
    if service_pack:
        doc['service_pack'] = True
    # The original upload and normalized staging record persist on the application data disk.
    atomic_bytes(_folder(request)/(token+'.upload'),blob)
    _write(_stage_path(request,token),doc)
    return _stage_response(token,doc)


@router.post('/commercial-service-parts')
def preview_service_parts(request: Request):
    _guard(request)
    source = Path(__file__).resolve().parents[1] / "assets" / "commercial-service-parts.csv"
    return _stage_preview(request, "parts", source.name, source.read_bytes(), service_pack=True)


@router.get('/desktop-item-comparison')
def compare_desktop_items(request: Request, q: str = ""):
    _guard(request)
    from app.services import pds_desktop_directory as directory, pds_desktop_items as items
    try:
        with directory.profile(request, require_catalog=False) as (_, record):
            catalog = items.status(record)
    except HTTPException as exc:
        if exc.status_code != 409:
            raise
        catalog = {}
    if not catalog.get("run"):
        return {"synced": False, "rows": []}
    parts, _ = _catalog(_catalog_path(request))
    by_code = {}
    for part in parts["items"]:
        code = items.key(part.get("part_number"))
        if code and not part.get("catalog_archived"):
            by_code.setdefault(code, []).append(part)
    rows = items.search(request, q[:160], "line", catalog["run"])
    codes = {items.key(row["part"]) for row in rows if row["part"]}
    repeated = set()
    if codes:
        marks = ",".join("?" for _ in codes)
        with directory.connection(request) as db:
            repeated = {row[0] for row in db.execute(
                f"SELECT part_key FROM desktop_items WHERE run=? AND category='line' AND part_key IN ({marks}) "
                "GROUP BY part_key HAVING COUNT(*)>1", (catalog["run"], *codes))}
    result = []
    for row in rows:
        matches = by_code.get(items.key(row["part"]), [])
        result.append({"name": row["name"], "mpn": row["part"],
                       "match": ("No manufacturer number" if not row["part"] else "Multiple QuickBooks items" if items.key(row["part"]) in repeated
                                 else "Missing from PDS" if not matches
                                 else "Multiple PDS matches" if len(matches)>1 else "Matching part number")})
    return {"synced": True, "updated": catalog.get("updated_at"), "count": catalog.get("count"), "rows": result}


@router.get('/staged/{token}')
def staged(request:Request,token:str):
    _guard(request)
    _,doc=_stage(request,token)
    if doc['state']!='preview':raise HTTPException(409,'This preview was processed; open its import batch')
    return _stage_response(token,doc)


class Commit(BaseModel):
    token:str
    mapping:dict[str,str]
    selected:list[int]|None=Field(default=None,max_length=2500)
    confirm:bool=False
    review_token:str=''
    overrides:dict[int,dict[str,str]]=Field(default_factory=dict)


class Analyze(BaseModel):
    token:str
    mapping:dict[str,str]
    selected:list[int]|None=Field(default=None,max_length=2500)
    overrides:dict[int,dict[str,str]]=Field(default_factory=dict)


class BatchConfirm(BaseModel):
    preview_token:str
    confirm:bool=False
    confirmation_text:str=Field(default='',max_length=100)


class BatchReview(BaseModel):
    review_token:str=Field(default='',max_length=100)


def _corrected(doc,index,overrides):
    original=dict(doc['rows'][index]);edits=overrides.get(index,{})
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
        keyfn = _service_pack_key if doc.get('service_pack') else _part_key
        current,_=_catalog(_catalog_path(request));known={keyfn(x):x for x in current['items']}
    else:
        known={_customer_key(x):x for x in request.app.state.crm_store.list_customers() if isinstance(x,dict)};keyfn=_customer_key
    statuses=[];counts={'new':0,'existing':0,'duplicate_in_upload':0,'invalid':0};seen=set()
    for i in range(len(doc['rows'])):
        try:
            row=_clean_row(_corrected(doc,i,overrides),mapping,kind);key=keyfn(row)
            state='duplicate_in_upload' if key in seen else 'existing' if key in known else 'new';seen.add(key)
            status={'index':i,'state':state,'values':row,'review_flags':_review_flags(row) if kind=='parts' else []}
            if key in known and known[key].get('catalog_archived') is True:
                status['issue']='Matching part is archived. Restore its original batch to reactivate it.'
                status['existing_archived']=True
        except (ValueError,HTTPException) as exc:
            status={'index':i,'state':'invalid','issue':str(exc.detail if isinstance(exc,HTTPException) else exc)[:200]}
        counts[status['state']]+=1;statuses.append(status)
    return {'counts':counts,'rows':statuses,'total':len(statuses)}


@router.post('/analyze')
def analyze(request:Request,payload:Analyze):
    _guard(request)
    with LOCK,catalog_lock(_catalog_path(request)):
        path,doc=_stage(request,payload.token)
        if doc['state']!='preview':raise HTTPException(409,'Preview already processed')
        result=_inspect(request,doc,payload.mapping,payload.overrides)
        selected=_selection(doc,payload.selected,allow_empty=True)
        selected_counts={k:0 for k in result['counts']}
        for row in result['rows']:
            if row['index'] in selected:selected_counts[row['state']]+=1
        token=uuid.uuid4().hex
        doc['review']={'token':token,'digest':_review_digest(doc,payload.mapping,payload.overrides,payload.selected),'at':_now()}
        _write(path,doc)
        result.update(review_token=token,selected_counts=selected_counts,selected_total=len(selected))
        return result


def _commit_parts(request,stage_path,stage,payload,accepted,selected):
    catalog_path=_catalog_path(request);current,before=_catalog(catalog_path)
    from app.services.pds_supplier_archive import validate_references
    source=stage.get('source') or {};upload=_folder(request)/(payload.token+'.upload')
    try:
        original_upload=upload.read_bytes()
        if not source.get('filename') or _hash(original_upload)!=source.get('sha256'):
            raise ValueError('Source provenance missing or changed')
    except (OSError,ValueError) as exc:
        raise HTTPException(410,'Original upload is unavailable or predates batch tracking; upload the source file again') from exc
    batch_id=uuid.uuid4().hex;folder=_batch_dir(request,batch_id)
    keyfn = _service_pack_key if stage.get('service_pack') else _part_key
    known={keyfn(row) for row in current['items']};created=[];new_rows=[];skipped=0
    # Validate every selected record completely before any catalog write.
    for index,row in accepted:
        key=keyfn(row)
        if key in known:skipped+=1;continue
        new=_part_record(row,batch_id);known.add(key);new_rows.append(new)
        created.append({'id':new['id'],'fingerprint':_fingerprint(new),'row_index':index,
                        **{k:new[k] for k in ('manufacturer','part_number','description')}})
    validate_references(request,new_rows)
    result={'added':len(new_rows),'skipped_existing':skipped,'kind':'parts','selected':len(selected),'batch_id':batch_id}
    after={**current,'items':current['items']+new_rows}
    if folder.exists():raise HTTPException(409,'Batch identifier collision; retry review')
    durable_directory(folder)
    atomic_bytes(folder/'before-import.json',before)
    source_doc={'kind':'parts','headers':stage['headers'],'rows':stage['rows'],'source':stage.get('source',{}),
                'approved_mapping':payload.mapping,'approved_overrides':payload.overrides,'selected':selected}
    source_blob=json_bytes(source_doc);atomic_bytes(folder/'source.json',source_blob)
    atomic_bytes(folder/'source.upload',original_upload)
    pending={'operation_id':uuid.uuid4().hex,'action':'import','created_at':_now(),'actor':_recorded_uploader(stage),'before_backup':'before-import.json',
             'before_sha256':_hash(before),'after_sha256':_hash(json_bytes(after)),
             'rows':[{'id':r['id'],'before_fingerprint':None,'after_fingerprint':_fingerprint(r)} for r in new_rows],
             'result':result,'archive_fingerprints_after':{}}
    manifest={'version':1,'batch_id':batch_id,'kind':'parts','owner':stage['owner'],
              'uploader':_recorded_uploader(stage),'uploaded_at':stage.get('uploaded_at') or '', 'created_at':_now(),
              'created_epoch':time.time(),'source':stage.get('source',{}),'stage_token':payload.token,
              'source_document_sha256':_hash(source_blob),'state':'prepared','created':created,
              'catalog_before_sha256':_hash(before),'result':result,'operations':[],'pending':pending,'archived_fingerprints':{}}
    manifest_path=folder/'manifest.json';_save_manifest(manifest_path,manifest)
    stage.update(state='processing',batch_id=batch_id);_write(stage_path,stage)
    try:
        _write(catalog_path,after)
        _complete_pending(manifest_path,manifest,applied=True)
        stage.update(state='completed',result=result);_write(stage_path,stage)
        return result
    except Exception as exc:
        # Do not roll back over another writer or lose the durable intent. Recovery
        # compares catalog fingerprints and finalizes the already-applied result.
        raise HTTPException(503,'Import was interrupted. Open Import Batches or retry this reviewed import to recover its recorded result.') from exc


def _commit_customers(request,stage_path,stage,payload,accepted,selected):
    """Record durable customer upload history without changing CRM lifecycle.

    CRM writes remain insert-only. A partial or uncertain customer import is
    recorded for review and never automatically replayed or batch-removed.
    """
    store=request.app.state.crm_store
    current=[row for row in store.list_customers() if isinstance(row,dict)]
    known={_customer_key(row) for row in current};planned=[];skipped=0
    from app.routers.crm import CustomerCreate
    for index,row in accepted:
        key=_customer_key(row)
        if key in known:skipped+=1;continue
        value=CustomerCreate(**row)
        planned.append((index,value.model_dump() if hasattr(value,'model_dump') else value.dict()))
        known.add(key)
    source=stage.get('source') or {}
    try:
        upload=(_folder(request)/(payload.token+'.upload')).read_bytes()
        if not source.get('filename') or _hash(upload)!=source.get('sha256'):raise ValueError('Source changed')
    except (OSError,ValueError) as exc:
        raise HTTPException(410,'Original upload is unavailable; upload the customer source file again') from exc
    batch_id=uuid.uuid4().hex;folder=_batch_dir(request,batch_id)
    if folder.exists():raise HTTPException(409,'Batch identifier collision; retry review')
    durable_directory(folder)
    before=json_bytes({'items':current});atomic_bytes(folder/'before-import.json',before)
    source_doc={'kind':'customers','headers':stage['headers'],'rows':stage['rows'],'source':source,
                'approved_mapping':payload.mapping,'approved_overrides':payload.overrides,'selected':selected}
    source_blob=json_bytes(source_doc);atomic_bytes(folder/'source.json',source_blob)
    atomic_bytes(folder/'source.upload',upload)
    result={'added':0,'skipped_existing':skipped,'kind':'customers','selected':len(selected),'batch_id':batch_id}
    manifest={'version':1,'batch_id':batch_id,'kind':'customers','owner':stage['owner'],
              'uploader':_recorded_uploader(stage),'uploaded_at':stage.get('uploaded_at') or '',
              'created_at':_now(),'created_epoch':time.time(),'source':source,'stage_token':payload.token,
              'source_document_sha256':_hash(source_blob),'catalog_before_sha256':_hash(before),
              'state':'processing','created':[],'result':result,'operations':[]}
    manifest_path=folder/'manifest.json';_save_manifest(manifest_path,manifest)
    stage.update(state='processing',batch_id=batch_id);_write(stage_path,stage)
    try:
        for index,value in planned:
            # Persist intent before CRM's individual write. An interruption in
            # the write/result gap remains explicit rather than inventing counts.
            manifest['pending_customer']={'row_index':index,'company_name':value.get('company_name','')}
            _save_manifest(manifest_path,manifest)
            created=store.create_customer(value)
            if not isinstance(created,dict) or not re.fullmatch(r'[a-f0-9]{32}',str(created.get('id') or '')):
                raise ValueError('CRM did not return a verifiable created customer ID')
            manifest['created'].append({'id':created['id'],'fingerprint':_fingerprint(created),'row_index':index,
                                        'company_name':created.get('company_name',''),'description':created.get('company_name','')})
            result['added']+=1;manifest.pop('pending_customer',None);_save_manifest(manifest_path,manifest)
        manifest.update(state='completed',last_action='import')
        manifest['operations'].append({'operation_id':uuid.uuid4().hex,'action':'import','status':'applied',
                                       'actor':_recorded_uploader(stage),'completed_at':_now(),'result':dict(result)})
        _save_manifest(manifest_path,manifest)
        stage.update(state='completed',result=result);_write(stage_path,stage)
        return result
    except Exception as exc:
        manifest.update(state='needs_review',recovery_issue='Customer import was interrupted. Counts show confirmed additions; inspect CRM before another import. Customer batch removal is unavailable.')
        _save_manifest(manifest_path,manifest)
        stage.update(state='needs_review',result=result);_write(stage_path,stage)
        raise HTTPException(503,'Customer import interrupted. Its upload history and confirmed additions were retained; review CRM before retrying.') from exc


@router.post('/commit')
def commit(request:Request,payload:Commit):
    _guard(request)
    if not payload.confirm:raise HTTPException(422,'Explicit approval required')
    with LOCK,catalog_lock(_catalog_path(request)):
        path,doc=_stage(request,payload.token)
        if doc['state']=='completed':return {'duplicate':True,**doc['result']}
        if doc.get('batch_id') and doc['state']=='processing':
            mp,manifest=_manifest(request,doc['batch_id'])
            if manifest['kind']=='customers':
                if manifest['state']=='completed':
                    doc.update(state='completed',result=manifest['result']);_write(path,doc)
                    return {'duplicate':True,'recovered':True,**manifest['result']}
                raise HTTPException(409,'Customer import requires CRM review; it will not be replayed automatically')
            current,blob=_catalog(_catalog_path(request));_recover(request,mp,manifest,current,blob)
            if manifest['state']=='completed':
                doc.update(state='completed',result=manifest['result']);_write(path,doc)
                return {'duplicate':True,'recovered':True,**manifest['result']}
            if manifest['state']=='not_applied':
                doc.update(state='preview');doc.pop('review',None);doc.pop('batch_id',None);_write(path,doc)
                raise HTTPException(409,'Interrupted import made no catalog change. Check Matches again before importing.')
            raise HTTPException(409,'Interrupted batch requires review; no additional parts imported')
        if doc['state']!='preview':raise HTTPException(409,'Import requires review before retry')
        review=doc.get('review') or {}
        if not review or (payload.review_token and payload.review_token!=review.get('token')) or review.get('digest')!=_review_digest(doc,payload.mapping,payload.overrides,payload.selected):
            raise HTTPException(409,'Check Matches for this exact mapping, edits and selection before approval')
        _inspect(request,doc,payload.mapping,payload.overrides)
        selected=_selection(doc,payload.selected);accepted=[];bad=[]
        for i in selected:
            try:accepted.append((i,_clean_row(_corrected(doc,i,payload.overrides),payload.mapping,doc['kind'])))
            except ValueError as exc:bad.append({'row':i+2,'issue':str(exc)})
        if bad:return {'ready':False,'errors':bad[:50],'message':'Correct or deselect invalid rows; nothing imported.'}
        if doc['kind']=='parts':return _commit_parts(request,path,doc,payload,accepted,selected)
        return _commit_customers(request,path,doc,payload,accepted,selected)


def _references(request,created):
    """Conservative persisted-reference search; uncertainty protects every row.

    IDs are recognized anywhere (including dictionary keys used by van stock).
    MPN-only legacy lines are recognized in part/item/description fields. Imports,
    their backups and the master catalog itself are deliberately not usage proof.
    """
    # Parse the authoritative stock and van ledgers with their own validators,
    # so valid JSON with an invalid ledger shape does not look like "no usage".
    from app.routers.data import _pds_stock_balances
    _pds_stock_balances(request)
    root=_root(request);ids={r['id'] for r in created};reasons={i:[] for i in ids}
    by_number={}
    for row in created:
        number=str(row.get('part_number') or '').strip().casefold()
        if number:by_number.setdefault(number,set()).add(row['id'])
    text_numbers=[re.escape(number) for number in sorted(by_number,key=len,reverse=True) if len(number)>=4]
    number_pattern=re.compile(r'(?<![a-z0-9])(?:'+'|'.join(text_numbers)+r')(?![a-z0-9])') if text_numbers else None
    part_fields={'part_number','partnumber','mpn','sku','item','item_number','item_code','part','part_code','product_code','description','part_description'}
    excluded={'pds_import_batches','pds_import_staging','backups','.git'}
    paths=[];total=0;catalog_path=_catalog_path(request).resolve()
    for directory,dirs,names in os.walk(root):
        dirs[:]=[name for name in dirs if name not in excluded and not name.startswith('.')]
        for name in names:
            path=Path(directory)/name;relative=path.relative_to(root)
            if name.startswith('.') or path.resolve()==catalog_path:continue
            if path.suffix.lower() not in ('.json','.jsonl','.csv'):continue
            if path.suffix.lower()=='.csv' and not re.search(r'job|order|quote|invoice|purchase|estimate|parts|material',str(relative),re.I):continue
            if 'backup' in name.lower() or '.bak' in name.lower():continue
            paths.append(path)
    paths.sort()
    if len(paths)>5000:raise HTTPException(409,'Reference check is too large; no batch parts can be archived until reviewed')
    for path in paths:
        label=str(path.relative_to(root));hits=set()
        try:
            before=path.stat();total+=before.st_size
            if path.is_symlink() or before.st_size>50*1024*1024 or total>200*1024*1024:raise ValueError('Reference source requires review')
            text=path.read_text(encoding='utf-8-sig');after=path.stat()
            if (before.st_ino,before.st_mtime_ns,before.st_size)!=(after.st_ino,after.st_mtime_ns,after.st_size):raise ValueError('Reference source changed')
            if path.suffix.lower()=='.csv':value=list(csv.DictReader(io.StringIO(text)))
            elif path.suffix.lower()=='.jsonl':value=[json.loads(line) for line in text.splitlines() if line.strip()]
            else:value=json.loads(text)
            if not isinstance(value,(dict,list)):raise ValueError('Invalid reference document')
            # UUID-shaped part IDs can also occur in free-form legacy notes.
            hits.update(ids.intersection(re.findall(r'(?<![a-f0-9])[a-f0-9]{32}(?![a-f0-9])',text.lower())))
            stack=[('',value)]
            while stack:
                field,item=stack.pop()
                if isinstance(item,dict):
                    for key,val in item.items():
                        if str(key) in ids:hits.add(str(key))
                        stack.append((re.sub(r'[^a-z0-9]+','_',str(key).lower()).strip('_'),val))
                elif isinstance(item,list):stack.extend((field,val) for val in item)
                elif isinstance(item,str):
                    if item.strip() in ids:hits.add(item.strip())
                    if field in part_fields:
                        normalized=item.strip().casefold()
                        hits.update(by_number.get(normalized,()))
                        if field in ('description','part_description') and number_pattern:
                            for match in number_pattern.finditer(normalized):hits.update(by_number[match.group(0)])
        except (OSError,UnicodeError,ValueError,TypeError,csv.Error) as exc:
            raise HTTPException(409,'Cannot verify part references in '+label+'; batch undo is paused') from exc
        for part_id in hits:
            if len(reasons[part_id])<6:reasons[part_id].append('Referenced in '+label)
    return reasons


def _action_rows(request,doc,current,action):
    rows={str(r.get('id')):r for r in current['items']};out=[]
    supplier=doc.get('kind')=='vendors';label='Supplier' if supplier else 'Part'
    archived_key,_,batch_key,_=_archive_keys(doc)
    references={};reference_issue=''
    if action=='undo' or supplier:
        try:
            if supplier:
                from app.services.pds_supplier_archive import references as supplier_references
                references=supplier_references(request,doc['created'])
            else:references=_references(request,doc['created'])
        except HTTPException as exc:reference_issue=str(exc.detail)
    archived=doc.get('archived_fingerprints',{})
    for proof in doc['created']:
        row=rows.get(proof['id']);reasons=[];status='eligible'
        if row is None:status='missing';reasons=[label+' is missing; nothing will be recreated or removed']
        elif action=='undo':
            if row.get(archived_key) is True:status='already_archived';reasons=[label+' is already archived']
            elif (not supplier and row.get('import_batch_id')!=doc['batch_id']) or _fingerprint(row)!=proof['fingerprint']:
                status='protected';reasons=[label+' changed after import']
            else:
                reasons.extend(references.get(proof['id'],[]))
                if reference_issue:reasons.append(reference_issue)
                if reasons:status='protected'
        elif row.get(archived_key) is not True:status='already_active';reasons=[label+' is already active']
        elif row.get(batch_key)!=doc['batch_id'] or archived.get(proof['id'])!=_fingerprint(row):
            status='protected';reasons=['Archived '+label.lower()+' was changed or belongs to another archive action']
        elif supplier:
            reasons.extend(references.get(proof['id'],[]))
            if reference_issue:reasons.append(reference_issue)
            if reasons:status='protected'
        if supplier and row is not None and status=='eligible':
            name=' '.join(str(row.get('name') or '').split()).casefold()
            if name and any(str(other.get('id'))!=proof['id'] and
                            ' '.join(str(other.get('name') or '').split()).casefold()==name
                            for other in current['items']):
                status='protected';reasons=['Supplier name matches another saved supplier; review the identities before changing this upload']
        out.append({**{k:proof.get(k,'') for k in ('id','manufacturer','part_number','description','name')},'state':status,'reasons':reasons,
                    'fingerprint':_fingerprint(row) if row else None})
    return out


def _action_digest(action,rows):
    return _fingerprint({'action':action,'rows':rows})


def _read_only_history_status(path,doc):
    if not _removable_parts(doc) and doc.get('state') in ('prepared','processing'):
        label=HISTORY_KINDS.get(doc.get('kind'),'Data')
        doc.update(state='needs_review',recovery_issue=label+' import was interrupted. Counts show confirmed additions; inspect the saved records before another import. Batch removal is unavailable for this upload.')
        _save_manifest(path,doc)


def _parts_batch_only(doc):
    if not _removable_parts(doc):
        raise HTTPException(409,'These upload records are history only. Batch removal and restore require a reversible Parts upload; no records changed.')


def _reversible_batch_only(doc):
    if not _removable_batch(doc):
        raise HTTPException(409,'These upload records are history only. Removal and restoration are available for Parts and Parts Suppliers uploads; no records changed.')


def _removal_confirmation(batch_id):
    return 'REMOVE '+batch_id[:8]


@router.get('/batches')
def list_batches(request:Request):
    _guard(request);folder=_root(request)/'pds_import_batches';items=[]
    with LOCK,catalog_lock(_catalog_path(request)):
        current=blob=None
        for directory in sorted(folder.iterdir(),reverse=True) if folder.exists() else []:
            if not directory.is_dir() or not re.fullmatch(r'[a-f0-9]{32}',directory.name):continue
            try:
                path,doc=_manifest(request,directory.name)
                if _removable_batch(doc):
                    if doc.get('kind')=='vendors':
                        destination,destination_blob=_batch_snapshot(request,doc)
                        _recover(request,path,doc,destination,destination_blob)
                        if doc.get('state') in ('prepared','processing'):_read_only_history_status(path,doc)
                    else:
                        if current is None:current,blob=_catalog(_catalog_path(request))
                        _recover(request,path,doc,current,blob)
                else:_read_only_history_status(path,doc)
                items.append(_summary(doc))
            except HTTPException as exc:
                items.append({'batch_id':directory.name,'state':'unavailable','issue':str(exc.detail)})
    items.sort(key=lambda x:str(x.get('created_at') or ''),reverse=True)
    return {'items':items,'note':'Import History records all Data Import uploads. Parts and Parts Suppliers uploads can be archived and restored while preserving IDs; other entries have read-only history.'}


@router.get('/batches/{batch_id}')
def batch_detail(request:Request,batch_id:str):
    _guard(request)
    with LOCK,catalog_lock(_catalog_path(request)):
        path,doc=_manifest(request,batch_id)
        if not _removable_batch(doc):
            _read_only_history_status(path,doc)
            return {**_summary(doc),'created':[{**row,'state':'recorded','changed':None} for row in doc['created']],
                    'operations':doc.get('operations',[]),'review_token':''}
        current,blob=_batch_snapshot(request,doc);_recover(request,path,doc,current,blob)
        if doc.get('state') in ('prepared','processing'):_read_only_history_status(path,doc)
        by_id={str(r.get('id')):r for r in current['items']}
        archived_key=_archive_keys(doc)[0]
        rows=[]
        for proof in doc['created']:
            item=by_id.get(proof['id']);state='missing' if item is None else 'archived' if item.get(archived_key) is True else 'active'
            rows.append({**proof,'state':state,'changed':bool(item and not item.get(archived_key) and _fingerprint(item)!=proof['fingerprint'])})
        token=uuid.uuid4().hex
        doc['detail_review']={'token':token,'owner':str(request.state.auth_user.get('id')),
                              'created_at':_now(),'created_epoch':time.time()}
        _save_manifest(path,doc)
        return {**_summary(doc),'created':rows,'operations':doc.get('operations',[]),'review_token':token}


def _preview_action(request,batch_id,action,review_token=''):
    _guard(request)
    with LOCK,catalog_lock(_catalog_path(request)):
        path,doc=_manifest(request,batch_id);_reversible_batch_only(doc)
        current,blob=_batch_snapshot(request,doc);_recover(request,path,doc,current,blob)
        if doc.get('pending') or doc['state']!='completed':raise HTTPException(409,'This batch needs recovery review before undo or restore')
        if action=='undo':
            reviewed=doc.get('detail_review') or {}
            if (not review_token or reviewed.get('token')!=review_token or
                    reviewed.get('owner')!=str(request.state.auth_user.get('id')) or
                    not 0 <= time.time()-reviewed.get('created_epoch',0) <= DETAIL_REVIEW_SECONDS):
                raise HTTPException(409,'Step 1: open and review this upload in Import History before previewing removal')
        rows=_action_rows(request,doc,current,action);token=uuid.uuid4().hex
        doc['action_preview']={'token':token,'action':action,'owner':str(request.state.auth_user.get('id')),
                               'digest':_action_digest(action,rows),'created_at':_now(),'created_epoch':time.time()}
        if action=='undo':doc.pop('detail_review',None)
        _save_manifest(path,doc)
        counts={state:sum(row['state']==state for row in rows) for state in ('eligible','protected','missing','already_archived','already_active')}
        return {'batch_id':batch_id,'kind':doc['kind'],'action':action,'preview_token':token,'rows':rows,'counts':counts,
                'confirmation_text':_removal_confirmation(batch_id) if action=='undo' else '',
                'note':'Removal archives eligible records; it never deletes them. Restoration retains the original IDs.'}


@router.post('/batches/{batch_id}/undo-preview')
def undo_preview(request:Request,batch_id:str,payload:BatchReview|None=None):
    return _preview_action(request,batch_id,'undo',payload.review_token if payload else '')


@router.post('/batches/{batch_id}/restore-preview')
def restore_preview(request:Request,batch_id:str):return _preview_action(request,batch_id,'restore')


def _apply_action(request,batch_id,payload,action):
    _guard(request)
    if not payload.confirm:raise HTTPException(422,'Explicit batch approval required')
    if action=='undo' and payload.confirmation_text!=_removal_confirmation(batch_id):
        raise HTTPException(422,'Step 3: type the exact upload-specific confirmation shown in the removal preview')
    with LOCK,catalog_lock(_catalog_path(request)):
        path,doc=_manifest(request,batch_id);_reversible_batch_only(doc)
        current,before=_batch_snapshot(request,doc);_recover(request,path,doc,current,before)
        for op in reversed(doc.get('operations',[])):
            if op.get('preview_token')==payload.preview_token and op['action']==action:
                if (op.get('actor') or {}).get('id')!=str(request.state.auth_user.get('id')):
                    raise HTTPException(403,'This batch confirmation belongs to another administrator')
                if op['status']=='applied':return {'duplicate':True,**op['result']}
                raise HTTPException(409,'Interrupted action made no change. Preview the batch again.')
        if doc.get('pending') or doc['state']!='completed':raise HTTPException(409,'Batch recovery requires review; no records changed')
        preview=doc.get('action_preview') or {}
        if preview.get('token')!=payload.preview_token or preview.get('action')!=action or preview.get('owner')!=str(request.state.auth_user.get('id')):
            raise HTTPException(409,'Preview this batch action before confirming')
        if not 0 <= time.time()-preview.get('created_epoch',0) <= DETAIL_REVIEW_SECONDS:
            raise HTTPException(409,'This preview expired. Review the upload again before confirming; no records changed')
        rows=_action_rows(request,doc,current,action)
        if preview.get('digest')!=_action_digest(action,rows):
            raise HTTPException(409,'Records or references changed after preview. Preview again; no records changed.')
        eligible={row['id'] for row in rows if row['state']=='eligible'}
        if not eligible:raise HTTPException(409,'No eligible records for this action; nothing changed')
        after=deepcopy(current);proofs=[];archived=dict(doc.get('archived_fingerprints',{}));stamp=_now()
        archive_fields=_archive_keys(doc)
        for row in after['items']:
            part_id=str(row.get('id'))
            if part_id not in eligible:continue
            old_fp=_fingerprint(row)
            if action=='undo':
                row.update(zip(archive_fields,(True,stamp,batch_id,'import_undo')))
                archived[part_id]=_fingerprint(row)
            else:
                for field in archive_fields:row.pop(field,None)
                archived.pop(part_id,None)
            proofs.append({'id':part_id,'before_fingerprint':old_fp,'after_fingerprint':_fingerprint(row)})
        operation_id=uuid.uuid4().hex;backup_name='before-'+action+'-'+operation_id+'.json'
        atomic_bytes(path.parent/backup_name,before)
        result={'batch_id':batch_id,'action':action,'archived':len(eligible) if action=='undo' else 0,
                'restored':len(eligible) if action=='restore' else 0,'protected':sum(r['state']=='protected' for r in rows),
                'missing':sum(r['state']=='missing' for r in rows),'affected_ids':sorted(eligible)}
        doc['pending']={'operation_id':operation_id,'action':action,'preview_token':payload.preview_token,'created_at':stamp,
                        'actor':_uploader(request),'confirmation_text':payload.confirmation_text if action=='undo' else '',
                        'before_backup':backup_name,'before_sha256':_hash(before),'after_sha256':_hash(json_bytes(_batch_json(doc,after))),
                        'rows':proofs,'result':result,'archive_fingerprints_after':archived}
        _save_manifest(path,doc)
        try:
            _write(_batch_target(request,doc),_batch_json(doc,after))
            _complete_pending(path,doc,applied=True)
            return result
        except Exception as exc:
            raise HTTPException(503,'Batch action interrupted. Reopen the batch to recover its recorded result.') from exc


@router.post('/batches/{batch_id}/undo')
def undo_batch(request:Request,batch_id:str,payload:BatchConfirm):return _apply_action(request,batch_id,payload,'undo')


@router.post('/batches/{batch_id}/restore')
def restore_batch(request:Request,batch_id:str,payload:BatchConfirm):return _apply_action(request,batch_id,payload,'restore')


@router.post('/batches/{batch_id}/restage')
def restage_batch(request:Request,batch_id:str):
    _guard(request)
    with LOCK,catalog_lock(_catalog_path(request)):
        path,doc=_manifest(request,batch_id);_parts_batch_only(doc)
        try:
            blob=(path.parent/'source.json').read_bytes()
            if _hash(blob)!=doc['source_document_sha256']:raise ValueError('Source checksum mismatch')
            source=json.loads(blob)
            token=uuid.uuid4().hex
            stage={'kind':'parts','owner':str(request.state.auth_user.get('id')),'uploader':_uploader(request),
                   'uploaded_at':_now(),'created_at':time.time(),
                   'headers':source['headers'],'rows':source['rows'],'source':source['source'],'state':'preview','restaged_from':batch_id}
            raw=path.parent/'source.upload'
            raw_blob=raw.read_bytes()
            if _hash(raw_blob)!=source['source'].get('sha256'):raise ValueError('Original upload checksum mismatch')
            atomic_bytes(_folder(request)/(token+'.upload'),raw_blob)
            _write(_stage_path(request,token),stage)
            return _stage_response(token,stage)
        except (OSError,ValueError,KeyError,TypeError) as exc:
            raise HTTPException(503,'Saved import source requires review; nothing restaged') from exc
