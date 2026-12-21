"""Resolve references written by a supplier without treating a sales order as a PO."""
from __future__ import annotations

import json
import re
import sqlite3
from email.utils import parseaddr

from fastapi import HTTPException

from app.services import pds_shipment_tracking as tracking, pds_supplier_notices as notices

# Explicit labels only. A range or a second unlabelled number is not one PO.
REFERENCE = re.compile(
    r'\b(?:P[./]?[ \t\xa0]*O\.?|purchase[ \t\xa0]+order)[ \t\xa0]*(?:(?:number|num\.?|no\.?|ref(?:erence)?)[ \t\xa0]*)?'
    r'(?:[:#-][ \t\xa0]*){0,2}(?:is[ \t\xa0]+)?(?:\r?\n[ \t\xa0]*)?(?:PO-[ \t\xa0]*)?'
    r'(?P<number>(?=[a-z0-9-]{0,22}\d)[a-z0-9][a-z0-9-]{0,22})\b', re.I)
LIST = re.compile(r'[ \t\xa0]*(?:,|/|\+|&|;|or\b|and\b|through\b|to\b|[-–—])\s*(?:PO-?)?#?\s*\d', re.I)
VENDOR_ORDER = re.compile(
    r'\b(?<!purchase )(?<!work )(?<!change )(?:(?:your|sales|supplier|vendor|our) )?order'
    r'(?: confirmation)?[ \t]*(?:number|no\.?|#|:)[ \t]*[:#]?[ \t]*'
    r'(?P<code>[a-z0-9-]{0,20}\d[a-z0-9-]{0,20})\b',re.I)
VENDOR = re.compile(r'^[ \t]*(?:supplier|vendor|sold by)[ \t]*:[ \t]*([^\r\n|]+)',re.I|re.M)
ACK = re.compile(
    r"\b(?:order (?:confirmation|acknowledg(?:e)?ment|(?:has been |is )?confirmed)|"
    r"we(?:['’]ve| have)? (?:received|confirmed|accepted) your (?:purchase )?order|"
    r"(?:thank you|thanks) for your (?:purchase )?order|"
    r"(?:your (?:purchase )?order|order\s*#\s*[\w-]*\d[\w-]*) (?:has been|was|is) "
    r"(?:submitted for processing|being processed|received|placed|confirmed|accepted))\b", re.I)
SHIPPED = re.compile(
    r"\b(?:shipment notification|shipment confirmation|shipping confirmation|shipping notification|"
    r"shipped|(?:order|package|shipment|parcel) (?:has shipped|is (?:on (?:its|the) way|in transit)|was dispatched))\b", re.I)
UNSAFE = re.compile(
    r"\?|\b(?:don['’]t|do not|not (?:(?:yet|been) )*(?:processed|shipped|dispatched|delivered|accepted|confirmed)|"
    r"can you|could you|would you|please (?:call|contact|stop|check|review|respond|reply|approve|confirm|verify)|"
    r"(?:have|had|with|regarding) (?:a |some )?questions?|sent in error|by mistake|"
    r"stop (?:this|my|the|our|processing|shipment|shipping|delivery)|"
    r"return(?:ed|ing)?|action required|canceled|cancelled|refund\w*|failed delivery)\b",re.I)
FEDEX_URL = re.compile(
    r'https?://(?:[\w-]+\.)?fedex\.com/[^\s<>]*?[?&](?:trknbr|tracknumbers?|trackingnumber)=(\d{10,22})\b',re.I)
TRACK = re.compile(
    r'\btracking(?:[ \t]+(?:number|no\.?|id|code))?[ \t]*[:#]?[ \t]*'
    r'(\d{3,6}(?:[ \t-]\d{3,6}){2,5}|1Z[A-Z0-9]{16}|\d{10,22})\b',re.I)


def clean(text):
    text = re.sub(r'https?://[^\s<>]+', '', text, flags=re.I)
    return re.sub(r"(?im)^[ \t]*(?:please )?(?:do not|don['’]t) reply to this (?:e-?mail|message)\.?[ \t]*$", '', text)


def key(value):
    token=notices.reference(value)
    return (token.lstrip('0') or '0') if token.isdigit() else token


def tokens(text):
    return {m['number'].upper() for m in REFERENCE.finditer(text)}


def vendor_orders(text):
    return {m['code'].upper() for m in VENDOR_ORDER.finditer(text) if not m['code'].upper().startswith('PO-')}


def tracking_code(text):
    codes={re.sub(r'[ \t-]','',m[1]).upper() for m in TRACK.finditer(text)}
    return next(iter(codes)) if len(codes)==1 else ''


def codes(text):
    # PO and sales order IDs can both be as long as parcel numbers.
    links=set(FEDEX_URL.findall(text))
    text=VENDOR_ORDER.sub(' ', REFERENCE.sub(' ',clean(text)))
    text=TRACK.sub(lambda m: re.sub(r'[ \t-]', '', m[1]),text)
    return links | set(re.findall(r'\b(?:1Z[A-Z0-9]{16}|\d{10,22})\b',text.upper()))


def classify(kind, subject, latest):
    if kind not in ('Question','Customer purchase order','Purchase order correspondence','Order confirmation'):
        return kind
    text=clean(subject+'\n'+latest)
    if (not tokens(text) or UNSAFE.search(text) or
            re.search(r'\b(?:invoice|quote|estimate|work order|service request|portal|our purchase order|attached (?:is )?(?:our |the )?(?:PO|purchase order))\b',text,re.I)):
        return kind
    if SHIPPED.search(text):
        return 'Shipment'
    if ACK.search(text):
        return 'Order confirmation'
    return kind


def _vendor_name(value):
    name=re.sub(r'[^a-z0-9]+',' ',str(value or '').casefold()).strip()
    return re.sub(r' (?:inc|llc|incorporated|corp|corporation)$','',name)


def _supplier_matches(req,row,order,text):
    labels={_vendor_name(m[1]) for m in VENDOR.finditer(text)}
    allowed={_vendor_name(order.get(k)) for k in ('vendor','supplier')} - {''}
    if labels and (not allowed or labels!=allowed):
        return False
    if row.get('mail_trust','').startswith('vendor:'):
        return notices.permitted(row,order)
    # Verify a known sender even when the trusted office forwards its message.
    sender=row.get('original_sender')
    if row.get('mail_trust')=='office' and sender:
        source=notices.verified_supplier(req,{'from':sender})
        if source and not notices.permitted({'mail_trust':source},order):
            return False
    return True


def _vendor_identity(row):
    trust=row.get('mail_trust','')
    if trust.startswith('vendor:'):
        return trust
    if trust=='office':
        return parseaddr(row.get('original_sender') or '')[1].casefold()
    return ''


def _known(db,row,text):
    """A prior, approved record may establish a shipment's identity, never a bare order number."""
    code=row.get('tracking','').upper()
    vendor=_vendor_identity(row)
    sales=vendor_orders(text) if vendor else set()
    if not code and not sales:
        return set()
    ids=set()
    for (data,) in db.execute("""SELECT data FROM cases WHERE json_extract(data,'$.state')='Approved'
            AND COALESCE(json_extract(data,'$.order_id'),'')!=''
            AND json_extract(data,'$.kind') IN ('Shipment','Order confirmation','Will-call pickup')
            AND (upper(json_extract(data,'$.tracking'))=? OR upper(json_extract(data,'$.vendor_order_number'))=?)""",
            (code or None,next(iter(sales)) if len(sales)==1 else None)):
        prior=json.loads(data)
        if prior.get('inbox_folder')=='Trash':
            continue
        if ((code and prior.get('tracking','').upper()==code) or
                (vendor and _vendor_identity(prior)==vendor and prior.get('vendor_order_number','').upper() in sales)):
            ids.add(prior['order_id'])
    return ids


def resolve(req,items,row,db=None):
    """Return one order only if the independent identifiers and company all agree.

    'linked' is match evidence. Authentication, holds and the specific operation
    are still checked before applying a change.
    """
    from app.services import pds_shipment_inbox as inbox
    number=notices.reference(row.get('po_number'))
    uncertain=inbox.Match(number,'')
    if row.get('suggested_kind')=='Customer purchase order':
        return uncertain
    text=clean(tracking.notice_text(row)+'\n'+row.get('body',''))
    refs=tokens(text)
    if (any(LIST.match(text,m.end()) or text[m.end():].startswith('/') for m in REFERENCE.finditer(text))
            or len(vendor_orders(text))>1 or any(LIST.match(text,m.end()) for m in VENDOR_ORDER.finditer(text))
            or number and key(number) not in {key(n) for n in refs} or len(refs)>2):
        return uncertain
    items=[o for o in items if (o.get('platform') or 'pds')=='pds']
    try:
        catalog=inbox.snapshot(req)
        known=set()
        if row.get('kind')=='Shipment':
            code=row.get('tracking','').upper()
            if code:
                known.update(o.get('id') for o in items if code in (o.get('shipment_notices') or {})
                             or (o.get('tracking_number') or '').upper()==code)
            if db is not None:
                known.update(_known(db,row,text))
        if len(known)>1:
            return uncertain
        if not refs and known:
            # Use a stable order ID instead of treating a vendor's order number as our own.
            candidates=[o for o in items if o.get('id') in known]
            if catalog:
                candidates += [o for group in catalog[1].values() for o in group if o.get('id') in known]
            if len(candidates)!=1:
                return uncertain
            refs={notices.reference(candidates[0].get('po_number'))}
        if not refs:
            return inbox.Match('','','missing')
        matches=[inbox.match_number(items,row,n,catalog) for n in sorted(refs)]
        if len(matches)>1 and (any(m.status!='linked' for m in matches) or len({m.order['id'] for m in matches})!=1):
            return uncertain
        result=matches[0]
        if result.status!='linked':
            return uncertain if known else result
        order=result.order
        if known and order['id'] not in known:
            return uncertain
        if not _supplier_matches(req,row,inbox.notice_candidate(req,row,result),text):
            return uncertain
        return result
    except (OSError,sqlite3.Error,HTTPException,ValueError,TypeError,KeyError):
        return uncertain


def link_only(row,order):
    """Acknowledge an order or attach a shipping email without creating a parcel or a receipt."""
    if (row.get('warnings') or row.get('mail_signal') or row.get('tracking') or row.get('pickup_pending')
            or not notices.permitted(row,order)):
        return False
    latest=clean(tracking.notice_text(row))
    full=clean(latest+'\n'+row.get('body',''))
    if UNSAFE.search(full) or notices.HOLD.search(full):
        return False
    if row['kind']=='Will-call pickup':
        return bool(re.search(r'\b(?:ready for (?:will[ -]?call|pick[ -]?up|collection)|all set for will[ -]?call|'
                              r'available for pick[ -]?up|will[ -]?call (?:is )?ready)\b',latest,re.I))
    if row['kind']=='Order confirmation':
        return bool(ACK.search(latest) and not re.search(r'\b(?:invoice|packing slip)\b', full, re.I))
    if (codes(latest) or re.search(r'(?i)\b(?:packing (?:slip|list)|invoice|(?:tracking|waybill)\s*(?:no\.?|number|#|id|:))\b',full)
            or tracking.unclear_timing(latest) or tracking.ETA.search(latest) and not tracking.notice_date(row)):
        return False
    return bool(SHIPPED.search(latest))
