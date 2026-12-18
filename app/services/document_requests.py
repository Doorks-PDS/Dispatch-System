"""Propose corrections from the newest message. Only the existing office editors save documents."""
from hashlib import sha256
from hmac import compare_digest
import json
import re
from fastapi import HTTPException

from app.services import pds_inquiry_reading as reading, pds_estimate_revision as revisions
from app.services.pds_estimate_replies import latest_response, reference

BILL = re.compile(r'\b(?:bill[ -]?to(?: (?:mailing )?address)?|billing (?:mailing )?address|invoice address)\b',re.I)
GLOBAL = re.compile(r"\b(?:going forward|from now on|all (?:our |future |new )*invoices|future invoices|(?:account|customer|default|saved) (?:billing|bill[ -]?to)|on (?:our|my|the) account|on file|in your (?:system|records))\b",re.I)
DOC = re.compile(r"\b(?:(?:JS|RE)\d{3,10}|(?:INV|EST)-\d{3,10})\b",re.I)
INVOICE = re.compile(r"\b(?:invoice|JS\d{3,}|INV-\d+)\b", re.I)
ONE = re.compile(r"\b(?:(?:this|that|the|attached|last|only|current|existing) invoice|invoice (?:no\.?|number|#)?\s*\d+|(?:this|one) time (?:only|around)|only)\b",re.I)
RISK = re.compile(r"\b(?:bank|wire|ach|routing|refund|account number|payment instructions|remit|disregard|ignore|fraud|instead of|not|don['’]?t|never|unless|if|either|or|maybe|cancel|previous|old|urgent|instead|except)\b|https?://",re.I)
CHANGE = re.compile(r"\b(?:add|change|correct|update|use|revise|put|include|show|fix|switch|set|new|wrong|replace|should (?:be|read)|needs? to be)\b",re.I)
STATES = set("AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC PR".split())
PO = re.compile(r"\b(?:add|put|include|show|list|use|reference|update|change|correct) (?:the |our |customer |my |new )*(?:p\.?o\.?|purchase order)(?:\s+(?:number|no\.?))?\s*(?:to\s+|is\s+)?[:# ]*([a-z\d][a-z\d/-]{1,34})\b",re.I)
LATEST = re.compile(r"(?im)^\s*(?:thanks(?: again)?|thank you|regards|best regards|sincerely|sent from my [^\n]*)[!., ]*\s*$")


def current(subject,body,sender):
    source,original,cover=reading.forward(subject,body,sender)
    if source:
        if not source.get('original_sender') or len(reading.FROM.findall(body))!=1 or reading.DIVIDER.sub('',cover).strip():
            return ''
        original=re.sub(r"(?im)^[ \t>]*(?:sent|date|cc|subject|to):[^\n]*","",original)
        body=re.sub(r"(?m)^[ \t]*>[ \t]?","",original)
    text=latest_response(body)
    halves=LATEST.split(text,1)
    if len(halves)>1 and re.search(r"\b(?:but|if|unless|except|p\.?s\.?|not|don't|do not|"+revisions.CHANGE+r")\b",halves[1],re.I):
        return text.strip()
    return halves[0].strip()


def address(text):
    """Only one labelled, complete US billing address. Never borrow the jobsite."""
    if not BILL.search(text) or not CHANGE.search(text) or RISK.search(text) or len(text)>1200:
        return ''
    if re.search(r"\b(?:ship(?:ping)?[ -]?(?:to|address)|job[ -]?site|service address|delivery address|work order|tax|terms|email|e-mail|discount|rate|cc|payable|attention|attn)\b|[$@%<>]",text,re.I):
        return ''
    if len(BILL.findall(text))!=1:
        return ''
    part=BILL.split(text,1)[1].strip()
    part=re.sub(r"^(?:is (?:wrong|incorrect))?[., ]+(?:please )?(?:update|change|correct) (?:it )?to ", "",part,flags=re.I)
    part=re.sub(r"^(?:(?:on|for) (?:all |my |our |the |this |future )*(?:(?:invoice[s]?\b\s*#?\s*)?(?:JS\d+|INV-\d+)|invoices?|account)\b\s*(?:only\b\s*)?)?", "",part,flags=re.I)
    part=re.sub(r"^(?:(?:should (?:be|read)|needs? to be|to|is|as|going forward|on file|in your records)\b\s*)*[:– -]*","",part,flags=re.I)
    part=re.sub(r"[, .]*(?:going forward|from now on|for (?:all )?future invoices|(?:for |on )?this invoice only)[.!? ]*$","",part,flags=re.I)
    part=part.strip(" .!?\t\r\n")
    # Complete street (or box), optional suite, city, state, ZIP. Additional prose is never appended.
    street=r"(?:\d{1,7}[A-Z]?\s+[\w .’'-]{1,85}?\b(?:street|st|ave(?:nue)?|rd|road|way|dr(?:ive)?|blvd|boulevard|ct|court|lane|ln|pl(?:ace)?|parkway|pkwy|circle|cir|hwy|highway|terrace|ter|trail|trl|loop|square|sq)\.?|P\.? *O\.? +Box +\d{1,8})"
    end=r"(?:(?:,?\s+)(?:suite|ste\.?|unit|apt\.?|floor|#)\s*#?[A-Z\d-]{1,12})?,?\s+[A-Z][A-Z .’'-]{0,58},?\s+([A-Z]{2})\s+(\d{5}(?:-\d{4})?)"
    if not (match:=re.fullmatch(street+end,part,re.I|re.ASCII)) or match[1].upper() not in STATES or match[2].startswith("00000"):
        return ''
    if re.search(r"\b(?:and|but|remove|update|please|send|add|include|only|also|change|double)\b",part,re.I):
        return ''
    return re.sub(r"\s*\n\s*",", ",re.sub(r",[ \t]*\r?\n","\n",part))


ACCOUNT_REQUEST = re.compile(
    r"(?:(?:hey|hello|hi|good morning|good afternoon)(?: [a-z'-]+)?[,! .]+)?"
    r"(?:(?:going forward|from now on)[, ]+)?(?:(?:could|can|would|will) you |(?:i|we) (?:need|want) you to )?"
    r"(?:please )?(?:(?:update|change|correct|set|use|switch) )?(?:our |the |this |my |new |default |customer |account )*",re.I)


def default_address(subject, text):
    if not (GLOBAL.search(text) and BILL.search(text)) or DOC.search(subject+' '+text) or ONE.search(subject+' '+text):
        return None
    prefix=" ".join(BILL.split(text,1)[0].split())
    if prefix and not ACCOUNT_REQUEST.fullmatch(prefix+" "):
        return None
    if value:=address(text):
        return dict(field='billing_address',value=value,previous='')
    return None


def line_request(text):
    # Do not mistake "Thanks for the update" or a changed appointment for a change of scope.
    if re.search(r"\b(?:status|scheduling|schedule|when|appointment|timeline|address|phone|email|application|payment terms)\b",text,re.I):
        return False
    reduced=re.sub(r"\b(?:(?:the|an|your|our|a|any|another) (?:quick |recent |latest )?update|keep (?:me|us) updated)\b","",text,flags=re.I)
    if re.search(r"\b(?:no (?:further |more )?changes|as is|nothing to change|no revision)\b",text,re.I):
        return False
    return revisions.revision_request("Estimate "+reduced)


def intent(subject,body,sender=''):
    text=current(subject,body,sender)
    if not text or len(text)>6000:
        return None
    refs=set(DOC.findall((subject+' '+text).upper()))
    number=next(iter(refs)) if len(refs)==1 else ''
    reason='Please verify one document number.' if len(refs)>1 else ''
    if re.search(r"\b(?:remit(?:tance)?|wire transfer|banking details|invoice total|balance due|payment received|invoice date\s*:|unsubscribe)\b",text,re.I):
        return None
    value=''
    if number.startswith('RE') and reference(subject,body)[1] and not re.search(
            r"\b(?:double|triple|multiply|subtract|change|add|revise|remove|take off|increase|decrease|replace|instead|adjust|reduce|hold)\b",text,re.I):
        return None
    if BILL.search(text) and CHANGE.search(text):
        if default_address(subject,text):
            return None
        field='billing_address'
        kind='invoice'
        if GLOBAL.search(text):
            reason='Confirm whether this applies to the invoice, the customer account or both.'
        elif not (value:=address(text)):
            reason='Check the full bill-to address, including the city, state and ZIP. Keep the service address separate.'
    elif (INVOICE.search(subject+' '+text) and (match:=PO.search(text)) and not BILL.search(text)
            and re.search(r'\d',match[1])):
        field='po_number'
        kind='invoice'
        value=match[1]
        if (not re.search(r"\d",value) or RISK.search(text) or len(re.findall(r'\b(?:PO|purchase order)\b',text,re.I))!=1 or
            re.search(r'\b(?:and|also|ship|terms|send|resend|approved|estimate|pay|quote|service)\b|@|\$',text,re.I)
            or re.search(r'\b\d{2,}\b',text[match.end():]) or DOC.fullmatch(value)):
            reason='Confirm the customer PO number and which invoice it belongs on.'
    elif (refs and INVOICE.search(subject+' '+text) and CHANGE.search(text) and re.search(r'\b(?:address|mailing|location)\b',text,re.I)):
        field='billing_address'
        kind='invoice'
        reason='Confirm whether the customer means the bill-to or service address.'
    elif refs and INVOICE.search(subject+' '+text) and re.search(r'\b(?:add|remove|take off|correct|adjust|amend|revise|fix|change)\b',text,re.I) and re.search(r'\b(?:line item|labor|hours?|quantity|charge|description|attention|attn|reference|billed|tax|unit price|fee)\b',text,re.I):
        field='review'
        kind='invoice'
    elif ((number.startswith(('RE','EST-')) or re.search(r'\b(?:this|the|our|my|that|existing|your|original) (?:quote|estimate|proposal)\b',text,re.I) or
               re.search(r'\b(?:estimate|quote|proposal)\b',subject,re.I) and re.match(r'^\s*re\s*:',subject,re.I) and not re.search(r'\b(?:estimate|quote|proposal) request\b',subject,re.I))
          and line_request(text)):
        field='lines'
        kind='estimate'
        if re.search(r"\b(?:approved?|proceed|sign(?:ed)?|accept(?:ed)?|unless|if|instead|don't|do not|maybe)\b",text,re.I):
            reason='Clarify the requested changes before treating this as approval.'
    else:
        return None
    if number and (number.startswith(('JS','INV-')) != (kind=='invoice')):
        reason='Check the document type and number.'
    if field=='po_number' and re.search(r'\b(?:replace|remove|except|over|void|hold|new address|credit)\b|[+&]',text,re.I):
        reason='Check all the requested changes together before editing the PO reference.'
    if len(text)>1200:
        reason='Read the full message before revising this document.'
    return dict(kind=kind,field=field,number=number,value=value,reason=reason,instruction=text[:1200])


def wording(info):
    topic={'billing_address':'bill-to address','po_number':'PO number','lines':'estimate changes','review':'invoice details'}[info['field']]
    if not info['number']:
        return f"Thanks for letting us know. Could you confirm the {info['kind']} number so we can review the {topic}?"
    if info['reason'] and info['field']=='billing_address':
        return "Could you confirm the complete bill-to address and whether it applies to this invoice only or future invoices too?"
    if info['reason'] and info['field']=='lines':
        return "Could you confirm the items and final quantities you’d like on the revised estimate? We’ll hold off on scheduling in the meantime."
    return f"Thanks for letting us know. We’ll review the {topic} on {info['number']} and get back to you."


def digest(doc):
    return sha256(json.dumps(doc,sort_keys=True,default=str).encode()).hexdigest()


def resolve(req,platform,info,sender=None):
    from app.services.customer_updates import addresses
    from app.routers import workspaces
    out={**info,'wording':wording(info)}
    def hold(why):
        return {**out,'reason':why}
    if info['reason']:
        return out
    kind,number=info['kind'],info['number']
    if not number:
        return hold(f'Ask which {kind} the customer wants changed.')
    if platform=='pds':
        store=getattr(req.app.state,'documents_store',None)
        docs=store.list_indexed_documents() if store and hasattr(store,"list_indexed_documents") else []
    else:
        docs=workspaces.load(workspaces.location(req,'sdc','estimates_invoices'))
    hits=[d for d in docs if str(d.get('number' if platform=='pds' else 'document_number','')).upper()==number
          and str(d.get('type' if platform=='pds' else 'document_type','')).lower()==kind and d.get('platform',platform)==platform]
    if len(hits)!=1:
        return hold(f'Confirm one saved {kind} in this workspace. Check the number or sync status.')
    doc=hits[0]
    key=doc.get('filename' if platform=='pds' else 'id')
    if not key or doc.get('deleted') or doc.get('archived_at') or doc.get('deleted_at') or doc.get('archived') or doc.get('signature_data') or doc.get('approved') or doc.get('signed_at') or doc.get('invoice_purpose')=='materials_deposit' or doc.get('quickbooks_txn_id') or doc.get('quickbooks_verified') or str(doc.get('status','')).strip().lower() in {'void','voided','cancelled','canceled','paid','approved','accepted','signed','converted','posted','closed','completed'} or str(doc.get('paid') or '0') not in ('0','0.0','0.00','False'):
        return hold('Review this document’s approval, payment or sync status in the office before editing.')
    if platform=='pds':
        from app.services.pds_document_locks import edit_hold
        if reason:=edit_hold(req,doc):
            return hold(reason)
    if sender is not None:
        if platform=='pds':
            crm=getattr(req.app.state,'crm_store',None)
            customers=crm._load_items(crm.customers_path) if crm else []
            contacts=crm._load_items(crm.contacts_path) if crm else []
        else:
            customers=workspaces.load(workspaces.location(req,'sdc','customers'))
            contacts=[]
        emails=addresses(sender)
        if len(emails)!=1:
            return hold('Verify the requester in the customer directory.')
        def inactive(c):
            return (c.get('active') is False or c.get('inactive') or c.get('archived') or c.get('deleted_at')
                    or c.get('archived_at') or c.get('deleted') or str(c.get('status','')).lower() in ('inactive','deleted','archived'))
        people=[c for c in contacts if emails[0] in addresses(c.get('email'))]
        if any(inactive(c) for c in people):
            return hold('Verify the current customer contact.')
        linked={c.get('customer_id') for c in people}
        matches=[c for c in customers if c.get('id') in linked or any(emails[0] in addresses(c.get(k)) for k in ('email','invoice_email','customer_email','contact_email'))]
        name=str(doc.get('customer') or '').strip().casefold()
        payers=[c for c in customers if (c.get('id')==doc['customer_id'] if doc.get('customer_id') else
                name and str(c.get('company_name') or c.get('name') or '').strip().casefold()==name)]
        if len(matches)!=1 or matches!=payers or not matches[0].get('id') or linked-{matches[0]['id']} or inactive(matches[0]):
            return hold('Verify the sender and the customer on the document. No changes have been made.')
    field=info['field']
    key_name=('ship_to' if platform=='pds' else 'address') if field=='billing_address' else field
    return {**out,'record':key,'customer':doc.get('customer',''),'stamp':digest(doc),'updated':doc.get('updated_at') or '',
            'current':doc.get(key_name,'') if field in ('billing_address','po_number') else ''}


def check(stamp,doc):
    if not compare_digest(stamp,digest(doc)):
        raise HTTPException(409,'The document changed. Reopen the request and review the latest version.')


def from_case(req,platform,ident):
    from app.routers import pds_moses_center as center
    from app.services import sdc_mail_intake as atlas
    with (center if platform=='pds' else atlas).database(req) as db:
        if platform=='pds':
            record=db.execute('SELECT source,data FROM cases WHERE id=?',(ident,)).fetchone()
            if not record or str(record[0]).startswith('manual-'):
                return {}
            row=json.loads(record[1])
            if (row.get('kind') not in ('Invoice correspondence','Estimate correspondence','Question','Payment inquiry')
                    or row.get('moses_cc') or row.get('reply_example') or row.get('mail_signal') or row.get('channel','Email')!='Email'):
                return {}
            verified=row.get('mail_trust')=='office'
        else:
            row=atlas.ticket(db,ident)
            if (row.get('kind')!='Inquiry' or row['fields'].get('mail_signal') or row['fields'].get('reply_example')
                    or row.get('reply',{}).get('status') in {'Accepted','Sending','Check delivery'}):
                return {}
            verified=row['fields'].get('office_forward') is True
    if platform=='pds' and row.get('reply_id'):
        from app.services import pds_business_mail
        if pds_business_mail.load(req,row['reply_id']).get('status')!='draft':
            return {}
    if row.get('reply_owner') and str(row['reply_owner'])!=str(req.state.auth_user.get('id')):
        return {}
    if row.get('state')!='Review' or row.get('inbox_folder') in {'Spam','Trash','Reviewed'}:
        return {}
    subject,body,sender=(row.get(k) or '' for k in ('subject','body','sender'))
    info=intent(subject,body,sender)
    if not info:
        return {}
    envelope=reading.forward(subject,body,sender)[0]
    from app.services.customer_updates import addresses
    stored=row.get('original_sender') or (row.get('fields') or {}).get('original_sender')
    if (row.get('forwarded_by') and not envelope) or (stored and addresses(stored)!=addresses(envelope.get('original_sender') or sender)):
        return dict(info,reason='Check the original sender before opening the document.')
    if envelope and not verified:
        return dict(info, reason='Verify the original customer and document on this forward.')
    return resolve(req,platform,info,envelope.get('original_sender') or sender)


def open_review(req,platform,payload):
    """Read the latest copy only when the reviewed document and requester still match."""
    from app.routers import workspaces, documents
    actor=getattr(req.state,'auth_user',None) or {}
    if not isinstance(actor,dict) or not actor.get('id') or actor.get('role','office_admin')!='office_admin':
        raise HTTPException(403,'Office Admin access required.')
    if bool(payload.ident)==bool(payload.command):
        raise HTTPException(422,'Choose a single request.')
    if payload.ident:
        out=from_case(req,platform,payload.ident)
    else:
        info=intent('',payload.command)
        out=resolve(req,platform,info) if info else {}
    if not out.get('record') or out.get('reason') or out.get('stamp')!=payload.stamp:
        raise HTTPException(409,'The request or document changed. Reopen the review.')
    if platform=='pds':
        doc=req.app.state.documents_store.get_document(out['record'])
    else:
        items=workspaces.load(workspaces.location(req,'sdc','estimates_invoices'))
        doc=next((d for d in items if d.get('id')==out['record']),None)
    check(payload.stamp,doc)
    return dict(change=out,doc=documents._doc_response(doc) if platform=='pds' else doc)


def chat(req,payload):
    p=req.session.get('active_platform')
    actor=getattr(req.state,'auth_user',None)
    if (p not in ('pds','sdc') or getattr(req.state,'auth_role',None)!='office_admin'
            or not isinstance(actor,dict) or not actor.get('id') or actor.get('role','office_admin')!='office_admin'
            or not getattr(req.app.state,'data_dir',None)
            or getattr(getattr(payload,'task_context',None),'attachment_id',None)):
        return
    command=payload.message.strip()
    if len(command)>1200:
        return
    history=getattr(payload,'history',[]) or []
    previous=history[-1].get('content','') if history and history[-1].get('role')=='assistant' else ''
    match=re.match(r'^Review changes to '+p.upper()+r' ((?:RE|JS)\d+|(?:INV|EST)-\d+)\.',previous)
    if match and not DOC.search(command) and re.match(r'(?i)^(?:actually[, ]+|instead[, ]+|please )?(?:change|update|add|include|remove|double|triple|multiply|set|take off|increase|decrease|reduce)\b',command):
        command=match[1]+' '+re.sub(r'^(?:actually|instead)[, ]+','',command,flags=re.I)
    if not DOC.search(command):
        return
    info=intent('',command)
    if not info:
        return
    out=resolve(req,p,info)
    if not out.get('record'):
        if p=='pds' and info['field']=='lines' and out.get('reason','').startswith('Confirm one saved estimate'):
            return  # The existing picker can find a historical estimate.
        return dict(workspace=p,read_only=True,answer=out['reason'],navigation=[],matches=[])
    title='Review changes to '+p.upper()+' '+out['number']+'. Nothing has been saved or sent.'
    line=(out.get('current') or 'Not set')+' → '+out['value'] if out.get('value') else out['instruction']
    nav=dict(target='document_change',label='Review '+out['kind']+' changes',command=command,stamp=out['stamp'])
    return dict(workspace=p,read_only=True,answer=title,navigation=[nav],editor_preview=[out['customer'],line],matches=[])
