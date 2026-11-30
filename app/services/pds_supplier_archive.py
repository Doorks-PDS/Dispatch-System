"""Supplier import archives retain records and share the PDS catalog write lock.

Only the import-history endpoints may archive or restore suppliers. The helpers
here keep ordinary supplier/reference writers from racing those operations.
"""
from contextlib import contextmanager
import csv
import io
import json
import os
from pathlib import Path
import re

from fastapi import HTTPException
from app.services.pds_catalog_guard import catalog_lock, json_bytes

ARCHIVE_FIELDS=('supplier_archived','supplier_archived_at','supplier_archive_batch_id','supplier_archive_reason')
NAME_FIELDS={'supplier','vendor','supplier_name','vendor_name','preferred_vendor','preferred_supplier',
             'payee','merchant','party','issuer'}
ID_FIELDS={'supplier_id','vendor_id','source_supplier_id','source_vendor_id','pds_id'}


def _norm(value):
    return ' '.join(str(value or '').split()).casefold()


@contextmanager
def write_guard(request,platform='pds'):
    """Guard the destination store, not the user's currently selected UI.

    Legacy receipt/accounting/parts routes always write PDS storage, even when
    another workspace is selected. Shared routers pass their actual platform.
    Acquire before an existing local/PO/quote lock, never the reverse.
    """
    if platform!='pds':
        yield
        return
    from app.routers.data import _parts_path
    with catalog_lock(_parts_path(request)):
        yield


def path(request):
    return Path(request.app.state.data_dir)/'pds_suppliers'/'records.json'


def snapshot(request):
    target=path(request)
    try:
        if target.is_symlink():raise ValueError('Supplier path is a symbolic link')
        blob=target.read_bytes() if target.exists() else json_bytes([])
        rows=json.loads(blob)
        if not isinstance(rows,list) or any(not isinstance(row,dict) for row in rows):
            raise ValueError('Invalid supplier document')
        ids=[str(row['id']) for row in rows if row.get('id')]
        if len(ids)!=len(set(ids)):raise ValueError('Duplicate supplier IDs')
        return {'items':rows},blob
    except (OSError,UnicodeError,ValueError,TypeError) as exc:
        raise HTTPException(503,'Supplier records require review; no upload records changed') from exc


def is_archived(row):
    return row.get('supplier_archived') is True


def _hits(value,by_id,by_name):
    """Recognize explicit identities plus legacy supplier-name fields."""
    found=set();stack=[('',value)];visited=0
    while stack:
        field,item=stack.pop();visited+=1
        if visited>250000:raise ValueError('Reference document is too large')
        if isinstance(item,dict):
            for key,val in item.items():
                key=str(key)
                found.update(by_id.intersection(re.findall(r'(?<![a-f0-9])[a-f0-9]{32}(?![a-f0-9])',key.lower())))
                stack.append((re.sub(r'[^a-z0-9]+','_',key.lower()).strip('_'),val))
        elif isinstance(item,list):stack.extend((field,row) for row in item)
        elif isinstance(item,str):
            found.update(by_id.intersection(re.findall(r'(?<![a-f0-9])[a-f0-9]{32}(?![a-f0-9])',item.lower())))
            if field in ID_FIELDS and item.strip() in by_id:found.add(item.strip())
            if field in NAME_FIELDS:found.update(by_name.get(_norm(item),()))
            if field in ('line_items','lines','transactions') and item.strip().startswith(('[','{')):
                stack.append((field,json.loads(item)))
    return found


def validate_references(request,value,platform='pds'):
    """Called under write_guard/catalog_lock before adding a persisted reference."""
    if platform!='pds':return
    document,_=snapshot(request)
    archived=[row for row in document['items'] if is_archived(row)]
    if not archived:return
    ids={str(row.get('id')) for row in archived};names={}
    for row in archived:
        name=_norm(row.get('name'))
        if name:names.setdefault(name,set()).add(str(row.get('id')))
    try:hits=_hits(value,ids,names)
    except (ValueError,TypeError) as exc:
        raise HTTPException(422,'Supplier references could not be verified') from exc
    if hits:
        raise HTTPException(409,'This supplier was removed with an import upload. Restore the upload in Import history before using the supplier')


def references(request,created):
    root=Path(request.app.state.data_dir);supplier_path=path(request).resolve()
    ids={row['id'] for row in created};names={};reasons={key:[] for key in ids}
    for row in created:
        name=_norm(row.get('name') or row.get('description'))
        if name:names.setdefault(name,set()).add(row['id'])
    excluded={'pds_import_batches','pds_import_staging','backups','.git'}
    paths=[];total=0
    for directory,dirs,files in os.walk(root):
        dirs[:]=[name for name in dirs if name not in excluded and not name.startswith('.')]
        relative_dir=Path(directory).relative_to(root)
        if relative_dir.parts and relative_dir.parts[0] in ('business_workspaces','accounting_ledger','po_receiving','document_vault'):
            if len(relative_dir.parts)==1:dirs[:]=[name for name in dirs if name=='pds']
            elif relative_dir.parts[1]!='pds':dirs[:]=[];continue
        for name in dirs:
            child=Path(directory)/name
            if child.is_symlink():
                raise HTTPException(409,'Cannot verify supplier usage in '+child.relative_to(root).as_posix()+'; linked directory requires review')
        for name in files:
            source=Path(directory)/name
            if name.startswith('.') or 'backup' in name.lower() or '.bak' in name.lower():continue
            if source.resolve()==supplier_path:continue
            if source.suffix.lower() not in ('.json','.jsonl','.csv'):continue
            if name.startswith('sdc_') or name=='saddleback_data.json':continue
            paths.append(source)
    if len(paths)>5000:raise HTTPException(409,'Supplier usage check is too large; removal is paused for review')
    required_lists={'pds_purchase_orders/records.json','pds_supplier_quotes/requests.json','receipts/receipts.json',
                    'accounting/receiving.json','accounting/receivables.json','accounting/statements.json'}
    for source in sorted(paths):
        label=source.relative_to(root).as_posix()
        try:
            before=source.stat();total+=before.st_size
            if source.is_symlink() or before.st_size>50*1024*1024 or total>200*1024*1024:
                raise ValueError('Usage source requires review')
            text=source.read_text(encoding='utf-8-sig');after=source.stat()
            if (before.st_ino,before.st_mtime_ns,before.st_size)!=(after.st_ino,after.st_mtime_ns,after.st_size):
                raise ValueError('Usage source changed during review')
            if source.suffix.lower()=='.csv':value=list(csv.DictReader(io.StringIO(text)))
            elif source.suffix.lower()=='.jsonl':value=[json.loads(line) for line in text.splitlines() if line.strip()]
            else:value=json.loads(text)
            if not isinstance(value,(dict,list)):raise ValueError('Invalid usage document')
            if label in required_lists and (not isinstance(value,list) or any(not isinstance(row,dict) for row in value)):
                raise ValueError('Invalid usage list')
            if label=='parts_catalog.json' and (not isinstance(value,dict) or not isinstance(value.get('items'),list)):
                raise ValueError('Invalid parts catalog')
            if label=='pds_qbo_master_links.json' and (not isinstance(value,dict) or not isinstance(value.get('items'),dict)):
                raise ValueError('Invalid QuickBooks link ledger')
            hits=_hits(value,ids,names)
        except (OSError,UnicodeError,ValueError,TypeError,csv.Error) as exc:
            raise HTTPException(409,'Cannot verify supplier usage in '+label+'; removal is paused') from exc
        for supplier_id in hits:
            if len(reasons[supplier_id])<6:reasons[supplier_id].append('Referenced in '+label)
    return reasons
