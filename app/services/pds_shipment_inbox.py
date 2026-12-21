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
from app.services import pds_shipment_tracking as tracking, pds_po_evidence as evidence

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
        target = ('QuickBooks PO #' if self.scope else 'PO #') + self.number
        if self.status=='missing':
            label = 'Moses couldn’t find '+target if self.number else 'No PO number in the email'
        elif self.status == 'waiting':
            label = 'Waiting for ' + target
        elif self.status == 'linked':
            label = 'Check ' + (local or target)
        else:
            label = 'Check the match for ' + target if self.number else 'Check the PO references'
        return dict(status=self.status, summary=label, quickbooks_number=self.number if self.scope else '',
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
        desktop[evidence.key(row['po_number'])].append(row)
    refs = {key.split(':',1)[1]:ref for key,ref in numbering._references(req).items()
            if key.startswith('supplier_po:') and ref.get('quickbooks_company_id')==scope}
    receipts = {key.split(':',1)[1]:row for key,row in references.receipts(req,profile).items()
                if key.startswith('supplier_po:')}
    req.state.shipment_index = (scope, desktop, refs, receipts)
    return req.state.shipment_index


def match_number(items,row,number,catalog):
    """Resolve padded and printed variants together so a collision cannot hide behind a prefix."""
    key=evidence.key(number)
    local = [o for o in items if evidence.key(o.get('po_number'))==key]
    uncertain=Match(number,'')
    eligible = notices.billable_order if row.get('kind')=='Supplier bill' else notices.open_order
    if local and (len(local)!=1 or not local[0].get('id') or not eligible(local[0])
                  or sum(o.get('id')==local[0]['id'] for o in items)!=1):
        return uncertain
    if not catalog:
        if row.get('waiting_company'):
            return uncertain
        return Match(number,'','linked',local[0]) if local else Match(number,'','missing')
    scope, desktop, refs, receipts = catalog
    uncertain = Match(number,scope)
    if row.get('waiting_company') and row['waiting_company']!=scope:
        return uncertain
    direct = desktop.get(key,[])
    txns = {r['txn'] for r in direct}
    # A receipt alone, changed local source, hidden duplicate, or a removed mapping
    # must never turn a native PO into a second, disconnected tracking destination.
    mapped = [k for k,r in refs.items() if evidence.key(r.get('quickbooks_number'))==key
              or r.get('quickbooks_record_id') in txns]
    posted = [k for k,r in receipts.items() if evidence.key(r.get('reference'))==key
              or r.get('txn') in txns]
    if local and not (direct or mapped or posted):
        # A linked local order cannot shadow a later close or deletion in Desktop.
        saved=refs.get(local[0]['po_number'])
        if saved:
            remote_id=saved.get('quickbooks_record_id')
            rows=[o for group in desktop.values() for o in group if o.get('txn')==remote_id]
            if (len(rows)!=1 or not (notices.billable_order(rows[0]) if row.get('kind')=='Supplier bill'
                    else rows[0].get('status') in ('On order','Partially received'))
                    or saved.get('source_hash')!=numbers.source_hash('supplier_po',local[0])):
                return uncertain
        return Match(number,'','linked',local[0])
    if local and mapped!=[local[0]['po_number']]:
        return uncertain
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
                or notices.reference(ref.get('quickbooks_number'))!=notices.reference(remote['po_number'])
                or ref.get('source_hash')!=numbers.source_hash('supplier_po',matches[0])
                or key in receipts and receipts[key]['txn']!=remote['txn']):
            return uncertain
        return Match(number,scope,'linked',matches[0])
    # Payables stores links to QB-only POs in the case. Never create a placeholder local PO.
    return Match(number,scope,'linked',remote,True)


def find(req, items, row):
    """Keep the billing delegate's existing local vs Desktop API."""
    if not row.get('po_number'):
        return None
    candidate=evidence.resolve(req,items,row)
    if candidate.status=='missing' or candidate.status=='linked' and not candidate.scope:
        return None
    return candidate


def describe(req, view):
    from app.routers import pds_purchase_orders as orders
    if view.get('inbox_folder') in ('Trash','Reviewed') or not getattr(req.app.state,'data_dir',None):
        return
    if not hasattr(req.state,'shipment_orders'):
        req.state.shipment_orders = orders._read(orders._paths(req,create=False)[0], [])
    candidate = evidence.resolve(req,req.state.shipment_orders,view)
    if candidate.status=='waiting' and not view.get('pickup_pending') and (
            view.get('auto_intake')!='waiting' or view.get('waiting_company')!=candidate.scope):
        # An unknown number alone does not mean a Web Connector retry was scheduled.
        candidate.status='review'
    detail = candidate.review()
    if view.get('pickup_pending'):
        detail['summary']=('Confirm will-call pickup for '+candidate.order['po_number']
                           if detail['status']=='linked' else 'Confirm will-call pickup availability')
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
    if choose([*others,candidate],row,resolved=candidate) is candidate:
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
    recheck(req,after_sync=True)


def recheck(req, *, after_sync=False):
    """Recover recent untouched PO mail without making scrolling or polling a full-table replay."""
    import time
    from datetime import datetime, timedelta, timezone
    from app.routers import pds_moses_center as center, pds_purchase_orders as orders
    from app.services import moses_mail_actions as actions

    state=req.app.state
    base=getattr(state,'data_dir',None)
    if not base or not (Path(base)/'moses_intake.sqlite3').is_file():
        return
    try:
        po_file=orders._paths(req,create=False)[0]
        revision=po_file.stat().st_mtime_ns if po_file.is_file() else 0
        previous,expires=getattr(state,'po_evidence_checked',(None,0))
        if not after_sync and revision==previous and time.monotonic()<expires:
            return
        state.po_evidence_checked=(revision,time.monotonic()+300)
        for key in ('shipment_index','shipment_orders'):
            if hasattr(req.state,key):
                delattr(req.state,key)
        cutoff=(datetime.now(timezone.utc)-timedelta(days=30)).isoformat()
        with center.database(req) as db:
            pending=db.execute("""SELECT source,data FROM
                    (SELECT source,data FROM cases ORDER BY rowid DESC LIMIT 1500)
                WHERE json_extract(data,'$.state')='Review'
                AND json_extract(data,'$.created')>=?
                AND json_extract(data,'$.kind') IN ('Shipment','Order confirmation','Will-call pickup')
                AND json_extract(data,'$.auto_intake') IN ('pending','waiting','checked')
                LIMIT 100""",(cutoff,)).fetchall()
        for source,data in reversed(pending):
            try:
                if actions.eligible_recheck(json.loads(data)):
                    actions.process(req,source,recheck=True)
            except (HTTPException,OSError,ValueError,KeyError,TypeError,sqlite3.Error):
                log.exception('Deferred PO notice remains in review')
    except (HTTPException,OSError,ValueError,KeyError,TypeError,sqlite3.Error):
        log.exception('PO recheck unavailable. Original mail retained.')
