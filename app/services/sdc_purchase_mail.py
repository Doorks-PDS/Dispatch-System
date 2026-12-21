"""Link incoming SDC evidence to saved orders. Email never confirms a physical receipt."""
from collections import defaultdict
from email.utils import parseaddr
from hashlib import sha256
import json
import re

from fastapi import HTTPException
from app.services.mail_filing_review import stop_requested, layout
from app.services import sdc_order_documents as orders


def _content(text):
    text = re.sub(r'https?://\S+', '', text, flags=re.I)
    return re.sub(r'(?im)^[ \t]*(?:any |have )?questions\?[ \t]*(?:contact|call|email)\b', '', text)


def needs_review(text):
    text = _content(text)
    return stop_requested(text) or bool(re.search(r"\?|\b(?:duplicate|disput\w*|void(?:ed)?|cancel(?:l?ed)?|incorrect|wrong|"
                          r"personal (?:expense|purchase|charge|receipt)|payment (?:failed|declined|reversed)|"
                          r"already (?:filed|paid|posted)|please (?:check|verify|review|confirm|advise|respond|reply|contact me)|"
                          r"(?:do not|don['’]t|not to|never) (?:process|file|pay|post|record|enter|import|link|match|attach|ship|deliver)|"
                          r"not (?:our|the right|a valid) (?:purchase order|order|po|shipment|delivery)|not an invoice|"
                          r"(?:as an? )?example only|need (?:you )?to (?:respond|reply|change|correct|update)|"
                          r"(?:po|purchase order) (?:has )?changed)\b", text, re.I))


PO = re.compile(r'\b(?:P[./]?[ \t]*O\.?|PURCHASE ORDER)[ \t]*(?:(?:NUMBER|NUM\.?|NO\.?|REF)[ \t]*)?'
                r'[:#]?[ \t]*[:#]?[ \t]*(?:PO-|-)?(\d{1,16})(?![\w/-])', re.I)
TRACK = re.compile(r'\btracking(?:[ \t]+(?:number|no\.?|code|id))?[ \t]*[#:]*[ \t]*'
                   r'((?=[A-Z\d-]*\d)[A-Z\d-]{5,48})(?![\w/-])', re.I)
VENDOR = re.compile(r'^[ \t]*(?:vendor|supplier|sold by|merchant)[ \t]*:[ \t]*([^\n|]+)', re.I|re.M)
INACTIVE = {'void','voided','draft','deleted','archived','rejected','cancelled','canceled'}


def key(value):
    return ' '.join(str(value or '').casefold().split())


def number_key(value):
    number=key(value)
    numeric=re.fullmatch(r'(?:po[- ]?)?(\d{1,16})',number)
    return str(int(numeric[1])) if numeric else number


def references(text, printed=''):
    numbers={number_key(printed)} if printed else set()
    for m in PO.finditer(text):
        numbers.add(number_key(m[1]))
        if re.match(r'[ \t]*(?:[,;/>+&]|or\b|and\b|through\b)\s*(?:PO[- ]?)?#?\s*\d',text[m.end():],re.I):
            numbers.add('multiple')
    # A range such as PO #201/202 is not a single numeric PO.
    if re.search(r'\b(?:p[./]?o\.?|purchase order)\s*(?:no\.?|number)?\s*[:#-]?\s*(?:PO-)?\d+\s*[-/]\s*\d+',text,re.I):
        numbers.add('multiple')
    return numbers


def notice(text, bill, conflicts):
    text = _content(text)
    stages = [
        ('Packing slip', r'packing (?:slip|list)'),
        ('Delayed', r'(?:shipment|delivery|package|order).{0,35}(?:delay\w*|rescheduled|back[- ]?ordered)|(?:delayed|rescheduled) (?:shipment|delivery)'),
        ('Out for delivery', r'out for delivery'),
        ('Ready for pickup', r'ready for (?:pick[- ]?up|will[- ]?call)'),
        ('Delivery reported', r'delivery confirmation|(?:order|package|shipment) (?:has |was |is |has been )?(?:arrived|delivered)'),
        ('Shipped', r'shipped|shipping confirmation|(?:order|shipment|package) (?:is )?on (?:the|its) way|in transit'),
        ('Shipment update', r'shipment|delivery update|tracking (?:#|number|update|id|code)'),
        ('Confirmed', r'order (?:confirmation|confirmed|acknowledg(?:e)?ment|has been received|has been placed)'),
    ]
    stage=next((label for label,pattern in stages if re.search(r'\b(?:'+pattern+r')',text,re.I)),None)
    if not stage or re.search(r'\?|\b(?:can you|could you|please send|please provide)\b',text,re.I):
        return
    negative=re.search(r"\b(?:not|never|hasn['’]t|didn['’]t|wasn['’]t) (?:yet |been )?(?:arriv\w*|deliver\w*|shipp?\w*|receiv\w*)\b",text,re.I)
    if negative:
        stage='Check shipment'
    label={'Packing slip':'Packing slip','Confirmed':'Order confirmation','Ready for pickup':'Order confirmation'}.get(stage,'Shipment update')
    refs=references(text,bill.get('po_number'))
    vendors={key(v):v.strip() for v in VENDOR.findall(text)}
    codes={v.upper() for v in TRACK.findall(text)}
    ambiguous=(len(refs)>1 or 'multiple' in refs or len(vendors)>1 or len(codes)>1 or
               'po_number' in conflicts or 'vendor_order_number' in conflicts)
    return dict(purchase_notice=label, purchase_stage=stage, purchase_conflict=ambiguous or bool(negative),
                po_number=(bill.get('po_number') or 'PO-'+next(iter(refs))) if len(refs)==1 and not ambiguous else '',
                vendor=next(iter(vendors.values())) if len(vendors)==1 else '',
                tracking_number=next(iter(codes)) if len(codes)==1 else '',
                vendor_order_number=bill.get('vendor_order_number',''))


def _link(po):
    supplier = str(po.get('supplier') or po.get('vendor') or '').strip()
    if (not po.get('id') or not supplier or not po.get('po_number') or po.get('deleted_at') or po.get('deleted')
            or key(po.get('status')) in INACTIVE or (po.get('vendor') and key(po['vendor'])!=key(supplier))):
        return
    return dict(id=po['id'],number=po['po_number'],vendor=supplier)


class Index:
    """Treat a name as corroboration, never as sufficient evidence by itself."""
    def __init__(self, rows):
        self.rows=rows
        self.numbers=defaultdict(list)
        self.ids=defaultdict(list)
        self.aliases=defaultdict(set)
        for row in rows:
            self.numbers[number_key(row.get('po_number'))].append(row)
            self.ids[str(row.get('id'))].append(row)
        for row in rows:
            if self.valid(row):
                self.remember(row,row['id'])

    def valid(self,row):
        return (len(self.ids[str(row.get('id'))])==1 and
                len(self.numbers[number_key(row.get('po_number'))])==1 and _link(row))

    def remember(self,fields,ident):
        for k in ('tracking_number','vendor_order_number'):
            if fields.get(k):
                self.aliases[(k,key(fields[k]))].add(ident)

    def match(self,fields):
        rows=self.numbers.get(number_key(fields.get('po_number')),[])
        if len(rows)==1 and fields.get('vendor'):
            link=self.valid(rows[0])
            if link and key(link['vendor'])==key(fields['vendor']):
                return link

    def load_history(self,db):
        for ticket in db.execute("""SELECT fields FROM tickets t LEFT JOIN inbox_folders f ON t.id=f.ticket
             WHERE kind='Inquiry' AND COALESCE(f.folder,'')!='Trash'
               AND json_extract(fields,'$.purchase_link.id') IS NOT NULL"""):
            fields=json.loads(ticket[0])
            link=self.match(fields)
            if link and link==fields.get('purchase_link') and not fields.get('purchase_conflict') and not fields.get('linked_by'):
                self.remember(fields,link['id'])

    def resolve(self,fields):
        vendor=key(fields.get('vendor'))
        if not vendor:
            return None,'Supplier not verified. Compare the order details.'
        candidates=[]
        if fields.get('po_number'):
            hits=self.numbers.get(number_key(fields['po_number']),[])
            if not hits:
                return None,'PO not found. Atlas will check again when orders load.'
            if len(hits)!=1 or not self.valid(hits[0]):
                return None,'This PO is inactive or duplicated.'
            candidates.append(hits[0]['id'])
        for k in ('tracking_number','vendor_order_number'):
            hits=self.aliases.get((k,key(fields.get(k))),set())
            if len(hits)>1:
                return None,'More than one PO uses this reference.'
            candidates.extend(hits)
        if len(set(candidates))>1:
            return None,'The order and tracking references disagree.'
        if not candidates:
            return None,'PO not found. Check the supplier or shipment details.'
        link=self.valid(self.ids[str(candidates[0])][0])
        if not link or key(link['vendor'])!=vendor:
            return None,'The supplier does not match the order.'
        supplier=fields.get('purchase_supplier')
        order=self.ids[str(candidates[0])][0]
        order_vendor=order.get('supplier_id') or order.get('vendor_id')
        if supplier and order_vendor and order_vendor!=supplier['id']:
            return None,'Sender and supplier disagree.'
        return link,''


def _read(req):
    try:
        return orders._rows(orders.workspace_path(req,'purchase_orders'))
    except HTTPException as exc:
        if exc.status_code!=500:
            raise
        return []


def current(req, fields):
    return Index(_read(req)).match(fields)


def prepare_finance(req,fields,subject,body,sender,readings):
    from app.services import pds_inquiry_reading as mail
    _,original,cover=mail.forward(subject,body,sender)
    text=layout(_content('\n'.join((subject,mail.email_request_text(original or body),*readings))))
    refs=references(text,fields.get('po_number'))
    hints=references(layout(cover)) if original else set()
    if len(refs)>1 or 'multiple' in refs or (hints and hints!=refs) or len({key(v) for v in VENDOR.findall(text)})>1:
        raise HTTPException(409,'Compare the PO and supplier on the original document.')
    if not refs:
        return
    link=current(req,dict(po_number=next(iter(refs)),vendor=fields.get('vendor')))
    if not link:
        raise HTTPException(409,'Check the supplier and PO on this document.')
    fields.update(po_number=link['number'],po_id=link['id'],purchase_link=link)


def verify_finance(req,fields):
    if fields.get('purchase_link') and current(req,fields)!=fields['purchase_link']:
        raise HTTPException(409,'The purchase order changed. Review the document.')


def _attach(fields, link):
    fields.update(purchase_link=link,vendor=link['vendor'],po_number=link['number'])
    fields.pop('auto_reason',None)
    fields.pop('purchase_pending',None)
    fields.pop('purchase_supplier',None)


def _directory(req):
    try:
        contacts=orders._rows(orders.workspace_path(req,'vendors'))
    except HTTPException:
        return {}
    by_address=defaultdict(list)
    for profile in contacts:
        if profile.get('active',True) and not profile.get('deleted_at') and not profile.get('deleted'):
            addresses={key(profile.get('email'))}
            addresses.update(key(v) for v in re.split(r'[,;\n]',str(profile.get('contact_emails') or '')))
            for address in addresses-{''}:
                by_address[address].append(dict(id=profile.get('id'),email=address,
                    name=profile.get('name') or profile.get('company_name') or ''))
    return {address:profiles[0] for address,profiles in by_address.items() if len(profiles)==1}


def route(req,db,fields,sender,automatic,hold):
    if hold or fields.get('purchase_conflict'):
        fields['auto_reason']='Check the instructions or conflicting references.'
        return
    if not automatic:
        fields['auto_reason']='Sender not verified. Compare the order details.'
        return
    rows=_read(req)
    # For authenticated direct mail require a unique saved supplier mailbox.
    address=parseaddr(sender)[1].casefold()
    trusted=_directory(req).get(address)
    if automatic=='direct' and not trusted:
        fields['auto_reason']='Sender not in the supplier directory.'
        return
    if trusted:
        name=trusted['name']
        if fields.get('vendor') and key(name)!=key(fields['vendor']):
            fields['auto_reason']='Sender and supplier disagree.'
            return
        fields.update(vendor=name,purchase_supplier=trusted)
    elif not fields.get('vendor') and automatic is True:
        fields['vendor']=parseaddr(sender)[0].strip()
    index=Index(rows)
    index.load_history(db)
    link,reason=index.resolve(fields)
    if link:
        _attach(fields,link)
    else:
        fields['auto_reason']=reason
        if (fields.get('vendor') and reason.startswith('PO not found')
                and any(fields.get(k) for k in ('po_number','tracking_number','vendor_order_number'))):
            fields['purchase_pending']=True


def refresh(req,db,rows=None):
    """Only reconsider authorized, untouched mail. Never silently replace an earlier link."""
    rows=_read(req) if rows is None else rows
    index=Index(rows)
    pending=db.execute("""SELECT t.id,t.fields FROM tickets t LEFT JOIN inbox_folders f ON t.id=f.ticket
        WHERE kind='Inquiry' AND state='Review' AND version=1 AND COALESCE(f.folder,'')=''
          AND json_extract(fields,'$.purchase_pending')=1 ORDER BY t.received""").fetchall()
    if pending:
        index.load_history(db)
        directory=_directory(req)
        for ticket in pending:
            fields=json.loads(ticket['fields'])
            profile=fields.get('purchase_supplier')
            if profile and directory.get(profile['email'])!=profile:
                continue
            link,_=index.resolve(fields)
            if link:
                _attach(fields,link)
                changed=db.execute("""UPDATE tickets SET fields=?,version=version+1 WHERE id=? AND version=1
                    AND state='Review' AND NOT EXISTS(SELECT 1 FROM inbox_folders WHERE ticket=tickets.id)""",
                    (json.dumps(fields),ticket['id']))
                if changed.rowcount:
                    index.remember(fields,link['id'])
    return index


def _card(row):
    lines=row.get('line_items') or []
    if isinstance(lines,str):
        try:
            lines=json.loads(lines)
        except ValueError:
            lines=[]
    items=' · '.join(str(line.get('description') or '') for line in lines if isinstance(line,dict)) if isinstance(lines,list) else ''
    return dict(id=row['id'],number=row['po_number'],vendor=row.get('vendor') or row.get('supplier'),
                project=row.get('customer',''),order=row.get('work_order_number',''),date=row.get('date',''),
                site=row.get('ship_to',''),status=row.get('status',''),tracking=row.get('tracking_number',''),
                description=(items or str(row.get('description') or ''))[:220],
                stamp=sha256(json.dumps(row,sort_keys=True).encode()).hexdigest())


def candidates(req,fields,query):
    index=Index(_read(req))
    terms=key(query).split()
    ranked=[]
    for row in index.rows:
        if not index.valid(row):
            continue
        card=_card(row)
        searchable=key(' '.join(str(v or '') for k,v in card.items() if k not in {'stamp','id'}))
        if not all(part in searchable for part in terms):
            continue
        rank=(number_key(card['number'])==number_key(fields.get('po_number')),
              bool(card['tracking']) and key(card['tracking'])==key(fields.get('tracking_number')),
              key(card['vendor'])==key(fields.get('vendor')),str(card['date']))
        ranked.append((rank,card))
    ranked.sort(key=lambda r:r[0],reverse=True)
    return dict(items=[r[1] for r in ranked[:12]],total=len(ranked))


def choose(req,db,row,selection):
    if row['inbox_folder']=='Trash' or row['version']!=selection.version:
        raise HTTPException(409,'This message changed. Reopen it to check the latest details.')
    if row['kind']!='Inquiry' or not row['fields'].get('purchase_notice'):
        raise HTTPException(409,'Use the original PO notice.')
    index=Index(_read(req))
    matches=index.ids.get(selection.order_id,[])
    if len(matches)!=1 or not index.valid(matches[0]) or _card(matches[0])['stamp']!=selection.stamp:
        raise HTTPException(409,'This order changed. Refresh the choices.')
    fields=row['fields']
    _attach(fields,index.valid(matches[0]))
    fields['linked_by']=str(req.state.auth_user['id'])
    db.execute("DELETE FROM inbox_folders WHERE ticket=? AND folder='Inbox'",(row['id'],))
    db.execute('UPDATE tickets SET fields=?, version=version+1 WHERE id=?',(json.dumps(fields),row['id']))


def related(req, purchase_id, rows):
    from app.services import sdc_mail_intake as inbox
    items = []
    with inbox.database(req) as db:
        index=refresh(req,db,rows)
        for row in db.execute("""SELECT id,subject,fields,kind FROM tickets
                LEFT JOIN inbox_folders f ON f.ticket=tickets.id
                WHERE COALESCE(f.folder,'')!='Trash'
                AND json_extract(fields,'$.purchase_link.id')=? ORDER BY received DESC""",(purchase_id,)):
            fields=json.loads(row['fields'])
            if fields['purchase_link']==index.match(fields):
                label=fields.get('purchase_notice') or row['kind']
                items.append(dict(id=row['id'],label=label+' · '+row['subject'],
                                  tracking=fields.get('tracking_number'),stage=fields.get('purchase_stage')))
    return items
