"""Only provider-authenticated inbound messages can request automatic filing."""
import json
import re
from email.utils import parseaddr

from fastapi import HTTPException
from app.services import mail_finance, pds_shipment_tracking as tracking
from app.services.doorks_po_lock import po_write_lock

KEYS = ('tracking_number', 'shipment_notices', 'arrival_date', 'expected_arrival_date')
CARRIERS = {'fedex':'fedex.com', 'ups':'ups.com', 'usps':'usps.com', 'dhl':'dhl.com'}


def trust(req, email):
    if mail_finance.office_forward(req, email, 'pds'):
        return 'office'
    auth = email.get('authentication')
    if isinstance(auth, dict) and auth.get('dmarc') == 'pass':
        host = parseaddr(email.get('from', ''))[1].lower().partition('@')[2]
        return next((k for k,v in CARRIERS.items() if host == v or host.endswith('.'+v)), '')
    return ''


def fields(order):
    return {k:order[k] for k in KEYS if k in order}


def choose(items, row):
    text = tracking.notice_text(row).upper()
    full = row['subject']+' '+row['body']+' '+text
    if re.search(r"\b(?:do not|don't|hold off|disput\w*|wrong|please (?:reply|check|respond)|can you|could you|cancel\w*|ignore)\b",full,re.I):
        return
    code = row.get('tracking','').upper()
    carrier = row.get('carrier','').lower()
    codes = set(re.findall(r'\b(?:1Z[A-Z0-9]{16}|\d{10,22})\b', text))
    pos = set(re.findall(r'\bPO-\d+\b', text))
    references = set(re.findall(r'\b(?:P\.?O\.?|PURCHASE ORDER)\s*(?:NUMBER|NO\.?|#|:)?\s*(?:PO-|-)?(\d+)\b',full.upper()))
    if (len(references)>1 or references and not pos or row['warnings'] or codes != {code} or len(pos)>1 or carrier not in CARRIERS
            or len(tracking.ETA.findall(text))>1 or len(set(re.findall(r'\b(?:UPS|FEDEX|USPS|DHL)\b',text)))!=1
            or (tracking.ETA.search(text) and not tracking.notice_date(row))
            or re.search(r'\b(?:CANCEL\w*|RETURN\w*|WRONG|DISPUTE|HOLD|REPLY REQUIRED|DO NOT FILE|IGNORE|EXCEPTION)\b',text)):
        return
    known = [o for o in items if code in (o.get('shipment_notices') or {}) or o.get('tracking_number')==code]
    by_po = [o for o in items if o.get('po_number','').upper() in pos]
    if pos and (len(by_po)!=1 or known and known!=by_po):
        return
    if row['mail_trust']!='office' and (carrier!=row['mail_trust'] or not known):
        return
    if len(known or by_po)!=1:
        return
    order = (known or by_po)[0]
    prior = (order.get('shipment_notices') or {}).get(code,{})
    if prior.get('carrier') and prior['carrier'].lower()!=carrier:
        return
    if (str(order.get('status','')).lower() not in ('ordered','submitted','sent','shipped')
            or order.get('deleted_at') or str(order.get('received_status','')).lower() in ('received','complete')
            or not known and (order.get('tracking_number') or order.get('shipment_notices'))):
        return
    return order


def process(req, source):
    from app.routers import pds_moses_center as center, pds_purchase_orders as orders
    with center.database(req) as db:
        db.execute('BEGIN IMMEDIATE')
        raw = db.execute('SELECT data FROM cases WHERE source=?',(source,)).fetchone()
        if not raw:
            return
        row = json.loads(raw[0])
        if row.get('auto_intake')!='pending' or row['state']!='Review':
            return
        if row['kind']!='Shipment':
            db.commit()
            return mail_finance.process(req,'pds',source)
        with po_write_lock(req,'pds'), orders._lock:
            path,_ = orders._paths(req,create=False)
            items = orders._read(path,[])
            order = choose(items,row)
            # Recover the undo snapshot if a process stopped between the PO and inbox commits.
            from pathlib import Path
            from app.services.file_transaction import atomic_write_text
            journal = Path(req.app.state.data_dir)/'pds_purchase_orders'/(row['id']+'.notice')
            pending = json.loads(journal.read_text()) if journal.exists() else None
            row.update(auto_intake='checked',version=row['version']+1)
            if order:
                before = fields(order)
                updated = json.loads(json.dumps(order))
                tracking.record_notice(updated,row,row['tracking'].upper())
                after = fields(updated)
            if pending and order and order['id']==pending['id'] and before==pending['after']:
                before,after = pending['before'],pending['after']
            elif pending and (not order or before!=pending['before'] or order['id']!=pending['id']):
                order = None
            if order and before!=after:
                atomic_write_text(journal,json.dumps(dict(id=order['id'],before=before,after=after)))
                row.update(auto_shipment=dict(before=before,after=after),state='Approved',routing_pending=False,
                           order_id=order['id'],po_number=order['po_number'])
                row['history'].append(dict(at=center.now(),actor='Moses',action='Updated tracking on '+order['po_number']))
                order.update(after)
                orders._write(path,items)
            else:
                row['auto_reason']='Check the order, carrier and tracking. No unique new shipment update was applied.'
            db.execute('UPDATE cases SET data=? WHERE source=?',(json.dumps(row),source))
            db.commit()
            journal.unlink(missing_ok=True)


def undo(req, ident, version, actor):
    from app.routers import pds_moses_center as center, pds_purchase_orders as orders
    with center.database(req) as db, po_write_lock(req,'pds'), orders._lock:
        db.execute('BEGIN IMMEDIATE')
        raw = db.execute('SELECT data FROM cases WHERE id=?',(ident,)).fetchone()
        row = json.loads(raw[0]) if raw else {}
        action = row.get('auto_shipment')
        if not action or row['version']!=version or row['state']!='Approved':
            raise HTTPException(409,'Refresh this shipment before undoing it.')
        path,_ = orders._paths(req,create=False)
        items = orders._read(path,[])
        order = next((o for o in items if o.get('id')==row['order_id']),None)
        if not order or fields(order)!=action['after'] or order.get('po_number')!=row['po_number']:
            raise HTTPException(409,'Tracking changed. Review the current purchase order.')
        for key in KEYS:
            order.pop(key,None)
        order.update(action['before'])
        row.pop('auto_shipment')
        row.update(state='Review',order_id='',version=version+1,auto_reason='Tracking restored by the office.')
        row['history'].append(dict(at=center.now(),actor=actor,action='Restored previous tracking'))
        db.execute('UPDATE cases SET data=? WHERE id=?',(json.dumps(row),ident))
        orders._write(path,items)
    return {'restored':True}
