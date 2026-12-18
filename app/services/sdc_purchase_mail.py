"""Read-only evidence for SDC purchasing. A carrier email never confirms receipt."""
import json
import re

from app.services.mail_filing_review import stop_requested
from app.services import pds_supplier_notices, sdc_order_documents as orders


def _content(text):
    text = re.sub(r'https?://\S+', '', text, flags=re.I)
    return re.sub(r'(?im)^[ \t]*(?:any |have )?questions\?[ \t]*(?:contact|call|email)\b', '', text)


def needs_review(text):
    text = _content(text)
    return stop_requested(text) or bool(re.search(r"\?|\b(?:duplicate|disput\w*|void(?:ed)?|cancel(?:l?ed)?|incorrect|wrong|"
                          r"personal (?:expense|purchase|charge|receipt)|payment (?:failed|declined|reversed)|"
                          r"already (?:filed|paid|posted)|please (?:check|verify|review)|"
                          r"(?:do not|don['’]t|not to|never) (?:process|file|pay|post|record|enter|import)|not an invoice)\b", text, re.I))


def notice(text, bill, conflicts):
    text = _content(text)
    if re.search(r'\bpacking (?:slip|list)\b', text, re.I):
        label = 'Packing slip'
    elif re.search(r'\b(?:shipped|shipment|out for delivery|delivery (?:delay\w*|update|confirmation)|tracking (?:#|number|update))', text, re.I):
        label = 'Shipment update'
    elif re.search(r'\border (?:confirmation|confirmed|acknowledg(?:e)?ment)\b', text, re.I):
        label = 'Order confirmation'
    else:
        return
    if re.search(r'\?|\b(?:when|where|can you|could you|please send|please provide)\b', text, re.I):
        return
    multiple = any(re.match(r'\s*(?:,|/|\+|&|or\b|and\b|through\b)\s*(?:PO-?)?#?\s*\d',text[m.end():],re.I)
                   for m in pds_supplier_notices.PO.finditer(text))
    refs = {v.casefold():v for v in re.findall(r'\bPO-\d[\w-]*(?![\w/-])', text, re.I)}
    if bill.get('po_number'):
        refs[bill['po_number'].casefold()] = bill['po_number']
    vendors = {v.strip().casefold():v.strip() for v in re.findall(r'^[ \t]*(?:vendor|supplier|sold by|merchant)[ \t]*:[ \t]*([^\n|]+)',text,re.I|re.M)}
    return dict(purchase_notice=label, po_number=next(iter(refs.values())) if len(refs)==1 and not multiple and 'po_number' not in conflicts else '',
                vendor=next(iter(vendors.values())) if len(vendors)==1 else '')


def match(fields, rows):
    vendor = fields.get('vendor')
    if not vendor or not fields.get('po_number'):
        return
    po = orders.receipt_po(fields, rows)
    if not po or not po.get('id') or str(po.get('status')).casefold() in ('void','rejected','cancelled','canceled'):
        return
    if sum(row.get('id')==po['id'] for row in rows)!=1:
        return
    supplier = str(po.get('supplier') or po.get('vendor') or '').strip()
    if po.get('vendor') and str(po['vendor']).strip().casefold()!=supplier.casefold():
        return
    if supplier.casefold()==vendor.casefold() and str(po['po_number']).casefold()==fields['po_number'].casefold():
        return dict(id=po['id'],number=po['po_number'],vendor=supplier)


def current(req, fields):
    from fastapi import HTTPException
    try:
        rows = orders._rows(orders.workspace_path(req,'purchase_orders'))
    except HTTPException as exc:
        # A damaged PO store must not block receipt of the underlying message.
        if exc.status_code == 500:
            return None
        raise
    return match(fields, rows)


def related(req, purchase_id, rows):
    from app.services import sdc_mail_intake as inbox
    items = []
    with inbox.database(req) as db:
        for row in db.execute("""SELECT id,subject,fields FROM tickets
                LEFT JOIN inbox_folders f ON f.ticket=tickets.id
                WHERE kind='Inquiry' AND COALESCE(f.folder,'')!='Trash'
                AND json_extract(fields,'$.purchase_link.id')=? ORDER BY received DESC""",(purchase_id,)):
            fields=json.loads(row['fields'])
            if fields['purchase_link']==match(fields,rows):
                items.append(dict(id=row['id'],label=fields['purchase_notice']+' · '+row['subject']))
    return items
