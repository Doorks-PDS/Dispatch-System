"""Only provider-authenticated inbound messages can request automatic filing."""
import json
import re
from email.utils import parseaddr

from fastapi import HTTPException
from app.services import pds_supplier_notices as notices, mail_finance, pds_shipment_tracking as tracking
from app.services.doorks_po_lock import po_write_lock
from app.services import pds_po_evidence as evidence

KEYS = ('tracking_number', 'shipment_notices', 'arrival_date', 'expected_arrival_date')
CARRIERS = {'fedex':'fedex.com', 'ups':'ups.com', 'usps':'usps.com', 'dhl':'dhl.com'}


def trust(req, email):
    if mail_finance.office_forward(req, email, 'pds'):
        return 'office'
    auth = email.get('authentication')
    if isinstance(auth, dict) and auth.get('dmarc') == 'pass':
        host = parseaddr(email.get('from', ''))[1].lower().partition('@')[2]
        carrier=next((k for k,v in CARRIERS.items() if host == v or host.endswith('.'+v)), '')
        try:
            return carrier or notices.verified_supplier(req,email)
        except (HTTPException,OSError,ValueError,KeyError,TypeError):
            return ''
    return ''


def fields(order):
    return {k:order[k] for k in KEYS if k in order}


def choose(items, row, *, resolved=None):
    text = tracking.notice_text(row).upper()
    full = evidence.clean(row['subject']+' '+row['body']+'\n'+text)
    codes = evidence.codes(text)
    text = evidence.FEDEX_URL.sub('FEDEX',text)
    text = evidence.clean(text)
    if evidence.UNSAFE.search(full):
        return
    if re.search(r"\b(?:do not|don't|hold off|disput\w*|wrong|please (?:reply|check|respond)|can you|could you|cancel\w*|ignore)\b",full,re.I):
        return
    code = row.get('tracking','').upper()
    carrier = row.get('carrier','').lower()
    pos = set(notices.PO.findall(full)) if resolved is None else set()
    # A carrier may change the ETA of its own known parcel, never the order.
    hold_text = full
    if row['mail_trust'] in CARRIERS and (tracking.ETA.search(text) or tracking.PENDING.search(text)):
        if '?' in re.sub(r'https?://\S+', '', full, flags=re.I) or not tracking.message_time(row):
            return
        hold_text = tracking.carrier_update_text(full)
    if (len(pos)>1 or resolved is None and row.get('po_number') and notices.reference(row['po_number']) not in pos or row['warnings'] or codes != {code} or notices.HOLD.search(hold_text) or carrier not in CARRIERS
            or tracking.unclear_timing(text) or len(set(re.findall(r'\b(?:UPS|FEDEX|USPS|DHL)\b',text)))!=1
            or (tracking.ETA.search(text) and not tracking.notice_date(row))
            or re.search(r'\b(?:CANCEL\w*|RETURN\w*|WRONG|DISPUTE|HOLD|REPLY REQUIRED|DO NOT FILE|IGNORE|EXCEPTION)\b',text)):
        return
    known = [o for o in items if code in (o.get('shipment_notices') or {}) or o.get('tracking_number')==code]
    by_po = [o for o in items if notices.reference(o.get('po_number')) in pos]
    if resolved is not None:
        by_po=[resolved]
    if (pos or resolved is not None) and (len(by_po)!=1 or known and known!=by_po):
        return
    if row['mail_trust'] in CARRIERS and (carrier!=row['mail_trust'] or not known):
        return
    if len(known or by_po)!=1:
        return
    order = (known or by_po)[0]
    if row['mail_trust'] not in CARRIERS and not notices.permitted(row,order):return
    prior = (order.get('shipment_notices') or {}).get(code,{})
    if prior.get('carrier') and prior['carrier'].lower()!=carrier:
        return
    if (str(order.get('status','')).lower() not in ('ordered','submitted','sent','shipped')
            or order.get('deleted_at') or str(order.get('received_status','')).lower() in ('received','complete')
            or not known and (order.get('tracking_number') or order.get('shipment_notices'))):
        return
    return order


def eligible_recheck(row):
    return (row.get('state')=='Review' and row.get('kind') in notices.ACK|{'Shipment'}
            and row.get('mail_trust') and row.get('auto_intake') in ('pending','waiting','checked')
            and not any(row.get(k) for k in ('history','inbox_folder','intake_reviewed','order_id',
                'reply_id','job_id','owner','moses_cc','pickup_pending','ticket_override','warnings',
                'mail_signal','document_change','reply_example','packing_source','auto_filing')))


def process(req, source, *, retry_scope=None, recheck=False):
    from app.routers import pds_moses_center as center, pds_purchase_orders as orders
    with center.database(req) as db:
        db.execute('BEGIN IMMEDIATE')
        raw = db.execute('SELECT data FROM cases WHERE source=?',(source,)).fetchone()
        if not raw:
            return
        # Never replay a legacy receivable reminder as a supplier invoice.
        from app.services.pds_inquiry_reading import reminder_case
        row = reminder_case(json.loads(raw[0]))
        if row.get('ack_authenticated') and not recheck and not retry_scope:
            from app.services import pds_simple_ack
            if pds_simple_ack.file_if_safe(req,db,row):
                return
        if recheck:
            if not eligible_recheck(row):
                return
            from app.services import pds_shipment_inbox as inbox
            if row.get('waiting_company'):
                index=inbox.snapshot(req)
                if not index or index[0]!=row['waiting_company']:
                    return
            # Re-read the original evidence once for previously missed formats.
            if row.get('kind')=='Shipment' and not row.get('tracking'):
                row['tracking']=evidence.tracking_code(tracking.notice_text(row))
        elif retry_scope:
            if (row.get('state')!='Review' or row.get('kind') not in notices.ACK|{'Shipment','Supplier bill'}
                    or row.get('waiting_company')!=retry_scope or row.get('auto_intake')!='waiting'
                    or not row.get('mail_trust') or any(row.get(k) for k in ('history','inbox_folder',
                        'intake_reviewed','order_id','reply_id','job_id','owner','moses_cc'))):
                return
        elif row.get('auto_intake')!='pending' or row['state']!='Review':
            return
        from app.services.mail_filing_review import stop_requested
        if stop_requested(tracking.notice_text(row)+'\n'+row['body']):
            if recheck:
                return
            row.update(auto_intake='checked',version=row['version']+1,
                       auto_reason='Review the instructions on this message before applying it.')
            db.execute('UPDATE cases SET data=? WHERE source=?',(json.dumps(row),source))
            return
        if row['kind']=='Supplier bill':
            text=tracking.notice_text(row)+'\n'+row['body']
            from app.services import pds_shipment_inbox as inbox
            # An authenticated office forward may be a utility/service bill without a PO.
            # Never treat an unrecognized or conflicting printed PO as absent.
            no_po = (row['kind']=='Supplier bill' and row.get('mail_trust')=='office'
                     and not row.get('po_number') and not row.get('warnings') and '?' not in text
                     and not notices.HOLD.search(text)
                     and not re.search(r'(?i)\b(?:p[./]?o\.?|purchase order)\b',text)
                     and re.search(r'(?im)^\s*(?:vendor|supplier|merchant|sold by)\s*:',text))
            with po_write_lock(req,'pds'), orders._lock:
                path,_=orders._paths(req,create=False)
                items=orders._read(path,[])
                match=evidence.resolve(req,items,row)
                if retry_scope and (not match or match.scope!=retry_scope or match.status=='waiting'):
                    return
                if (match and match.status=='waiting' and not row.get('warnings')
                        and not notices.HOLD.search(text) and '?' not in text):
                    row.update(auto_intake='waiting',waiting_company=match.scope,version=row['version']+1,
                               auto_reason='Waiting for QuickBooks PO #'+match.number+' at the next Web Connector refresh.')
                    db.execute('UPDATE cases SET data=? WHERE source=?',(json.dumps(row),source))
                    return
                order=None
                if (match.status=='linked' and not row.get('warnings') and not notices.HOLD.search(text)
                        and '?' not in evidence.clean(text) and notices.billable_order(match.order)
                        and notices.permitted(row,inbox.notice_candidate(req,row,match))):
                    order=match.order
            row.pop('waiting_company',None)
            row.pop('auto_reason',None)
            if not order and not no_po:
                row.update(auto_intake='checked',auto_reason='Check the supplier, PO number and any requested changes.')
            else:
                row['auto_intake']='pending'
                if order:
                    row['verified_order']=order['id']
                db.execute('UPDATE cases SET data=? WHERE source=?',(json.dumps(row),source))
                db.commit()
                return mail_finance.process(req,'pds',source)
            row['version']+=1
            db.execute('UPDATE cases SET data=? WHERE source=?',(json.dumps(row),source))
            return
        if row['kind'] not in notices.ACK|{'Shipment'}:
            db.commit()
            return mail_finance.process(req,'pds',source)
        with po_write_lock(req,'pds'), orders._lock:
            path,_ = orders._paths(req,create=False)
            items = orders._read(path,[])
            from app.services import pds_shipment_inbox as shipment
            match = evidence.resolve(req,items,row,db)
            if retry_scope and (match.scope!=retry_scope or match.status=='waiting'):
                return
            if recheck and match.status!='linked':
                return
            notice=evidence.clean(tracking.notice_text(row))
            if (match.status=='waiting' and not row.get('warnings') and not notices.HOLD.search(notice)
                    and not evidence.UNSAFE.search(notice)):
                row.update(auto_intake='waiting',waiting_company=match.scope,version=row['version']+1,
                           auto_reason='Waiting for QuickBooks PO #'+match.number+' at the next Web Connector refresh.')
                db.execute('UPDATE cases SET data=? WHERE source=?',(json.dumps(row),source))
                return
            row.pop('waiting_company',None)
            row.pop('auto_reason',None)
            candidate=shipment.notice_candidate(req,row,match) if match.status=='linked' else None
            packing=evidence.packing(row,candidate) if candidate else None
            if row['kind'] in notices.ACK or not row.get('tracking'):
                if candidate and (packing and not row.get('tracking') or evidence.link_only(row,candidate)):
                    order=match.order
                    row.update(auto_intake='checked',auto_notice=True,state='Approved',routing_pending=False,
                               order_id=order['id'],po_number=order['po_number'],version=row['version']+1)
                    if packing:
                        row.update(packing,lane='Parts & shipping')
                    label='Packing slip' if packing else row['kind']
                    row['history'].append(dict(at=center.now(),actor='Moses',action=label+' linked to '+order['po_number']))
                    db.execute('UPDATE cases SET data=? WHERE source=?',(json.dumps(row),source))
                    return
                order=None
            else:
                order = shipment.verified_order(req,db,items,row,match)
                if order and evidence.PACKING.search(notice):
                    if not packing:
                        order=None
                    else:
                        row.update(packing)
            if recheck and not order:
                return
            if order and match and match.external:
                # The inbound record itself is the Payables shipment link for a Desktop-only PO.
                row.update(auto_intake='checked',auto_shipment={'desktop_only':True},state='Approved',
                           order_id=order['id'],po_number=order['po_number'],routing_pending=False,
                           version=row['version']+1)
                row['history'].append(dict(at=center.now(),actor='Moses',action='Updated tracking on QuickBooks PO #'+match.number))
                db.execute('UPDATE cases SET data=? WHERE source=?',(json.dumps(row),source))
                return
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
                row.pop('packing_job',None)
                row.pop('packing_file',None)
                row.pop('packing_source',None)
                if recheck:
                    return
                row['auto_reason'] = (match.review()['summary'] if match.status!='linked'
                                      else 'Review the tracking or delivery details.' if row['kind']=='Shipment'
                                      else 'Review the supplier’s instructions.')
            db.execute('UPDATE cases SET data=? WHERE source=?',(json.dumps(row),source))
            db.commit()
            journal.unlink(missing_ok=True)


def undo(req, ident, version, actor):
    from app.routers import pds_moses_center as center, pds_purchase_orders as orders
    with center.database(req) as db, po_write_lock(req,'pds'), orders._lock:
        db.execute('BEGIN IMMEDIATE')
        raw = db.execute('SELECT data FROM cases WHERE id=?',(ident,)).fetchone()
        row = json.loads(raw[0]) if raw else {}
        # Removing the link never deletes the original inbound files.
        row.pop('packing_job',None)
        row.pop('packing_file',None)
        row.pop('packing_source',None)
        if row.get('auto_notice') and row['version']==version and row['state']=='Approved':
            row.pop('auto_notice')
            row.update(state='Review',routing_pending=True,order_id='',version=version+1)
            row['history'].append(dict(at=center.now(),actor=actor,action='Removed automatic PO link'))
            db.execute('UPDATE cases SET data=? WHERE id=?',(json.dumps(row),ident))
            return {'restored':True}
        action = row.get('auto_shipment')
        if not action or row['version']!=version or row['state']!='Approved':
            raise HTTPException(409,'Refresh this shipment before undoing it.')
        if action.get('desktop_only'):
            row.pop('auto_shipment')
            row.update(state='Review',order_id='',version=version+1,auto_reason='Tracking link removed by the office.')
            row['history'].append(dict(at=center.now(),actor=actor,action='Removed Desktop tracking link'))
            db.execute('UPDATE cases SET data=? WHERE id=?',(json.dumps(row),ident))
            return {'restored':True}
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
