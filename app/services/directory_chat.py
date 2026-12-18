"""Verified office directory edits from chat. A separate button approves one reviewed field."""
from contextlib import ExitStack
from hashlib import sha256
from hmac import compare_digest
import json
import re

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from app.services import document_requests, pds_billing_replies
from app.services.customer_updates import addresses, PUBLIC_MAIL
from app.services.file_transaction import file_transaction

router = APIRouter(prefix='/directory-action')
FIELDS = {
    'payment_terms': (r'(?:payment |net |billing )?terms', 'Payment terms'),
    'billing_address': (r'(?:default )?(?:bill[ -]?to(?: address)?|billing address)', 'Default billing address'),
    'address': (r'(?:main|company|primary|office|business|directory|customer) address', 'Main address'),
    'invoice_email': (r'(?:invoice|billing|invoicing|a/?p) e-?mail(?: address)?', 'Invoice email'),
    'email': (r'e-?mail(?: address)?', 'Email'),
    'phone': (r'(?:(?:office|work|main|business) )?phone(?: number)?', 'Office phone'),
    'cell_phone': (r'(?:cell|mobile)(?: ?phone)?(?: number)?', 'Cell phone'),
    'name': (r'contact name|primary contact', 'Contact name'),
    'ask': (r'address', 'Address'),
}
LABEL = '|'.join(p for p,_ in FIELDS.values())
COMMAND = re.compile(r"^(?:(?:hey )?(?:Moses|Atlas)[, ]+)?(?:(?:can|could|would|will) you |"
                     r"(?:i|we) (?:need|want) you to )?(?:please )?(?:set|update|change|correct|switch|fix|edit|make) (?:the )?",re.I)
OTHER = re.compile(r'\b(?:ticket|dispatch|employee|job|jobsite|tech|technician|vendor|supplier|product|sku|order|parts?|estimate|quote|reminder|settings|receipt|PO|JS\d+|RE\d+|(?:INV|EST)-\d+)\b',re.I)
RESTRICT = re.compile(r"\b(?:not|never|unless|if|maybe|or|except|only|instead|after|before|pending|until|then|send|approve|ignore|pay|refund|wire|bank|ach|login|password|don['’]?t)\b|[;<>\r\n]",re.I)
GUIDE = "Name one customer and one field to review. For example, “Set payment terms for Sample Company to Net 45.”"


class ReviewNeeded(ValueError):
    pass


class Approval(BaseModel):
    model_config=ConfigDict(extra='forbid')
    command: str = Field(min_length=1,max_length=600)
    token: str = Field(pattern=r'^[0-9a-f]{64}$')


def parse(command):
    """One specific customer or named contact. Never infer from a job number or email thread."""
    text=command.strip().rstrip(' .?!')
    prefix=COMMAND.match(text)
    if not prefix or len(text)>600 or RESTRICT.search(text):
        raise ReviewNeeded(GUIDE)
    body=text[prefix.end():]
    pair=re.split(r' (?:(?<!bill )to|as|is) ',body,maxsplit=1,flags=re.I)
    if len(pair)!=2:
        raise ReviewNeeded(GUIDE)
    left,value=pair
    old=''
    if match:=re.search(r' from (net[ -]?\d{1,3})$',left,re.I):
        old=match[1]
        left=left[:match.start()]
    if match:=re.fullmatch(rf'({LABEL}) (?:on|for|of|at) (.+)',left,re.I):
        label, name=match.groups()
    elif match:=re.fullmatch(rf"(.+?)(?:['’]s)? ({LABEL})",left,re.I):
        name,label=match.groups()
    elif re.fullmatch(r'net[ -]?\d{1,3}',value,re.I) and left:
        name,label=left,'terms'
    else:
        raise ReviewNeeded(GUIDE)
    key=next(k for k,(pattern,_) in FIELDS.items() if re.fullmatch(pattern,label,re.I))
    name=re.sub('^(?:the )?(?:customer|account) ', '', name,flags=re.I)
    contact=''
    if m:=re.fullmatch(r'(?:contact )?(.+?) at (.+)',name,re.I):
        contact,name=m.groups()
    elif re.match('contact ',name,re.I):
        raise ReviewNeeded('Give the full contact name and company, such as “Change contact Jane Doe at Sample Company cell to …”.')
    if contact and key not in ('phone','cell_phone','email','name'):
        raise ReviewNeeded('Change that field on the customer account. Name the customer without a contact.')
    if old and key!='payment_terms':
        raise ReviewNeeded(GUIDE)
    if not name or not value or len(name)>150 or len(contact)>100 or any(c in name+contact for c in '@:/'):
        raise ReviewNeeded(GUIDE)
    return key,name,contact,value,old


def normal(text):
    return ' '.join(str(text or '').casefold().split())


def unique(rows, field, name, kind):
    exact=[r for r in rows if normal(r.get(field))==normal(name)]
    if len(exact)!=1 or not exact[0].get('id') or sum(r.get('id')==exact[0]['id'] for r in rows)!=1:
        raise ReviewNeeded(f'Check the full {kind} name in this workspace. I need one exact match.')
    record=exact[0]
    if (record.get('active') is False or normal(record.get('status')) in ('inactive','deleted','archived')
            or any(record.get(k) for k in ('inactive','archived','archived_at','deleted','deleted_at'))):
        raise ReviewNeeded(f'Check the inactive {kind} in the directory first.')
    return record


def number(term):
    m=re.fullmatch(r'net[ -]?([1-9]\d{0,2})(?: days?)?',term.strip(),re.I)
    if not m or int(m[1])>120:
        raise ReviewNeeded('Specify one payment term between Net 1 and Net 120. Review other terms manually.')
    return 'Net '+m[1]


def values(p,field,raw,old,row,company,customers,contacts):
    key='phone_number' if field=='phone' and p=='pds' else 'contact' if field=='name' and p=='sdc' else field
    prior=str(row.get(key) or '').strip()
    value=' '.join(raw.split())
    if field=='payment_terms':
        value=number(value)
        if old and number(old)!=number(prior):
            raise ReviewNeeded('The old terms differ from the directory. Verify the account first.')
        if prior and re.fullmatch(r'net[ -]?[1-9]\d{0,2}',prior,re.I) and number(prior)==value:
            raise ReviewNeeded('This customer already has those payment terms.')
    elif field in ('billing_address','address'):
        valid=document_requests.address('Change the billing address to '+value)
        if not valid:
            raise ReviewNeeded('Use a full address with street, city, state and ZIP. Leave jobsite changes to the ticket.')
        if field=='address':
            match=re.fullmatch(r'(.+),\s*([A-Za-z .’\'-]+),\s*([A-Za-z]{2}) (\d{5}(?:-\d{4})?)',value)
            if not match or re.search(r'\bP\.?O\.? Box\b',value,re.I):
                raise ReviewNeeded('Use a main street address in the format “123 Example Way, Irvine, CA 92618”.')
            if p=='pds':
                fields=('address','city','state','zip_code')
                prior=', '.join(filter(None,(prior,str(row.get('city') or ''),' '.join(str(row.get(k) or '') for k in fields[2:]).strip())))
                return prior,value,dict(zip(fields,match.groups()))
    elif field in ('phone','cell_phone'):
        if not re.fullmatch(r'(?:\+?1[ .-]?)?(?:\([2-9]\d{2}\)|[2-9]\d{2})[ .-]?[2-9]\d{2}[ .-]?\d{4}',value):
            raise ReviewNeeded('Give one complete phone number, including area code.')
    elif field=='name':
        if not re.fullmatch(r"[A-Za-zÀ-ÿ][\w.'’\-]*(?: [A-Za-zÀ-ÿ][\w.'’\-]*){1,4}",value) or re.search(
                r'\b(?:and|add|remove|delete|change|update|clear|set)\b',value,re.I):
            raise ReviewNeeded('Give one full contact name.')
        if any(c.get('customer_id')==company['id'] and normal(c.get('name'))==normal(value) for c in contacts):
            raise ReviewNeeded('Check existing contacts with this name first.')
    elif field in ('invoice_email','email'):
        value=value.lower()
        if not pds_billing_replies.ADDRESS.fullmatch(value) or '..' in value or re.search(r'(?:^|[.@])[-.]|[-.][.@]',value):
            raise ReviewNeeded('Give one valid email address.')
        domain=value.rpartition('@')[2]
        sources=[prior] if prior else [company.get('email',''),company.get('invoice_email','')]
        known=[a for src in sources for a in addresses(src)]
        if (domain in PUBLIC_MAIL or not known or any(a.rpartition('@')[2]!=domain for a in known)
                or prior and (len(known)!=1 or ';' in prior or ',' in prior)
                or any(r.get('id')!=company['id'] and any(value in addresses(r.get(k))
                       for k in ('email','customer_email','invoice_email','contact_email')) for r in customers)
                or any(c.get('customer_id')!=company['id'] and value in addresses(c.get('email')) for c in contacts)):
            raise ReviewNeeded('Verify the mailbox independently before changing domains, shared addresses or distribution lists.')
    else:
        raise ReviewNeeded('Is that the main address or billing address? Use the ticket for a jobsite.')
    return prior,value,{key:value}


def review(req,p,command,token=None,*,apply=False):
    from app.routers import workspaces
    from app.routers.platform_layout import guard
    from app.services.pds_center_access import require
    guard(req,p,True)
    actor=req.state.auth_user
    if not isinstance(actor,dict) or not actor.get('id') or actor.get('role','office_admin')!='office_admin':
        raise HTTPException(403,'Office admin required.')
    if p=='pds':
        require(req)
    else:
        workspaces.guard(req,p,'customers')
    field,name,contact,raw,old=parse(command)
    if field=='ask':
        raise ReviewNeeded('Is that the main address or billing address? Use the ticket for a jobsite.')
    with ExitStack() as stack:
        if p=='pds':
            crm=req.app.state.crm_store
            stack.enter_context(file_transaction(crm.customers_path))
            stack.enter_context(file_transaction(crm.contacts_path))
            customers,contacts=crm.ticket_phone_directory()
        else:
            path=workspaces.location(req,p,'customers')
            stack.enter_context(workspaces._lock)
            stack.enter_context(file_transaction(path))
            customers,contacts=workspaces.load(path),[]
        company=unique(customers,'company_name' if p=='pds' else 'name',name,'customer')
        row=company
        if contact and p=='pds':
            company_contacts=[c for c in contacts if c.get('customer_id')==company['id']]
            row=unique(company_contacts,'name',contact,'contact')
            if sum(c.get('id')==row['id'] for c in contacts)!=1:
                raise ReviewNeeded('Check this contact in the directory first.')
        if contact and p=='sdc' and normal(contact)!=normal(company.get('contact')):
            raise ReviewNeeded('Use the exact primary contact and customer names.')
        if not contact and field=='name' and p=='pds':
            raise ReviewNeeded('Give the existing contact and company name, such as “Change contact name for Jane Doe at Sample Company to Jane Sample.”')
        prior,value,changes=values(p,field,raw,old,row,company,customers,contacts)
        if normal(prior)==normal(value):
            raise ReviewNeeded('That value is already saved.')
        label=FIELDS[field][1]
        note='This changes the directory only. Existing jobs, documents and QuickBooks records stay unchanged.'
        add_term=False
        if field=='payment_terms' and p=='pds':
            pricing=req.app.state.pricing_store
            stack.enter_context(file_transaction(pricing.path))
            terms=pricing.load()['billing_terms']
            add_term=value not in terms
            if add_term:
                note=f'This also adds {value} to billing terms. '+note
        if field=='address':
            note='This address may also be used for new billing or shipping when there is no separate default. '+note
        if field in ('invoice_email','email'):
            note='Verify this mailbox before approving. '+note
        stamp=sha256(json.dumps([p,actor['id'],command,company,row,changes,add_term],sort_keys=True).encode()).hexdigest()
        if (token is not None or apply) and (not token or not compare_digest(stamp,token)):
            raise HTTPException(409,'The record changed. Ask again to see the new details.')
        if apply:
            if p=='sdc':
                from datetime import datetime, timezone
                company.update(changes,updated_at=datetime.now(timezone.utc).isoformat())
                workspaces.save(path,customers)
            elif contact:
                crm.update_contact(str(row['id']),changes)
            elif field=='invoice_email':
                crm.confirm_billing_email(str(company['id']),prior,value)
            else:
                if add_term:
                    pricing.save({'billing_terms':[*terms,value]},actor=actor.get('name') or str(actor['id']))
                crm.update_customer(str(company['id']),changes)
        return dict(customer=(contact+' · ' if contact else '')+name,label=label,note=note,
                    current=prior,value=value,token=stamp,applied=apply)


def follow_up(history,p,text):
    """Use only the immediately preceding proposal in this workspace."""
    if len(history)<2 or history[-1].get('role')!='assistant' or history[-2].get('role')!='user':
        return
    last=history[-1].get('content','')
    previous=history[-2].get('content','')
    if last.startswith('Review '+p.upper()+' directory change.'):
        if m:=re.fullmatch(r"(?:(?:actually|instead|sorry)[, ]+)?(?:make (?:that|it) |change (?:it|that) to |use )?(net[ -]?\d{1,3})(?: instead)?[.!]?",text,re.I):
            try:
                key,name,_,_,old=parse(previous)
            except ReviewNeeded:
                return
            if key=='payment_terms':
                prior=' from '+old if old else ''
                return 'Set payment terms for '+name+prior+' to '+m[1]
    if last.startswith(p.upper()+' directory · Is that the main address') and re.fullmatch(
            r'(?:the )?(?:main|billing)(?: address)?[.!]?',text,re.I):
        try:
            key,name,_,raw,_=parse(previous)
        except ReviewNeeded:
            return
        if key=='ask':
            label='billing' if 'billing' in text.lower() else 'main'
            return f'Set {label} address for {name} to {raw}'


def chat(req,payload):
    p=req.session.get('active_platform')
    if p not in ('pds','sdc') or getattr(getattr(payload,'task_context',None),'attachment_id',None):
        return
    text=payload.message.strip()
    command=follow_up(getattr(payload,'history',None) or [],p,text)
    if not command:
        if (not COMMAND.match(text) or OTHER.search(text)
                or not re.search(rf'\b(?:{LABEL}|net[ -]?\d{{1,3}})\b',text,re.I)):
            return
        # Keep tickets, document drafting and staff edits in their native conversations.
        if re.match(r'(?:this|that|their|my|his|her|our) (?:phone|cell|address|e-?mail)\b',text[COMMAND.match(text).end():],re.I) and not re.search(
                r'\b(?:customer|account|contact|for|at|of)\b',text,re.I):
            return
        command=text
    result=dict(workspace=p,read_only=True,navigation=[],matches=[])
    try:
        proposal=review(req,p,command)
    except ReviewNeeded as reason:
        return dict(result,answer=p.upper()+' directory · '+str(reason))
    except HTTPException as error:
        if error.status_code not in (401,403):
            raise
        return dict(result,answer='An office admin can review customer changes in the selected workspace.')
    result.update(answer='Review '+p.upper()+' directory change. Nothing has been saved or sent.',
                  navigation=[dict(target='directory_change',label='Review customer change',
                                   command=command,token=proposal['token'])],
                  editor_preview=[proposal['customer'],proposal['label']+' · '+(proposal['current'] or 'Not set')+' → '+proposal['value']])
    return result


def endpoint(platform,payload,request,response,*,apply=False):
    response.headers['Cache-Control']='private, no-store'
    try:
        return review(request,platform,payload.command,payload.token,apply=apply)
    except ReviewNeeded as exc:
        raise HTTPException(409,str(exc)) from exc


@router.post('/{platform}/preview')
def preview(platform:str,payload:Approval,request:Request,response:Response):
    return endpoint(platform,payload,request,response)


@router.post('/{platform}/apply')
def apply(platform:str,payload:Approval,request:Request,response:Response):
    return endpoint(platform,payload,request,response,apply=True)
