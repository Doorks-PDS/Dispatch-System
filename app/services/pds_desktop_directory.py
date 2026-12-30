"""Desktop directory and company-scoped exact and reviewed identity links."""
from contextlib import closing, contextmanager, nullcontext
from datetime import datetime, timezone
import hashlib
import json
import ntpath
from pathlib import Path
import re
import sqlite3
from uuid import uuid4, UUID
from xml.etree import ElementTree as ET

from fastapi import HTTPException
from app.services import pds_qbxml
from app.services import pds_quickbooks_bridge as qb
from app.services.file_transaction import file_transaction
from app.services.pds_supplier_archive import is_archived, write_guard

TYPES = {'customers': 'Customer', 'suppliers': 'Vendor', 'vendors': 'Vendor'}
PAGE = 75
PACKED_NAME = "replace(replace(replace(replace(lower(json_extract(data,'$.name')), ' ', ''), '-', ''), '.', ''), ',', '')"
FIELDS = {'customers': {'email': 'email', 'phone': 'phone_number', 'address': 'billing_address'},
          'vendors': {'email': 'email', 'phone': 'phone', 'address': 'address', 'contact': 'contact'},
          'suppliers': {'email': 'email', 'phone': 'phone', 'address': 'address', 'contact': 'contact'}}


def now():
    return datetime.now(timezone.utc).isoformat()


def norm(s):
    return ' '.join(re.findall(r'[^\W_]+', str(s or '').casefold()))


def company_scope(record):
    return hashlib.sha256(json.dumps([record['username'], ntpath.normcase(record['file']),
                                      record.get('company', '').casefold()]).encode()).hexdigest()


def database(request):
    return Path(request.app.state.data_dir) / 'pds_desktop_directory.sqlite3'


def ensure_billing_links(db):
    # A local account has one payer per company. Only customer records may share it.
    index = "desktop_unique_noncustomer_target"
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='index' AND name=?", (index,)).fetchone():
        return
    db.execute("BEGIN IMMEDIATE")
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='index' AND name=?", (index,)).fetchone():
        db.commit()
        return
    old = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='links'").fetchone()
    if old:
        db.execute("ALTER TABLE links RENAME TO links_before_shared_billing")
    db.execute("""CREATE TABLE links (company TEXT, kind TEXT, local TEXT, remote TEXT,
        actor TEXT, approved TEXT, PRIMARY KEY(company,kind,local))""")
    if old:
        db.execute("INSERT INTO links SELECT company,kind,local,remote,actor,approved FROM links_before_shared_billing")
        db.execute("DROP TABLE links_before_shared_billing")
    db.execute(f"CREATE UNIQUE INDEX {index} ON links(company,kind,remote) WHERE kind != 'customers'")
    db.execute("CREATE INDEX desktop_billing_target ON links(company,kind,remote)")
    db.commit()


@contextmanager
def connection(request):
    if getattr(request, '_read_only_report', False) is True:
        # A background report must never initialize or migrate this database.
        with closing(sqlite3.connect(database(request).resolve().as_uri() + '?mode=ro', uri=True, timeout=1)) as db:
            db.row_factory = sqlite3.Row
            yield db
        return
    with closing(sqlite3.connect(database(request), timeout=10)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute('CREATE TABLE IF NOT EXISTS names (run TEXT, entity TEXT, id TEXT, search TEXT, data TEXT, PRIMARY KEY(run,entity,id))')
        db.execute(f'CREATE INDEX IF NOT EXISTS desktop_name_spelling ON names(run,entity,{PACKED_NAME})')
        ensure_billing_links(db)
        db.execute("""CREATE TABLE IF NOT EXISTS desktop_items (
            run TEXT, id TEXT, name TEXT, full_key TEXT, leaf_key TEXT, part TEXT, part_key TEXT,
            category TEXT, tax_rate TEXT, description TEXT, description_key TEXT, PRIMARY KEY(run,id))""")
        db.execute("""CREATE TABLE IF NOT EXISTS desktop_charge_matches (
            company TEXT, identity TEXT, remote TEXT, actor TEXT, approved TEXT,
            PRIMARY KEY(company,identity))""")
        db.execute("""CREATE TABLE IF NOT EXISTS desktop_unlinked (
            company TEXT, kind TEXT, local TEXT, PRIMARY KEY(company,kind,local))""")
        db.execute("""CREATE TABLE IF NOT EXISTS desktop_item_types (
            run TEXT, id TEXT, entity TEXT, PRIMARY KEY(run,id))""")
        db.execute("""CREATE TABLE IF NOT EXISTS desktop_part_accounts (
            run TEXT, id TEXT, income TEXT, expense TEXT, PRIMARY KEY(run,id))""")
        yield db


def start(request, record, session):
    live = record.get('directory', {}).get('run', '')
    with connection(request) as db:
        db.execute('DELETE FROM names WHERE run != ?', (live,))
    session.update(stage='page_ready', entity='Customer', run=uuid4().hex,
                   sequence=2, cursor='', counts={'Customer': 0, 'Vendor': 0})


def query(session):
    entity = session['entity']
    root = ET.Element('QBXML')
    msg = ET.SubElement(root, 'QBXMLMsgsRq', onError='stopOnError')
    rq = ET.SubElement(msg, entity+'QueryRq', requestID=str(session['sequence']),
                       iterator='Continue' if session['cursor'] else 'Start')
    if session['cursor']:
        rq.set('iteratorID', session['cursor'])
    ET.SubElement(rq, 'MaxReturned').text = str(PAGE)
    if not session['cursor']:
        ET.SubElement(rq, 'ActiveStatus').text = 'ActiveOnly'
    if entity == 'Item':
        from app.services import pds_desktop_items as items
        tags = items.READ_FIELDS
    else:
        tags = ['ListID','Name','IsActive','CompanyName','Contact','Phone','Email']
        tags += ['FullName','Sublevel','ParentRef','BillAddress','Cc'] if entity == 'Customer' else ['VendorAddress']
    for tag in tags:
        ET.SubElement(rq, 'IncludeRetElement').text = tag
    return pds_qbxml.serialize(root)


def _entry(ret, entity):
    def value(field):
        return (ret.findtext(field) or '').strip()
    if value('IsActive').lower() in ('false','0'):
        return None
    if entity == 'Customer' and (value('ParentRef/ListID') or value('Sublevel') not in ('','0') or ':' in value('FullName')):
        return None  # A customer job/site is not the parent billing account.
    identifier, name = value('ListID'), value('FullName') or value('Name')
    if not identifier or len(identifier) > 64 or not name:
        raise ValueError('Missing list identity')
    addr = 'BillAddress/' if entity == 'Customer' else 'VendorAddress/'
    lines = [value(addr+'Addr'+str(i)) for i in range(1,6)]
    lines += [', '.join(filter(None,[value(addr+'City'), ' '.join(filter(None,[value(addr+'State'),value(addr+'PostalCode')]))])),
              value(addr+'Country')]
    return {'id':identifier,'name':name,'company':value('CompanyName'),'contact':value('Contact'),
            'email':value('Email'), **({'cc':value('Cc')} if entity == 'Customer' else {}), 'phone':value('Phone'),'address':'\n'.join(filter(None,lines))}


def consume(request, record, session, root):
    entity = session['entity']
    body = root.find('QBXMLMsgsRs')
    if root.tag != 'QBXML' or body is None or len(body) != 1:
        raise ValueError('Invalid list response')
    rs = body[0]
    if rs.tag != entity+'QueryRs' or rs.get('requestID') != str(session['sequence']):
        raise ValueError('Unrelated list response')
    code = rs.get('statusCode')
    rows = list(rs) if entity == 'Item' else rs.findall(entity+'Ret')
    if entity == 'Item' and code == '500' and not rows and rs.get('statusSeverity','').lower() == 'warn':
        code = '1'
    elif entity == 'Item' and rs.get('statusSeverity','').lower() != 'info':
        raise ValueError('Incomplete item list')
    if code not in ('0','1') or (code == '1' and (rows or (entity != 'Item' and rs.get('statusSeverity','').casefold() != 'info'))):
        raise ValueError('Unsuccessful list response')
    remaining = int(rs.get('iteratorRemainingCount', '0' if code == '1' else '-1'))
    if remaining < 0 or len(rows) > PAGE or (remaining and not rows):
        raise ValueError('Incomplete page')
    if session['cursor'] and remaining >= session['remaining']:
        raise ValueError('Desktop iterator did not advance')
    session['remaining'] = remaining
    cursor = rs.get('iteratorID','')
    if remaining:
        UUID(cursor.strip('{}'))
        if session['cursor'] and cursor != session['cursor']:
            raise ValueError('Iterator changed')
    if entity == 'Item':
        from app.services import pds_desktop_items as items
        items.save_page(request, record, session, rows, remaining)
        session.update(stage='page_ready' if remaining else 'verified', sequence=session['sequence']+1,
                       cursor=cursor if remaining else '')
        return '50' if remaining else '100'
    entries = [entry for row in rows if (entry := _entry(row, entity)) is not None]
    with connection(request) as db:
        for entry in entries:
            db.execute('INSERT OR REPLACE INTO names VALUES (?,?,?,?,?)', (
                session['run'],entity,entry['id'],norm(entry['name']+' '+entry['company']),json.dumps(entry)))
        session['counts'][entity] = db.execute('SELECT COUNT(*) FROM names WHERE run=? AND entity=?',
                                                (session['run'],entity)).fetchone()[0]
    session.update(stage='page_ready', sequence=session['sequence']+1, cursor=cursor if remaining else '')
    if remaining:
        return '25' if entity == 'Customer' else '75'
    if entity == 'Customer':
        session['entity'] = 'Vendor'
        return '50'
    record['directory'] = {'run':session['run'],'company':company_scope(record),
                           'updated_at':now(), 'counts':session['counts']}
    record.pop('directory_requested',None)
    session['stage'] = 'verified'
    return '100'


def summary(record):
    catalog = record.get('directory', {})
    if not record.get('company') or catalog.get('company') != company_scope(record):
        catalog = {}
    return {'run':catalog.get('run',''),'updated_at':catalog.get('updated_at',''),
            'counts':catalog.get('counts',{}), 'requested':bool(record.get('directory_requested'))}


@contextmanager
def profile(request, *, require_catalog=True, ticket_setup=False):
    from app.services import pds_qbwc as desktop
    if ticket_setup:
        from app.routers.pds_scheduling import _dispatcher
        _dispatcher(request)
        desktop._check_configuration(request)
    else:
        desktop._guard(request)
    path = desktop._path(request)
    with qb._lock(path):
        record = qb._load(path)['items']
        if not record.get('verified_at') or record.get('origin') != desktop._origin():
            raise HTTPException(409, 'Verify the Desktop company first.')
        if require_catalog and not summary(record)['run']:
            raise HTTPException(409, 'Read the Desktop lists first.')
        yield path, record


def queue(request):
    from app.services import pds_qbwc as desktop
    with profile(request, require_catalog=False) as (path, record):
        record['directory_requested'] = company_scope(record)
        desktop._store(path,record)
        return summary(record)


def local_rows(request, kind):
    from app.routers import pds_purchase_orders as po
    if kind == 'customers':
        return request.app.state.crm_store.list_customers()
    path = po._supplier_path(request) if kind == 'suppliers' else po._service_vendor_path(request)
    return [r for r in po._read(path,[]) if not is_archived(r) and r.get('active') is not False]


def local_name(row,kind):
    return row.get('company_name' if kind == 'customers' else 'name','')


def source_row(request, kind, local):
    matches = [r for r in local_rows(request,kind) if r.get('id') == local]
    if len(matches) != 1:
        raise HTTPException(409, 'The Doorks record changed. Select it again.')
    return matches[0]


def link_row(db, scope, kind, local):
    row = db.execute('SELECT remote FROM links WHERE company=? AND kind=? AND local=?',
                     (scope,kind,local)).fetchone()
    return row['remote'] if row else ''


def contacts_conflict(local, remote, kind="customers"):
    """Never silently merge conflicting billing evidence or substitute a service address."""
    from email.utils import getaddresses

    def emails(row):
        values = [str(row.get(k) or '').replace(';', ',') for k in ('email', 'invoice_email', 'contact_emails')]
        return {email.casefold() for _, email in getaddresses([v for v in values if v.strip()]) if email}

    def phone(row):
        num = re.sub(r'\D', '', str(row.get('phone_number') or row.get('phone') or ''))
        return num[1:] if len(num) == 11 and num.startswith('1') else num

    a, b = emails(local), emails(remote)
    if a and b and a.isdisjoint(b):
        return True
    address = local.get('billing_address') if kind == 'customers' else local.get('address')
    return any(x and y and x != y for x,y in (
        (phone(local), phone(remote)),
        (norm(address), norm(remote.get('address'))),
    ))


def is_auto_link_suppressed(db, scope, kind, local):
    return db.execute("SELECT 1 FROM desktop_unlinked WHERE company=? AND kind=? AND local=?",
                      (scope, kind, local)).fetchone() is not None


def stale_auto_parts(request, db, record, remote_ids):
    """Check machine-made links against both current catalogs without writing."""
    if not remote_ids:
        return set()
    scope = company_scope(record)
    saved = {local:remote for local,remote in db.execute(
        "SELECT local,remote FROM links WHERE company=? AND kind='parts' AND actor='automatic-exact'",
        (scope,)) if remote in remote_ids}
    if not saved:
        return set()
    valid = auto_link_exact(request, db, record, 'parts', recheck=saved)
    return set(saved.values()) - set(valid.values())


def auto_link_exact(request, db, record, kind, rows=None, *, receipt_names=None, recheck=None):
    """Called with the company lock held, only from PDS admin/verified connector flows."""
    from collections import Counter, defaultdict
    from app.services import pds_desktop_items as items, pds_desktop_masters as masters
    if not record.get('verified_at') or kind not in masters.KINDS:
        return {}
    run = items.status(record).get('run') if kind == 'parts' else summary(record)['run']
    if not run:
        return {}
    scope = company_scope(record)
    sources = rows if rows is not None else masters.sources(request, kind)
    def name(row):
        return items.key(row.get('part_number') if kind == 'parts' else local_name(row, kind))

    # A common name, an inactive prior target, and a shared payer all need an explicit choice.
    local_names = Counter(name(row) for row in sources)
    local_ids = Counter(row.get('id') for row in sources)
    occupied = dict(db.execute("SELECT local,remote FROM links WHERE company=? AND kind=?", (scope,kind)))
    if recheck is not None:
        occupied = {local:remote for local,remote in occupied.items() if recheck.get(local) != remote}
    busy = {entry.get('local') for entry in record.get('master_queue', {}).values()
            if entry.get('scope') == scope and entry.get('kind') == kind
            and entry.get('state') not in ('blocked','rejected')}
    skipped = {x[0] for x in db.execute("SELECT local FROM desktop_unlinked WHERE company=? AND kind=?", (scope,kind))}
    pending = [row for row in sources if row.get('id') and name(row) and local_ids[row['id']]==1
               and local_names[name(row)]==1 and row['id'] not in occupied
               and row['id'] not in busy and row['id'] not in skipped
               and row.get('active') is not False and not row.get('archived_at') and not row.get('deleted_at')
               and not row.get('deactivated_at')]
    if not pending:
        return {}
    wanted = {name(row) for row in pending}
    by_key = defaultdict(dict)
    history = defaultdict(set)
    if kind == 'parts':
        for row in db.execute("""SELECT d.id,d.name,d.full_key,d.leaf_key,d.part_key,t.entity
                FROM desktop_items d LEFT JOIN desktop_item_types t ON d.run=t.run AND d.id=t.id
                WHERE d.run=? AND d.category='line'""", (run,)):
            for alias in (row['full_key'],row['leaf_key'],row['part_key']):
                if alias in wanted:
                    by_key[alias][row['id']] = row
        from app.services import pds_desktop_posting as posting
        by_code = {'code:' + name(row): row['id'] for row in pending}
        for identity, remote in db.execute("SELECT identity,remote FROM desktop_charge_matches WHERE company=?", (scope,)):
            if identity in by_code:
                history[by_code[identity]].add(remote)
        for post in qb._load(posting.journal(request))['items'].values():
            if post.get('scope')!=scope or post.get('state') not in ('created','issued','queued'):
                continue
            values=post.get('values',{})
            for line in values.get('lines',[]):
                key='item:'+str(line.get('item',''))
                local = line.get('local_id') or by_code.get(items.reusable_key(line))
                if local:
                    history[local].add(post.get('ids',{}).get(key) or values.get('expected_ids',{}).get(key))
    else:
        for row in db.execute("SELECT data FROM names WHERE run=? AND entity=?", (run,TYPES[kind])):
            target = json.loads(row[0])
            key = items.key(target['name'])
            if key in wanted and target.get('active') is not False:
                by_key[key][target['id']] = target
    candidates = {}
    for row in pending:
        matches = by_key[name(row)]
        if len(matches)!=1:
            continue
        remote, target = next(iter(matches.items()))
        local = row['id']
        if kind == 'parts':
            if row.get('supplier_quote_id') or row.get('supplier_quote_number') or row.get('item_type')=='quote':
                continue
            valid = items.EXACT_TYPES.get(row.get('item_type') or 'part', ())
            if target['entity'] not in valid or history[local] - {remote}:
                continue
            if name(row) not in (target['full_key'], target['leaf_key']):
                continue  # A manufacturer number alone can describe multiple variants.
        elif ':' in target['name'] or contacts_conflict(row, target, kind):
            continue
        candidates[local] = (remote, target, name(row))
    usage = Counter(occupied.values()) + Counter(remote for remote, _, _ in candidates.values())
    owners = {remote: local for local, remote in occupied.items() if kind == 'parts' and local.startswith('line-')}
    linked = {}
    for local, (remote, target, code) in candidates.items():
        if recheck is not None:
            if usage[remote] == 1 and recheck.get(local) == remote:
                linked[local] = remote
            continue
        # Resolve collisions across the entire catalog before narrowing to PO
        # lines. A stale item-list snapshot cannot identify a renamed receipt.
        if receipt_names is not None:
            if (kind != 'parts' or target['entity'] not in items.EXACT_TYPES['part']
                    or receipt_names.get(remote) != {target['full_key']}):
                continue
        if usage[remote] == 1:
            changed = db.execute("""INSERT OR IGNORE INTO links (company,kind,local,remote,actor,approved)
                SELECT ?,?,?,?,?,? WHERE NOT EXISTS
                (SELECT 1 FROM links WHERE company=? AND kind=? AND remote=?)""",
                (scope, kind, local, remote, 'automatic-exact', now(), scope, kind, remote))
            if changed.rowcount:
                linked[local] = remote
        elif (usage[remote] == 2 and remote in owners and owners[remote] not in local_ids
                and target['entity'] in items.EXACT_TYPES['part']
                and masters.recover_typed_part(db, record, local, owners[remote], target, code)):
            linked[local] = remote
    return linked


def search_words(term):
    words = norm(term).split()
    if len(words) > 1 and words[0] in ('the', 'a', 'an'):
        words = words[1:]
    return words


def compact_name(name):
    return ''.join(search_words(name))


def search_names(db, record, kind, term, *, linked='', suggestion=''):
    # Stored directories from older Web Connector reads use a space-normalized search column.
    words = search_words(term) if term.strip() else search_words(suggestion)[:1]
    compact = "replace(search,' ','')"
    filters = ' AND '.join(f'instr({compact}, ?) > 0' for _ in words) or '1'
    run = summary(record)['run']
    rows = db.execute(f"""SELECT data FROM names WHERE run=? AND entity=? AND (id=? OR ({filters}))
        ORDER BY (id=?) DESC, (replace(lower(json_extract(data,'$.name')),' ','')=?) DESC, search, id LIMIT 41""",
        (run, TYPES[kind], linked, *words, linked, compact_name(term or suggestion))).fetchall()
    items = [json.loads(r['data']) for r in rows[:40]]
    if kind == 'customers' and items:
        marks = ','.join('?' for _ in items)
        counts = dict(db.execute(f"SELECT remote,count(*) FROM links WHERE company=? AND kind='customers' AND remote IN ({marks}) GROUP BY remote",
                                 (company_scope(record), *(item['id'] for item in items))))
        for item in items:
            item['billing_links'] = counts.get(item['id'], 0)
    return {'run':run, 'items':items, 'more':len(rows)>40}


def browse(request, kind, local, term):
    with profile(request) as (_,record), connection(request) as db:
        run = record['directory']['run']
        if not local:
            words = search_words(term)
            matches = [dict(id=r['id'],name=local_name(r,kind), address=r.get('billing_address') or r.get('address',''))
                       for r in local_rows(request,kind) if r.get('id') and local_name(r,kind)
                       and all(w in compact_name(local_name(r,kind)) for w in words)]
            matches.sort(key=lambda r:(norm(r['name']) != norm(term),r['name'].casefold()))
            return {'items':matches[:40], 'more':len(matches)>40}
        source = source_row(request,kind,local)
        name = local_name(source,kind)
        # Directory searches remain read-only. Sync and document review save exact links.
        linked = link_row(db,company_scope(record),kind,local)
        matches = search_names(db, record, kind, term, linked=linked, suggestion=name)
        return {**matches, 'local_name':name, 'fields':{k:source.get(v,'') or '' for k,v in FIELDS[kind].items()},
                'linked_id':linked}


def reviewed_target(db, record, kind, run, remote):
    if not run or run != summary(record)['run']:
        raise HTTPException(409,'The Desktop lists were refreshed. Review the match again.')
    row = db.execute('SELECT data FROM names WHERE run=? AND entity=? AND id=?',(run,TYPES[kind],remote)).fetchone()
    if not row:
        raise HTTPException(409,'That active QuickBooks record is no longer available.')
    return json.loads(row['data'])


def approve(request, kind, local, run, remote, previous, name, shared_billing=False):
    with profile(request) as (_,record), connection(request) as db:
        if local_name(source_row(request,kind,local),kind) != name:
            raise HTTPException(409,'The Doorks account name changed. Review it again.')
        target = reviewed_target(db,record,kind,run,remote)
        return save_link(request, db, record, kind, local, target, previous, shared_billing=shared_billing)


def check_shared_billing(db, scope, local, remote, acknowledged):
    if not acknowledged and db.execute(
        "SELECT 1 FROM links WHERE company=? AND kind='customers' AND remote=? AND local!=? LIMIT 1",
        (scope, remote, local or ''),
    ).fetchone():
        raise HTTPException(409, 'Another Doorks customer uses this payer. Review and select Use shared billing account.')


def save_link(request, db, record, kind, local, target, previous, *, shared_billing=False):
    remote = target['id']
    scope = company_scope(record)
    existing = link_row(db,scope,kind,local)
    if existing == remote:
        if kind == 'parts' and previous == remote:
            # An explicit office confirmation can endorse a renamed SKU.
            db.execute("""UPDATE links SET actor=?, approved=? WHERE company=? AND kind='parts'
                AND local=? AND remote=? AND actor='automatic-exact'""",
                (str(request.state.auth_user['id']), now(), scope, local, remote))
        return {'name':target['name']}
    if existing != previous:
        raise HTTPException(409,'Another user changed this match. Review it again.')
    if kind == 'customers':
        check_shared_billing(db, scope, local, remote, shared_billing)
    try:
        db.execute('INSERT INTO links VALUES (?,?,?,?,?,?) ON CONFLICT(company,kind,local) DO UPDATE SET remote=excluded.remote, actor=excluded.actor, approved=excluded.approved',
                   (scope,kind,local,remote,str(request.state.auth_user['id']),now()))
    except sqlite3.IntegrityError as exc:
        raise HTTPException(409,'That QuickBooks entry is already linked to another Doorks record of this type.') from exc
    return {'name':target['name']}


def unlink_customer(request, local, remote, run):
    with profile(request) as (_, record), connection(request) as db:
        if run != summary(record)['run']:
            raise HTTPException(409, 'The directory changed. Review the current billing link.')
        source_row(request, 'customers', local)
        changed = db.execute("DELETE FROM links WHERE company=? AND kind='customers' AND local=? AND remote=?",
                             (company_scope(record), local, remote)).rowcount
        if not changed:
            raise HTTPException(409, 'The billing link changed. Refresh the current customer.')
        db.execute("INSERT OR IGNORE INTO desktop_unlinked VALUES (?,?,?)", (company_scope(record), 'customers', local))
        return {'unlinked': True}


def copy_fields(request, kind, local, run, remote, previous):
    from app.routers import pds_purchase_orders as po
    if not previous or not previous.keys() <= FIELDS[kind].keys():
        raise HTTPException(422,'Select contact fields to update.')
    with profile(request) as (_,record), connection(request) as db:
        target = reviewed_target(db,record,kind,run,remote)
        if link_row(db,company_scope(record),kind,local) != remote:
            raise HTTPException(409,'Review the current account link first.')
        store = request.app.state.crm_store if kind == 'customers' else None
        lock = file_transaction(store.customers_path) if kind == 'customers' else po._lock
        # Use the same lock order as ordinary supplier edits.
        with (write_guard(request) if kind == 'suppliers' else nullcontext()), lock:
            row = source_row(request,kind,local)
            updates = {}
            for key, old in previous.items():
                field = FIELDS[kind][key]
                value = target[key]
                if not value or len(value) > (500 if kind == 'customers' and key == 'address' else 250):
                    raise HTTPException(422,'Review the selected value in the customer or vendor profile.')
                if (row.get(field) or '') not in (old,value):
                    raise HTTPException(409,'Contact information changed in Doorks. Review the current values first.')
                updates[field] = value
            if kind == 'customers':
                store.update_customer(local,updates)
            else:
                path = po._supplier_path(request) if kind == 'suppliers' else po._service_vendor_path(request)
                rows = po._read(path,[])
                for item in rows:
                    if item['id'] == local:
                        item.update(updates,updated_at=now())
                po._write(path,rows)
        return {'updated':list(previous)}


def reference(request, kind, local, name):
    from app.services import pds_qbwc as desktop
    if qb._mode(request) != 'desktop' or not database(request).exists():
        return None
    path = desktop._path(request)
    with qb._lock(path):
        record = qb._load(path)['items']
        run = summary(record)['run']
        if not run or record.get('origin') != desktop._origin():
            return None
        return reference_for(request, record, kind, local, name)


def reference_for(request, record, kind, local, name, *, auto_match=False):
    sources = local_rows(request,kind)
    choices = [r for r in sources if
               (r.get('id') == local if local else norm(local_name(r,kind)) == norm(name))]
    if len(choices) != 1 or not choices[0].get('id'):
        return None
    with connection(request) as db:
        remote = link_row(db, company_scope(record), kind, choices[0]['id'])
        if auto_match and not remote:
            # Inline document review can precede a visit to the hub. Apply the same
            # one-to-one checks against the whole directory, including prior unlinks.
            from app.services.pds_desktop_items import key
            if local or (key(name) and key(name) == key(local_name(choices[0], kind))):
                remote = auto_link_exact(request, db, record, kind, sources).get(choices[0]['id'])
        row = db.execute('SELECT data FROM names WHERE run=? AND entity=? AND id=?',
                         (summary(record)['run'], TYPES[kind], remote)).fetchone()
        if row:
            return {'list_id':remote,'name':json.loads(row['data'])['name']}
    return None


def annotate_matches(request, rows, kind):
    from app.services import pds_qbwc as desktop
    customer = kind == 'customers'
    candidates = rows.values() if customer else [
        r for r in rows.values() if r.get('handoff_status') == 'prepared_for_review'
        or (r.get('ready') and r.get('handoff_status') == 'not_prepared')]
    if not candidates or qb._mode(request) != 'desktop' or not database(request).exists():
        return
    with qb._lock(desktop._path(request)):
        record = qb._load(desktop._path(request))['items']
        run = summary(record)['run']
        if not run or record.get('origin') != desktop._origin():
            return
        sources = local_rows(request,kind)
        with connection(request) as db:
            auto_link_exact(request,db,record,kind,sources)
            linked = {row['local']: json.loads(row['data']) for row in db.execute(
                'SELECT links.local,names.data FROM links JOIN names ON names.id=links.remote '
                'WHERE links.company=? AND links.kind=? AND names.run=? AND names.entity=?',
                (company_scope(record),kind,run,TYPES[kind]))}
        by_name = {}
        by_id = set()
        for acct in sources:
            by_name.setdefault(norm(local_name(acct,kind)),[]).append(acct['id'])
            by_id.add(acct['id'])
        for row in candidates:
            local = row.get('customer_id' if customer else 'supplier_id')
            matches = [local] if local else by_name.get(norm(row.get('customer' if customer else 'vendor')),[])
            if len(matches) == 1 and matches[0] in by_id:
                row['local_account_id'] = matches[0]
                if matches[0] in linked:
                    row['matched_account'] = linked[matches[0]]['name']
                    row['matched_list_id'] = linked[matches[0]]['id']
