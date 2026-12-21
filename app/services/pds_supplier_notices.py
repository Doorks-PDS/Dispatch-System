"""Match authenticated vendor evidence to one existing Doorks order."""
from email.utils import getaddresses, parseaddr
import re

ACK = {'Order confirmation','Will-call pickup'}
PO = re.compile(r'\b(?:P[./]?[ \t]*O\.?|PURCHASE ORDER)\s*(?:(?:NUMBER|NUM\.?|NO\.?|REF(?:ERENCE)?)\s*)?(?:[:#]\s*){0,2}(?:PO-|-)?(\d+)\b(?![-/])',re.I)
HOLD = re.compile(r"\b(?:do not|don't|not ready|not available|not confirmed|not yet|hold(?![ -]open[ -](?:arm|closer|bracket|device|magnet|feature|unit|kit)s?\b)|wrong|cancel\w*|disput\w*|declin\w*|revis\w*|chang\w*|correction|back[ -]?order\w*|out of stock|substitut\w*|delay\w*|partial pickup|picked up|collected|please (?:confirm|reply|respond|advise|adjust|update|send|approve|verify|make)|needs? (?:approval|confirmation|a response|to be|you to)|awaiting|pending approval|not (?:yet )?available|not (?:yet )?ready|unable|missing|incorrect|instead|shortage|on order|unavailable|approval required|action required|need you|can you|could you|estimate request|price increase)\b",re.I)


def verified_supplier(req, email):
    from app.services.moses_pds_po_sources_613 import _suppliers
    addr=parseaddr(email.get('from',''))[1].strip().casefold()
    if not addr or '@' not in addr:return ''
    matches=[]
    for vendor in _suppliers(req):
        values=[str(vendor.get(k) or '').replace(';',',') for k in ('email','contact_emails')]
        if addr in {a.casefold() for _,a in getaddresses(values)}:
            matches.append(vendor.get('id'))
    return 'vendor:'+str(matches[0]) if len(matches)==1 and matches[0] else ''


def permitted(row, order):
    source=row.get('mail_trust','')
    return source=='office' or bool(order.get('supplier_id') and source=='vendor:'+str(order['supplier_id']))


def reference(value):
    return re.sub(r'^PO[ #:-]*','',str(value or '').strip().upper())


def open_order(order):
    return (str(order.get('status','')).lower() in ('ordered','submitted','sent','shipped')
            and not order.get('deleted_at') and str(order.get('received_status','')).lower() not in ('received','complete'))


def billable_order(order):
    # Bills often arrive after receipt. A draft, cancelled or manually closed PO cannot authorize filing.
    return bool(order.get('id') and not order.get('deleted_at') and
                str(order.get('status') or '').casefold() in ('ordered','submitted','sent','shipped',
                    'on order','partially received','received','fully received'))


def match(items,row,text):
    refs=set(PO.findall(text))
    if len(refs)!=1 or row.get('warnings') or HOLD.search(text) or '?' in row['subject']:return
    if row.get('po_number') and reference(row['po_number']) not in refs:return
    found=[o for o in items if reference(o.get('po_number')) in refs]
    eligible=billable_order if row['kind']=='Supplier bill' else open_order
    if len(found)!=1 or not permitted(row,found[0]) or not eligible(found[0]):return
    if row['kind'] in ACK:
        labels={name.strip().casefold() for name in re.findall(r'(?im)^[ \t]*(?:supplier|vendor|sold by)[ \t]*:[ \t]*([^\r\n]+)',text)}
        if labels and labels!={str(found[0].get('vendor') or found[0].get('supplier') or '').strip().casefold()}:
            return
        latest=re.split(r'(?im)^\s*(?:From:|On .+ wrote:|-----Original Message-----)',row['body'])[0]
        if row['mail_trust']=='office' and re.search(r'(?i)^fw(?:d)?:',row['subject']):
            latest=text
        if '?' in latest or row.get('tracking'):return
        pattern=(r'\b(?:ready for (?:will[ -]?call|pick[ -]?up|collection)|all set for will[ -]?call|available for pick[ -]?up|will[ -]?call (?:is )?ready)\b'
                 if row['kind']=='Will-call pickup' else
                 r'\b(?:order (?:confirmation|acknowledg(?:e)?ment|(?:has been |is )?confirmed)|we (?:have )?received your order|thank you for your order)\b')
        if not re.search(pattern,latest,re.I):return
    return found[0]


def active_links(rows,orders):
    active={o['id'] for o in orders if o.get('id') and open_order(o)
            and not o.get('tracking_number') and str(o.get('status','')).casefold()!='shipped'}
    result={}
    for row in rows:
        key=row.get('order_id')
        if key in active and row.get('inbox_folder')!='Trash' and row.get('auto_notice') and row.get('state')=='Approved':
            if key not in result or row['kind']=='Will-call pickup':
                result[key]=row
    return result


def packing_reference(items, row, text):
    """A single printed local slip can point back to a ticket while receiving stays in review."""
    if row.get('mail_trust') != 'office' or row.get('tracking') or row.get('reply_id') or row.get('ticket_override'):
        return
    originals = [f for f in row.get('files', []) if not f.get('signature_image')]
    if len(originals) != 1 or not originals[0]['name'].lower().endswith('.pdf'):
        return
    slip = originals[0].get('excerpt') or ''
    if not re.search(r'(?im)^\s*packing (?:slip|list)\b',slip):
        return
    if re.search(r"\?|\b(?:tracking|invoice|amount due|payment|refund|credit memo|return|wrong|partial|review)\b", text, re.I):
        return
    vendor = re.compile(r'(?im)^[ \t]*(?:supplier|vendor|sold by|merchant)[ \t]*:[ \t]*([^\r\n|]+)')
    refs = set(re.findall(r'\bPO-\d+\b(?![-/])', slip, re.I))
    if len(refs)!=1 or not vendor.search(slip):
        return
    if any(re.match(r'\s*(?:,|/|\+|&|or\b|and\b|through\b)\s*(?:PO-?)?#?\s*\d',text[m.end():],re.I)
           for m in PO.finditer(text)):
        return
    order = match(items,row,text)
    if not order or not order.get('id') or not order.get('job_id') or order['po_number'] not in refs:
        return
    if sum(o.get('id')==order['id'] for o in items)!=1 or (order.get('platform') or 'pds')!='pds':
        return
    suppliers = {str(order[k]).strip().casefold() for k in ('vendor','supplier') if order.get(k)}
    if len(suppliers)!=1 or {v.strip().casefold() for v in vendor.findall(text)} != suppliers:
        return
    return order
