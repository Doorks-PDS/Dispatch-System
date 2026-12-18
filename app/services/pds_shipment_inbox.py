"""Match shipment emails to the active Desktop company without writing to QuickBooks."""
from collections import defaultdict
from dataclasses import dataclass
import logging
import json
from pathlib import Path
import re
import sqlite3

from fastapi import HTTPException

from app.services import pds_desktop_directory as directory, pds_desktop_numbers as numbers
from app.services import pds_desktop_references as references, pds_native_purchase_orders as native
from app.services import pds_quickbooks_numbering as numbering, pds_supplier_notices as notices
from app.services import pds_shipment_tracking as tracking

log = logging.getLogger(__name__)


@dataclass
class Match:
    number: str
    scope: str
    status: str = 'review'
    order: dict | None = None
    external: bool = False

    def review(self):
        local = '' if self.external or not self.order else self.order['po_number']
        target = 'QuickBooks PO #' + self.number
        if self.status == 'waiting':
            label = 'Waiting for ' + target
        elif self.status == 'linked':
            label = 'Review tracking for ' + target + (' · ' + local if local else '')
        else:
            label = 'Check the match for ' + target
        return dict(status=self.status, summary=label, quickbooks_number=self.number,
                    order_id=(self.order or {}).get('id',''), local_number=local)


def will_call_method(text):
    """A service level or delivery address alone never certifies pickup readiness."""
    return bool(re.search(r'\b(?:carrier|delivery address|shipping method|ship via)\s*:\s*'
                          r'(?:will[ -]call(?:\s*/\s*pick[ -]?up)?|pick[ -]?up)\b',text,re.I))


def pickup_view(row):
    """Reflect earlier unreviewed notices even before opening the inbox runs its migration."""
    if row.get('kind') not in ('Shipment','Order confirmation') or row.get('state')!='Review' or row.get('history'):
        return row
    if any(row.get(k) for k in ('owner','inbox_folder','job_id','order_id','reply_id','intake_reviewed','auto_shipment')):
        return row
    text=tracking.notice_text(row)
    if not will_call_method(text) or re.search(r'\b(?:ready for|available for) (?:will[ -]call|pick[ -]?up)\b',text,re.I):
        return row
    row=row.copy()
    sales=re.search(r'\bsales order (?:number|no\.?|#)\s*[:#]?\s*([\w-]*\d[\w-]*)',text,re.I)
    if sales:
        row['vendor_order_number']=sales[1]
    row.update(kind='Will-call pickup',pickup_pending=True,carrier='Will call',tracking='',
               lane='Parts & shipping',routing_pending=False)
    for name in ('auto_reason','auto_intake','waiting_company','suggested_kind'):
        row.pop(name,None)
    return row


def prepare_pickups(db):
    """Correct untouched shipping notifications without replaying them as approvals."""
    import json
    key='will-call-method-801'
    if db.execute('SELECT 1 FROM intake_updates WHERE name=?',(key,)).fetchone():
        return
    rows=db.execute("""SELECT id,data FROM cases WHERE json_extract(data,'$.kind') IN ('Shipment','Order confirmation')
        AND json_extract(data,'$.state')='Review' AND COALESCE(json_array_length(data,'$.history'),0)=0""")
    for ident,raw in rows.fetchall():
        row=json.loads(raw)
        revised=pickup_view(row)
        if revised is row:
            continue
        row=revised
        row['version']+=1
        db.execute('UPDATE cases SET data=? WHERE id=? AND data=?',(json.dumps(row),ident,raw))
    db.execute('INSERT OR IGNORE INTO intake_updates VALUES(?)',(key,))


def snapshot(req):
    """Cache only on this request. Ignore uncommitted pages and unrelated companies."""
    cached = getattr(req.state, 'shipment_index', None)
    if cached is not None:
        return cached
    profile = references.company_profile(req)
    if not profile:
        req.state.shipment_index = ()
        return None
    scope = directory.company_scope(profile)
    desktop = defaultdict(list)
    for row in native.snapshot(req, profile):
        desktop[notices.reference(row['po_number'])].append(row)
    refs = {key.split(':',1)[1]:ref for key,ref in numbering._references(req).items()
            if key.startswith('supplier_po:') and ref.get('quickbooks_company_id')==scope}
    receipts = {key.split(':',1)[1]:row for key,row in references.receipts(req,profile).items()
                if key.startswith('supplier_po:')}
    req.state.shipment_index = (scope, desktop, refs, receipts)
    return req.state.shipment_index


def find(req, items, row):
    """A single exact PO reference, never a vendor order number or a fuzzy name."""
    if not row.get('po_number') or row.get('suggested_kind')=='Customer purchase order':
        return None
    number = notices.reference(row['po_number'])
    if not re.fullmatch(r'\d{1,18}', number):
        return None
    evidence = tracking.notice_text(row) + '\n' + row.get('body','')
    if set(notices.PO.findall(evidence)) != {number}:
        return None
    local = [o for o in items if notices.reference(o.get('po_number'))==number]
    if local and re.fullmatch(r'PO-\d+',str(row['po_number']),re.I):
        return None  # Keep native Doorks references on the existing path.
    try:
        catalog = snapshot(req)
    except (OSError, sqlite3.Error, HTTPException, ValueError, KeyError):
        return Match(number,'')
    if not catalog:
        return None
    scope, desktop, refs, receipts = catalog
    uncertain = Match(number,scope)
    if row.get('waiting_company') and row['waiting_company']!=scope:
        return uncertain
    direct = desktop[number]
    txns = {r['txn'] for r in direct}
    # A receipt alone, changed local source, hidden duplicate, or a removed mapping
    # must never turn a native PO into a second, disconnected tracking destination.
    mapped = [k for k,r in refs.items() if notices.reference(r.get('quickbooks_number'))==number
              or r.get('quickbooks_record_id') in txns]
    posted = [k for k,r in receipts.items() if notices.reference(r.get('reference'))==number
              or r.get('txn') in txns]
    if local:
        return uncertain if direct or mapped or posted else None
    if len(direct)>1 or len(mapped)>1 or set(posted)-set(mapped):
        return uncertain
    if not direct:
        if mapped or posted:
            return uncertain
        return Match(number,scope,'waiting')
    remote = direct[0]
    billing = row.get('kind') == 'Supplier bill'
    eligible = notices.billable_order(remote) if billing else remote.get('status') in ('On order','Partially received')
    if not eligible or not remote.get('id') or not remote.get('txn'):
        return uncertain
    if mapped:
        key = mapped[0]
        ref = refs[key]
        matches = [o for o in items if o.get('po_number')==key]
        eligible = notices.billable_order if billing else notices.open_order
        if (len(matches)!=1 or not eligible(matches[0])
                or ref.get('quickbooks_record_id')!=remote['txn']
                or notices.reference(ref.get('quickbooks_number'))!=number
                or ref.get('source_hash')!=numbers.source_hash('supplier_po',matches[0])
                or key in receipts and receipts[key]['txn']!=remote['txn']):
            return uncertain
        return Match(number,scope,'linked',matches[0])
    # Payables stores links to QB-only POs in the case. Never create a placeholder local PO.
    return Match(number,scope,'linked',remote,True)


def describe(req, view):
    from app.routers import pds_purchase_orders as orders
    if view.get('pickup_pending'):
        view['next_step']='Confirm will-call pickup availability'
    if view.get('inbox_folder') in ('Trash','Reviewed') or not view.get('po_number'):
        return
    if not getattr(req.app.state,'data_dir',None):
        return
    if not hasattr(req.state,'shipment_orders'):
        req.state.shipment_orders = orders._read(orders._paths(req,create=False)[0], [])
    candidate = find(req,req.state.shipment_orders,view)
    if candidate:
        detail = candidate.review()
        if view.get('pickup_pending') and detail['status']=='linked':
            detail['summary']='Review will-call PO #'+detail['quickbooks_number']
        view.update(shipment_review=detail, next_step=detail['summary'])
        if detail['status']=='waiting':
            view['auto_reason']='Moses will check this PO again after Web Connector refreshes purchasing.'


def notice_candidate(req, row, match):
    """Use an alias only to verify evidence, never to replace the stored order identity."""
    order = match.order
    candidate = dict(order, po_number=match.number)
    if match.external:
        if order.get('status') in ('On order','Partially received'):
            candidate['status']='Ordered'
        if row.get('mail_trust','').startswith('vendor:') and order.get('vendor_id') and directory.database(req).exists():
            local = row['mail_trust'].split(':',1)[1]
            with directory.connection(req) as links:
                if directory.link_row(links, match.scope, 'suppliers', local)==order['vendor_id']:
                    candidate['supplier_id']=local
    return candidate


def verified_order(req, db, items, row, match):
    """Run the existing authentication, carrier, ETA, hold and duplicate checks on the alias."""
    from app.services.moses_mail_actions import choose
    if not match:
        return choose(items,row)
    if match.status!='linked':
        return None
    order = match.order
    candidate = notice_candidate(req, row, match)
    if match.external:
        prior=[json.loads(r[0]) for r in db.execute("""SELECT data FROM cases WHERE json_extract(data,'$.state')='Approved'
                AND json_extract(data,'$.order_id')=? AND COALESCE(json_extract(data,'$.tracking'),'')!=''""",(order['id'],))]
        if prior:
            code=row.get('tracking','').upper()
            stamp=tracking.message_time(row)
            # Keep Desktop-only tracking in the inbox. A carrier's final delivery
            # notice ends ETA updates, but never marks goods received in inventory.
            update = tracking.notice_date(row) or tracking.delivery_pending(row) or tracking.delivery_confirmed(tracking.notice_text(row))
            if (not code or not stamp or not update or any(
                    old['tracking'].upper()!=code or (old.get('carrier') or '').lower()!=(row.get('carrier') or '').lower()
                    or tracking.delivery_confirmed(tracking.notice_text(old))
                    or not tracking.message_time(old) or tracking.message_time(old)>=stamp for old in prior)):
                return None
            candidate['tracking_number']=code
    others = [o for o in items if o['id']!=order['id']]
    if choose([*others,candidate],row) is candidate:
        return order
    return None


def retry_after_sync(req, scope):
    """Only replay newly deferred, untouched, trusted deliveries. Never block Desktop for an inbox error."""
    from app.routers import pds_moses_center as center
    from app.services import moses_mail_actions as actions
    if not (Path(req.app.state.data_dir)/'moses_intake.sqlite3').is_file():
        return
    try:
        with center.database(req) as db:
            pending=db.execute("""SELECT source FROM cases WHERE json_extract(data,'$.waiting_company')=?
                AND json_extract(data,'$.state')='Review' AND json_extract(data,'$.auto_intake')='waiting'
                AND json_extract(data,'$.kind') IN ('Shipment','Order confirmation','Will-call pickup','Supplier bill')""",(scope,)).fetchall()
        for (source,) in pending:
            try:
                actions.process(req, source, retry_scope=scope)
            except (HTTPException, OSError, ValueError, KeyError, TypeError, sqlite3.Error):
                log.exception('Could not recheck a deferred PO, continuing the batch')
    except (HTTPException, OSError, ValueError, KeyError, TypeError, sqlite3.Error):
        log.exception('Could not recheck pending shipment links after Desktop refresh')
