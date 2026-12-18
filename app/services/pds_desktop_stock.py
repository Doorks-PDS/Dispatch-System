"""Cumulative Desktop receipt quantities -> the shared PDS receiving journal.

First observation of an existing receipt is a baseline, never an opening count.
Only a completed company snapshot can advance the journal. No Desktop writes.
"""
from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from uuid import uuid4

from app.services import pds_delivery_lines as delivery, pds_desktop_directory as directory
from app.services import pds_desktop_items as items
from app.services import pds_desktop_references as refs, pds_quickbooks_numbering as numbering
from app.services.doorks_po_lock import po_write_lock


def units(value):
    try:
        n = Decimal(str(value or '0'))
        if n.is_finite() and 0 <= n <= 1000000 and n == int(n):
            return int(n)
    except InvalidOperation:
        pass
    raise ValueError('Check fractional or invalid quantities')


def targets(order):
    result = {}
    for line in order['lines']:
        key = line.get('item_id')
        qty = units(line.get('received'))
        if not key or key in result or line.get('grouped') or line.get('closed'):
            raise ValueError('Check grouped, closed, repeated or unidentified items')
        if line.get('unit','').strip().lower() not in ('','ea','each','unit','pc','piece'):
            raise ValueError('Confirm the unit of measure')
        ordered = units(line['quantity'])
        if not ordered or qty > ordered or (order['status']=='Received' and qty!=ordered):
            raise ValueError('Check ordered and received quantities')
        result[key] = (ordered,qty)
    return result


def reconcile(remote, local, events, catalog, parts, baseline, scope, now):
    """Return every proposed line together or hold the entire order for review."""
    if remote['status']=='Closed' or not remote.get('po_number'):
        raise ValueError('Verify closed or unnumbered purchase order')
    requested = targets(remote)
    if not requested:
        raise ValueError('Missing item lines')
    if baseline and set(baseline)!=set(requested):
        raise ValueError('Desktop lines changed since opening snapshot')
    ident = local['id'] if local else remote['id']
    prior = [e for e in events if e['po_id']==ident or e.get('desktop_id')==remote['id']]
    if any(e['po_id']!=ident or e.get('desktop_id',remote['id'])!=remote['id'] for e in prior):
        raise ValueError('PO association changed. Check earlier receipts')
    rows = {}
    if local:
        if local.get('deleted_at'):
            raise ValueError('Check removed local PO')
        if local.get('status','').casefold() not in ('ordered','sent','partially received','received','on order','submitted','shipped'):
            raise ValueError('Check local order status')
        lines,legacy = delivery.view(local,prior)
        if legacy:
            raise ValueError('Allocate the previous delivery first')
        index = delivery.number_index(catalog)
        for line in lines:
            if line.get('part_id') and line['part_id'] not in catalog:
                raise ValueError('Review the removed or inactive part on this PO')
            pid = delivery.resolve_part(line,catalog,index)
            if not pid or pid in rows:
                raise ValueError('Check local catalog matches')
            rows[pid] = line
        if local.get('status','').lower()=='received' and not prior:
            raise ValueError('Local order already marked received without line counts')
    result = []
    for e in prior:
        if e.get('desktop_id') and (e.get('desktop_scope')!=scope or e.get('desktop_item') not in requested
                or parts.get(e['desktop_item'])!=[e.get('part_id')]):
            raise ValueError('Desktop item or catalog association changed')
    used = set()
    for key,(ordered,qty) in requested.items():
        ids = parts.get(key,[])
        if len(ids)!=1 or ids[0] not in catalog or ids[0] in used:
            raise ValueError('Link each Desktop item to one active physical part')
        pid = ids[0]
        used.add(pid)
        row = rows.get(pid,{})
        if local and (not row or units(row['ordered'])!=ordered):
            raise ValueError('Desktop and local PO parts or quantities differ')
        recorded = units(row['received']) if local else sum(units(e['quantity']) for e in prior if e['part_id']==pid)
        origin = baseline.get(key,0)
        posted = max([origin]+[units(e['desktop_received']) for e in prior if e.get('desktop_item')==key])
        if qty < posted:
            raise ValueError('Receipt decreased. Verify stock before adjusting')
        # Carry opening counts as receiving history only. They can be counted
        # separately after a physical check, never silently added to stock.
        if origin and local and 0 < recorded < origin:
            raise ValueError('Reconcile existing Desktop receipts with local history')
        opening = origin if local and not recorded else 0
        for amount,is_opening in ((opening,True),(qty-max(recorded,posted),False)):
            if amount<=0:
                continue
            label='Opening history only · QB PO ' if is_opening else 'QuickBooks PO '
            result.append(dict(id=uuid4().hex,request_id='desktop-'+uuid4().hex,po_id=ident,
                po_number=local['po_number'] if local else remote['po_number'],supplier=remote['supplier'],
                reference=label+remote['po_number'],line_key=row.get('key') or remote['id']+'-'+key,
                sku=catalog[pid].get('part_number',''),description=catalog[pid].get('description',''),
                part_id=pid,quantity=amount,warehouse=not is_opening,to_inventory=not is_opening,backorder=qty<ordered,
                created_at=now,created_by='QuickBooks Desktop',desktop_id=remote['id'],desktop_item=key,
                desktop_scope=scope,desktop_received=origin if is_opening else qty,opening_history=is_opening))
    if local and set(rows)!=used:
        raise ValueError('Additional local lines require review')
    return result


def path(req):
    from app.routers import pds_purchase_orders as po
    return po._receive_journal(req,'pds').with_name('desktop_counts.json')


def receipt_links(req, db, record, current, numbers_seen):
    """Use the same exact part links as posting, even before a Hub visit."""
    scope = directory.company_scope(record)
    parts = defaultdict(list)
    run = items.status(record).get('run')
    # Older workspaces could record office-approved part links before item
    # snapshots existed. Never use that fallback for a missing or foreign run
    # on a current connection, or for a link learned by an earlier auto-match.
    if not run and ('item_catalog' in record or record.get('verified_at')):
        return parts
    for pid, key, actor in db.execute("SELECT local,remote,actor FROM links WHERE company=? AND kind='parts'", (scope,)):
        if not run and (not actor or actor == 'automatic-exact'):
            continue
        parts[key].append(pid)
    if not run:
        return parts
    names = defaultdict(set)
    for order in current:
        number = order.get('po_number')
        if (order.get('status') not in ('Received', 'Partially received') or not number
                or numbers_seen[number] != 1 or not order.get('vendor_id') or not order.get('supplier')):
            continue
        try:
            targets(order)
        except (KeyError, TypeError, ValueError):
            continue  # reconcile reports the order-level reason below.
        for line in order['lines']:
            names[line['item_id']].add(items.key(line.get('item')))
    stale = directory.stale_auto_parts(req, db, record, names.keys() & parts.keys())
    if any(key not in parts or parts[key][0].startswith('line-') for key in names):
        links = directory.auto_link_exact(req, db, record, 'parts', receipt_names=names)
        for pid, key in links.items():
            parts[key] = [pid]
    # A saved sales line can legitimately point to a service. It must never
    # become a physical stock receipt. Hold renamed or inactive targets too.
    for key in names.keys() & parts.keys():
        target = db.execute("""SELECT d.full_key,t.entity FROM desktop_items d
            JOIN desktop_item_types t ON d.run=t.run AND d.id=t.id
            WHERE d.run=? AND d.id=? AND d.category='line'""", (run, key)).fetchone()
        if (key in stale or not target or target['entity'] not in items.EXACT_TYPES['part']
                or names[key] - {'', target['full_key']}):
            del parts[key]
    return parts


def sync(req,record,previous,current):
    from app.routers import pds_purchase_orders as po
    scope = directory.company_scope(record)
    if not current and not previous and not path(req).exists():
        return
    now = datetime.now(timezone.utc).isoformat()
    with po_write_lock(req,'pds'), po._lock:
        state = po._read(path(req),{})
        if state and state['scope']!=scope:
            raise ValueError('Inventory is associated with a different Desktop company')
        if not state:
            baseline = {}
            for order in previous or current:
                if order['status']!='On order':
                    try:
                        baseline[order['id']] = {k:q for k,(_,q) in targets(order).items()}
                    except ValueError:
                        baseline[order['id']] = None
            state = dict(scope=scope,baseline=baseline)
            po._write(path(req),state)
        catalog = {pid: row for pid, row in delivery.stock_catalog(req).items()
                   if (row.get('item_type') or 'part') == 'part' and row.get('active') is not False
                   and not any(row.get(field) for field in ('deleted_at', 'archived_at', 'deactivated_at',
                                                            'supplier_quote_id', 'supplier_quote_number'))}
        numbers_seen=Counter(r['po_number'] for r in current)
        parts = defaultdict(list)
        suppliers = {}
        if directory.database(req).is_file():
            with directory.connection(req) as db:
                suppliers=dict(db.execute("SELECT local,remote FROM links WHERE company=? AND kind='suppliers'",(scope,)))
                parts = receipt_links(req, db, record, current, numbers_seen)
        linked = defaultdict(set)
        for key,v in refs.receipts(req,record).items():
            if key.startswith('supplier_po:'):
                linked[key.split(':',1)[1]].add(v['txn'])
        references=numbering._references(req)
        for key,v in references.items():
            if key.startswith('supplier_po:') and v.get('quickbooks_company_id')==scope and v.get('quickbooks_record_id'):
                linked[key.split(':',1)[1]].add(v['quickbooks_record_id'])
        orders_path = po._paths(req,create=False)[0]
        orders = po._read(orders_path,[])
        events = po._receive_events(req,'pds')
        pending = []
        changed = False
        start = len(events)
        for remote in current:
            if remote['status']=='On order' and not any(e.get('desktop_id')==remote['id'] for e in events):
                continue
            numbers = [n for n,txns in linked.items() if remote['txn'] in txns]
            locals_ = [o for o in orders if o['po_number'] in numbers]
            local = locals_[0] if len(locals_)==1 else None
            base = state['baseline'].get(remote['id'],{})
            try:
                if numbers_seen[remote['po_number']]!=1:
                    raise ValueError('Duplicate Desktop PO number')
                if not remote.get('vendor_id') or not remote.get('supplier'):
                    raise ValueError('Verify supplier identity')
                if base is None:
                    raise ValueError('Check opening receipt quantities')
                if numbers and (not local or len(numbers)!=1 or len(linked[numbers[0]])!=1):
                    raise ValueError('Verify PO association')
                if local:
                    from app.services.pds_desktop_numbers import source_hash
                    ref=references.get('supplier_po:'+local['po_number'],{})
                    if ref and (ref.get('quickbooks_company_id')!=scope or
                            ref.get('source_hash')!=source_hash('supplier_po',local) or
                            ref.get('quickbooks_number')!=remote['po_number']):
                        raise ValueError('Verify changed order or QuickBooks reference')
                    vendor=suppliers.get(local.get('supplier_id'))
                    if (vendor and vendor!=remote.get('vendor_id')) or (not vendor and (
                            not remote.get('supplier') or
                            str(local.get('vendor') or '').strip().casefold()!=remote['supplier'].strip().casefold())):
                        raise ValueError('Verify supplier on the linked PO')
                if not local and any(ref.get('quickbooks_company_id')==scope and
                        ref.get('quickbooks_number')==remote['po_number'] for key,ref in references.items()
                        if key.startswith('supplier_po:')):
                    raise ValueError('Verify the earlier Desktop transaction link')
                if not local and any(o['po_number']==remote['po_number'] or
                    str(o.get('quickbooks_number') or '')==remote['po_number'] for o in orders):
                    raise ValueError('Check possible duplicate order')
                additions = reconcile(remote,local,events,catalog,parts,base,scope,now)
                events.extend(additions)
                if local and remote['status']=='Received' and local.get('status')!='Received' and any(
                        e.get('desktop_id')==remote['id'] for e in events):
                    local.update(status='Received',received_status='Received',updated_at=now,desktop_received=True)
                    changed=True
                if base and not local:
                    raise ValueError('Opening receipts excluded. Verify current physical stock')
            except (ValueError,KeyError,TypeError) as exc:
                pending.append(dict(number=remote['po_number'],reason=str(exc) if isinstance(exc,ValueError) else 'Check order data'))
        active={r['id'] for r in current}
        for number in sorted({e['reference'] for e in events if e.get('desktop_scope')==scope and e['desktop_id'] not in active}):
            pending.append(dict(number=number,reason='Missing from the latest sync. Verify earlier stock'))
        if len(events)>start:
            po._write(po._receive_journal(req,'pds',create=True),events)
        if changed:
            po._write(orders_path,orders)
        po._write(path(req),dict(state,checked=now,
            added=sum(e['quantity'] for e in events[start:] if e.get('warehouse')),review=pending))
