"""Office-admin review of incoming reception and accounting mail."""
import datetime as dates
import hashlib
import json
import os
import re
import sqlite3
from contextlib import closing, contextmanager, nullcontext
from datetime import date, datetime, timezone
from email.utils import parseaddr
from functools import lru_cache
from html.parser import HTMLParser
from io import BytesIO
from pathlib import Path
from threading import BoundedSemaphore
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID, uuid4, uuid5, NAMESPACE_URL

import requests
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from app.services import pds_center_intake as intake_reading, pds_ready_work, pds_billing_replies, pds_shipment_inbox
from app.services import pds_payment_evidence, pds_reply_drafts, pds_visit_watch
from app.services import pds_customer_answers, pds_customer_requests
from app.services import pds_vendor_onboarding, pds_bill_reading, pds_inquiry_jobs, pds_work_order_review
from app.services import pds_center_access as access
from app.routers.pds_office_reports import PinInput
from app.services.pds_inquiry_reading import email_request_text
from app.services import moses_resend_events, pds_business_mail, pds_mail_threads, pds_inquiry_reading as reading

router=APIRouter(prefix='/pds-moses-center')
Kind=Literal['Financial statement','Estimate approval','Estimate correspondence','Invoice correspondence','Invoice receipt confirmation','Purchase order correspondence','Customer purchase order','Service request','Estimate request','Question','Document request','Schedule inquiry','Job status inquiry','Work order correspondence','Large-scale bid','Signed agreement','Expense receipt','Supplier bill','Shipment','Order confirmation','Will-call pickup','Service concern','Payment inquiry','Spam']
Lane=Literal['Reception','Accounting','Parts & shipping','Estimates','Invoices','Purchase orders','Large-scale bids','Agreements']
LIMIT=8*1024*1024


admin = access.require


@router.get('/access')
def center_access(req: Request):
    access.office(req)
    return {"unlocked": access.unlocked(req)}


@router.post('/unlock')
def unlock_center(req: Request, payload: PinInput):
    return access.unlock(req, payload.pin)


@router.post('/lock')
def lock_center(req: Request):
    access.office(req)
    req.session.pop(access.SESSION_KEY, None)
    return {"unlocked": access.unlocked(req)}


def now():
    return datetime.now(timezone.utc).isoformat()


@contextmanager
def database(req):
    root=getattr(req.app.state,'data_dir',None) or req.app.state.calendar_store.data_dir
    db=sqlite3.connect(Path(root)/'moses_intake.sqlite3',timeout=20)
    try:
        db.execute('CREATE TABLE IF NOT EXISTS cases(id TEXT PRIMARY KEY, source TEXT UNIQUE, data TEXT NOT NULL)')
        db.execute('CREATE TABLE IF NOT EXISTS files(id TEXT PRIMARY KEY, case_id TEXT, name TEXT, content BLOB)')
        db.execute('CREATE TABLE IF NOT EXISTS acceptance_rules(sender TEXT PRIMARY KEY)')
        with db:
            yield db
    finally:
        db.close()


class Input(BaseModel):
    lane: Lane='Reception'
    sender: str=Field(max_length=320)
    subject: str=Field(min_length=1,max_length=500)
    body: str=Field(max_length=100000)


def first(regex,text):
    match=re.search(regex,text,re.I|re.M)
    return match[1].strip() if match else ''


def iso_date(value):
    for fmt in ('%Y-%m-%d','%m/%d/%Y','%m/%d/%y'):
        try:
            return datetime.strptime(value,fmt).date().isoformat()
        except ValueError:
            continue
    return ''


def supplier_evidence(text):
    return re.search(r"\b(?:(?:vendor|supplier)\s+(?:bill|invoice)|invoice\s*(?:no\.|number|#|total)|balance due|bill from|attached (?:supplier |vendor )?(?:bill|invoice))\b|\binvoice\s*#\s*\w", text, re.I)


from app.services import pds_intake_evidence as intake_evidence


def destination(kind):
    if kind=="Signed agreement":return "Agreements"
    if kind=="Large-scale bid":return "Large-scale bids"
    if kind in ('Estimate request','Estimate approval','Estimate correspondence'):return 'Estimates'
    if kind in ('Invoice correspondence','Invoice receipt confirmation'):return 'Invoices'
    if kind=='Purchase order correspondence':return 'Purchase orders'
    if kind=='Customer purchase order':return 'Purchase orders'
    if kind in ('Shipment','Order confirmation','Will-call pickup'):
        return 'Parts & shipping'
    if kind in ('Financial statement','Expense receipt','Supplier bill', 'Payment inquiry'):
        return 'Accounting'
    return 'Spam' if kind == 'Spam' else 'Reception'


def email_domain_is_office(value):
    return reading.mailbox(value)[1].casefold().endswith('@prioritydoors.com')


def inbox_reply_action(row):
    """Suggest the action requested in the newest reply, including on saved tickets."""
    subject = row.get('subject', '')
    if not re.match(r'^\s*(?:(?:fw|fwd):\s*)*re:', subject, re.I):
        return ''
    source, original, _ = reading.forward(subject, row.get('body', ''), row.get('sender', ''))
    message = original if re.match(r'^\s*(?:fw|fwd):', subject, re.I) else row.get('body', '')
    newest = re.split(r'(?im)^\s*(?:>|from:|on .+ wrote:|-----original message-----)', message or '', 1)[0].strip()
    newest = email_request_text(newest)
    if (re.search(r'\bPDS schedule\b', subject, re.I)
        and email_domain_is_office(source.get('original_sender') or row.get('sender', ''))
        and re.fullmatch(r'(?:10[/-]4|got it|understood|confirmed|thanks)[.! ]*', newest, re.I)):
        return 'Schedule acknowledged'
    if row.get('kind') in ('Estimate correspondence','Work order correspondence'):
        context, _ = pds_reply_drafts.contextual(row)
        if context and context.get('topic') == 'schedule':
            return 'Review requested installation dates'
    if row.get('kind') in ('Estimate correspondence','Work order correspondence') and re.search(
        r'\b(?:can|could) (?:we|you) (?:schedule|book) (?:the |this |our )?(?:install(?:ation)?|work|visit)\b', newest, re.I
    ):
        return 'Review requested installation dates'
    return ''


def signature_contact(body):
    # Contact details are useful evidence, but the office address is never a jobsite.
    split=re.split(r'(?im)^\s*(?:thanks|thank you|best regards|kind regards)[,.! ]*$',body,maxsplit=1)
    if len(split)<2:return {}
    footer=re.split(r'(?im)^\s*(?:from:|on .+ wrote:|outlook for|sent from|the information contained|confidentiality)',split[1],maxsplit=1)[0]
    lines=[line.strip() for line in footer.splitlines() if line.strip()][:12]
    signature='\n'.join(lines)
    company_lines=[line for line in lines[1:] if len(line)<=100 and not re.search(
        r"@|https?://|\d|\b(?:director|chief|president|executive|manager|coordinator|officer|supervisor|engineer|sales representative|assistant)\b",line,re.I)]
    company=next((line for line in company_lines if re.search(r' & |\b(?:LLC|Inc\.?|Corporation|Company|Properties|Management|Realty|Hotels?|Resort)\b',line,re.I)), '')
    if not company and company_lines:
        domain=first(r'@[\w.-]*?([\w-]+)\.[a-z]{2,}\b',signature).casefold()
        company=next((line for line in company_lines if domain and domain in re.sub(r'[^a-z0-9]','',line.casefold())), '')
    if not company:
        # Many hotel and venue signatures put the property name immediately after the role.
        for title,candidate in zip(lines,lines[1:]):
            if re.search(r'\b(?:director|manager|president|officer)\b',title,re.I) and candidate in company_lines and re.fullmatch(r"[\w &.'’\-]{3,90}",candidate):
                company=candidate
                break
    person=lines[0] if lines and re.fullmatch(r"[A-Za-zÀ-ÿ.'’-]+(?: [A-Za-zÀ-ÿ.'’-]+){1,4}",lines[0]) else ''
    return dict(company=company,person=person,email=first(r'([\w.+-]+@[\w.-]+\.[A-Za-z]{2,})',signature),
                phone=first(r'(\(?\d{3}\)?[ .-]+\d{3}[ .-]\d{4})',signature))


def photo_type(raw):
    if raw.startswith(b'\xff\xd8\xff'):return 'image/jpeg'
    if raw.startswith(b'\x89PNG\r\n\x1a\n'):return 'image/png'
    if raw.startswith((b'GIF87a',b'GIF89a')):return 'image/gif'
    if raw[:4]==b'RIFF' and raw[8:12]==b'WEBP':return 'image/webp'
    return ''


def work_order_fields(subject, text):
    """Read explicit form fields without importing private property/access instructions."""
    result = {}
    heading = r'(?:requested work|work (?:order )?description|scope(?: of work)?|problem description|description(?: of work)?|service requested|maintenance request)'
    field = re.search(r'(?im)^[ \t]*'+heading+r'[ \t]*(?::[ \t]*|[ \t]*\n)', text)
    if field:
        lines = []
        for raw in text[field.end():].splitlines():
            value = raw.strip()
            if not value:
                if lines:
                    break
                continue
            if re.match(r'(?i)^(?:issue details|property notes|tenant|permission to enter|job site|access (?:code|instructions)|authorized by|vendor instructions|contact|invoice|site contact|priority|work order #|PO(?: number)?|purchase order|service address|phone|email|due date|supplier)\b',value):
                break
            lines.append(value)
            if len(lines) == 12:
                break
        if lines:
            result['scope'] = ' '.join(lines)[:4000]
    street = re.search(r'(?im)^[ \t]*(?:job\s*site(?: address)?|service address|site address|property address)\s*(?::\s*|[ \t]{2,}|\n\s*)(\d[^\n]+)', text)
    if street:
        result['address'] = re.split(r'[ \t]{3,}',street[1].strip())[0][:500]
    else:
        match = re.search(r'(?i)\b(?:work order|wo)\s*(?:#|no\.?|number)?\s*[\w-]*\d[\w-]*\s+for\s+(\d{1,7}\s+.+?)(?:\s+from\s+|$)', subject)
        if match:
            result['address'] = match[1].strip()[:500]
    return result


# This is a routing hint for review, never evidence of a posted payment.
MARKED_PAID = re.compile(
    r'^\s*(?:(?:fw|fwd)\s*:\s*)*invoice\s*#\s*[\w-]{0,30}\d[\w-]{0,30}'
    r'\s+marked (?:as )?paid by [^?\r\n]+$', re.I)


def classify(data,extracted,files=()):
    source,original,cover=reading.forward(data.subject,data.body,data.sender)
    clean=email_request_text(original or data.body)
    link_po=reading.customer_po(data.subject,clean,email_request_text(cover),extracted,files)
    content=data.subject+'\n'+clean+'\n'+extracted
    quote_request=bool(re.search(r'\b(?:RFQ|request for (?:a |an )?(?:quotation|quote|estimate)|(?:quote|estimate|pricing) request)\b',data.subject,re.I) or
        re.search(r'\b(?:please|could you|can you|we need|looking for|please provide|please send|could we get|can I get)\s+(?:(?:send|give|provide|prepare)\s+)?(?:(?:us|me)\s+)?(?:an?\s+)?(?:quote|estimate|pricing|price)\b',clean,re.I))

    po_title=r'\b(?:purchase order|customer PO|PO\s*(?:#|no\.|number|[-:]?\s*\d))'
    po_message=bool(re.search(po_title,data.subject,re.I)
                    or re.search(r'(?im)^\s*(?:customer )?purchase order(?:\s*(?:#|number|no\.|:|$))',extracted)
                    or re.search(r'\b(?:our|attached|enclosed|issuing)\s+(?:is\s+|please find\s+)?(?:our |the |a )?(?:purchase order|PO)\b',clean,re.I))
    current = re.split(r'(?im)^\s*(?:On .+ wrote:|-----Original Message-----|From:\s.+<[^>]+>)',clean,maxsplit=1)[0]
    cover_words=set(re.findall(r"[a-z0-9]+",current.casefold()))
    if extracted.strip() and cover_words.issubset({"hi","hello","team","fyi","please","see","find","review","the","this","attached","attachment","file","paperwork","document","forwarding","thanks","thank","you"}):
        current=extracted[:12000]
        if re.search(r"(?im)^\s*(?:request for (?:quotation|quote|estimate)|RFQ)\b",current):
            quote_request=True
    wants_payment = bool(re.search(r"\b(?:how (?:can|do|should) (?:i|we) (?:pay|send payment)|(?:pay|paying) (?:by|with) (?:a |an? )?(?:card|credit card|check|ach)|payment link|where (?:can|do|should) (?:i|we) (?:pay|send (?:a |the )?check))\b", current,re.I))
    visit_status = bool(re.search(r"\b(?:(?:update|status|eta|timing) (?:on|for|of) (?:our |the |my |this )?(?:visit|service call|appointment|repair|job|dispatch)|when (?:is|are|will|can|should) (?:our |the |my |your )?(?:technician|tech|visit|crew|appointment|you (?:arrive|be (?:here|out)))|(?:confirm|check) (?:our |the |my )?(?:appointment|visit) (?:date|time))\b",current,re.I))
    newest=re.split(r'(?im)^\s*(?:>|from:\s|on .{3,250} wrote:|[- ]*(?:original message|forwarded message)[- ]*)',original or data.body,1)[0]
    newest=re.sub(r'(?im)^\s*(?:sent|subject|to|cc|date):[^\n]*','',newest)
    followup = intake_evidence.followup_kind(data.subject, newest, files)
    if followup=='Work order correspondence' and quote_request and re.search(r'\b(?:quote|estimate|pricing)\b',newest,re.I):
        followup=''
    js_invoice = re.search(r'\bJS\d{4,}\b',data.subject+' '+newest,re.I)
    paid_notice = bool(MARKED_PAID.match(data.subject) or js_invoice and re.search(
        r'\b(?:we (?:have )?paid|payment (?:sent|made)|remittance|paid your invoice|payment receipt)\b',
        newest+' '+data.subject,re.I))
    invoice_copy = bool(js_invoice and re.search(
        r'\b(?:(?:can|could|would) you|please|(?:can|could) (?:we|i) (?:get|have))\b[^.!?\n]{0,60}'
        r'\b(?:copy|duplicate|resend|re-send)\b',newest,re.I))
    site_reply=bool(re.search(r"\b(?:i(?:[’']ll| will) be|i(?:[’']m| am)|you can list me as) (?:the |your )?(?:on[- ]?site )?(?:point of contact|contact)\b",newest,re.I))
    confirms_visit=bool(re.search(r"\b(?:let me know|please confirm|confirm with me)\b.{0,110}\b(?:date and time|visit time|visit date|when .*scheduled)\b",newest,re.I|re.S))
    status_question = re.search(r"\b(?:check(?:ing)? (?:back )?in|check(?:ing)? (?:on|whether|if)|status|update|confirm|wondering|were|have|has|are)\b.{0,160}\b(?:complet(?:ed|e)|finished|still scheduled|scheduled yet)\b",current,re.I|re.S)
    status_question=status_question and ('?' in current or re.search(r'\b(?:checking|check back|wondering|wanted to check|see if|could you confirm|please confirm)\b',current,re.I) or re.match(r'^\s*(?:were|has|have|are)\b',current,re.I))
    nte_update=first(r'\b(?:increase|raise|revise|change)\s+(?:the\s+)?(?:NTE|not.to.exceed(?: limit)?)\s+to\s+\$?([\d,]+(?:\.\d{2})?)',newest)
    internal_update=bool(nte_update and email_domain_is_office(source.get('original_sender') or data.sender)
                         and re.search(r'\b(?:dispatch|work order|service request)\b',data.subject,re.I))
    pickup=bool(re.search(r'\b(?:now |is |are )?ready (?:in |at |for )(?:will[ -]?call|pick[ -]?up|collection)|\b(?:available for pick[ -]?up|awaiting (?:your )?collection)\b',data.subject+'\n'+current,re.I)
                and not re.search(r"\b(?:not (?:yet )?ready|isn['’]t ready|when (?:will|is)|(?:will|should) be ready|is (?:it|my order|our order) ready)\b",current,re.I))
    if re.search(r'\b(?:PO\s*[-#]?\s*\d+|purchase order)\b',data.subject,re.I):
        pickup = pickup or bool(re.match(r'^\s*(?:(?:it(?:[’\']s| is)|(?:your |the )?order is)\s+)?all set for will[ -]call\s*(?:[.!]|$)',newest,re.I|re.M)
                                and not re.search(r'\b(?:not|unless|pending|if|hold|wait|cancel(?:led|ed)?)\b|\?',newest,re.I))
    # A forwarded sent reply can contain only the staff display name in its From header.
    header=reading.FROM.search(data.body)
    sender_name,sender_email=reading.mailbox(data.sender)
    office_message=bool(source and (email_domain_is_office(source.get('original_sender','')) or
        not source.get('original_sender') and header and sender_name and email_domain_is_office(sender_email)
        and header[1].strip().casefold()==sender_name.casefold()))
    recent_blocks=reading.FROM.split(original,maxsplit=1)
    earlier=recent_blocks[-1] if len(recent_blocks)>1 else ''
    prior_message=email_request_text(earlier)
    schedule_note=re.search(r'\b(?:please (?:confirm|send) (?:the |us the )?dates? (?:once|when)|let[’\']s schedule (?:it|this) (?:for|after)|check back (?:once|when) .{0,60}(?:date|schedul))\b',prior_message,re.I)
    acknowledged=bool(re.match(r'(?i)^\s*(?:will do|sounds good|understood|got it|okay|ok)\b',current))
    schedule_followup=bool(office_message and acknowledged and schedule_note)
    billing_concern=bool(re.search(r"\b(?:waiv(?:e|ing)|disput(?:e|ing)|questioning|contest(?:ing)?) (?:our |this |the |your |my |that )?(?:invoice|bill|charge)|\b(?:why (?:am i|are (?:we|you)) (?:being )?(?:billed|billing|charged|charging)|(?:you(?:'re| are|r)? billing me|billed me twice))\b",current,re.I))
    service_concern=bool(re.search(r"\b(?:formal complaint|unhappy with (?:the |your )?(?:repair|work|service)|repair (?:didn['’]t|did not) (?:hold|last|fix)|still (?:leaking|broken|rubbing) after (?:your|the) (?:repair|visit)|tech(?:nician)? never showed up)\b",current,re.I))
    bid_text=data.subject+'\n'+current+'\n'+extracted
    bid_invite=re.search(r"\b(?:invitation to bid|invite(?:d)? (?:you )?to bid|bid invitation|bid package|bid request|project rebid|last call for quotes|invited to submit pricing|request(?:ing)? bids|request for bids|bid solicitation|bids? due)\b",bid_text,re.I)
    construction=re.search(r"\b(?:construction|remodel|renovation|general contractor|division 0?8|project manual|construction plans|addend(?:um|a)|bid documents|plan room|drawings and spec(?:ification)?s)\b",bid_text,re.I)
    payment_intent=bool(re.search(r"\b(?:(?:i|we)(?:'d like| would like| want| need| am ready| are ready) to (?:pay|settle) (?:our |my |the |this |an? )?(?:bill|invoice|balance)|(?:can|could) (?:we|i) pay (?:this|it|the invoice))\b",current,re.I))
    wants_payment = wants_payment or payment_intent
    documents_requested=reading.requested_documents(data.subject,current)
    onboarding=pds_vendor_onboarding.review(data.subject,current,original,documents_requested)
    material_pricing=bool(re.search(r'\b(?:re[- ]?pric(?:e|ing)|updated (?:pricing|price)|revised (?:price|pricing))\b',current,re.I)
                         and re.search(r'\b(?:approval to proceed|subject to|not[- ]to[- ]exceed|NTE|pending (?:written )?approval)\b',current,re.I))
    asks_for_assessment = bool(re.search(r"\b(?:can|could|would|please|like to|need to|want to|possible to|hoping to)\b[^.!?\n]{0,100}\b(?:someone|somebody|a tech(?:nician)?|an estimator|you)\s+(?:(?:(?:come|stop|go|head)\s+)?(?:by|out|over)\s+(?:and |to )?)?(?:take a look|look (?:at|into)|assess|inspect|evaluate|measure)\b", current, re.I))
    visit_for_quote=bool(re.search(r'\b(?:appointment|site visit|walk[- ]?through) (?:for|to (?:get|provide|prepare)) (?:a |an )?(?:quote|estimate)\b',current,re.I))
    mixed_service=bool(re.search(r"\b(?:please|can you|could you|we need (?:you )?to)\s+(?:please\s+)?(?:send|schedule|dispatch)\s+(?:out\s+)?(?:a|your|the)\s+(?:service\s+)?tech(?:nician)?\b",current,re.I)
                       and re.search(r'\b(?:inspect|repair|troubleshoot|fix|not latching|won.t (?:open|close))\b',current,re.I)
                       and re.search(r'\b(?:quote|estimate|pric(?:e|ing))\b',current,re.I)
                       and not re.search(r"\b(?:do not|don['’]t|no need to)\s+(?:send|dispatch|schedule)|\b(?:only|just|solely) (?:for |to (?:get|provide) )?(?:an? )?(?:quote|estimate|pricing)\b",current,re.I))
    trade_bid=bool(construction and re.search(r"\b(?:we['’]re|we are|is|are) bidding (?:on )?(?:(?:a|an|the|this) )?[^.!?\n]{0,90}\b(?:remodel|renovation|construction|project)\b",current,re.I)
                   and re.search(r'\b(?:trade scope|scope[- ]of[- ]work|bid deadline|pricing (?:is )?due|division 0?8)\b',bid_text,re.I))
    bill_notice=bool(re.search(r'\b(?:your (?:invoice|bill)\b.{0,110}\b(?:available|ready)|(?:bills?|invoices?) (?:are|is) (?:now )?available from)\b',data.subject+'\n'+current,re.I)
                     and re.search(r'\binvoice\s+(?:number|#|no\.?)\s*\|?\s*(?:invoice\s+)?amount\b',current,re.I))
    order_received=bool(re.search(r'\b(?:thank you for your order|your\b[^!?\n]{0,75}\border (?:has been|was) received|your order (?:has been|was) received|order acknowledg(?:e)?ment)\b',data.subject,re.I)
                        or re.search(r"\b(?:we['’]ve|we have) received your order\s*(?:number|no\.?|#)\s*[\w-]*\d",current,re.I))
    processing_receipt = bool(re.fullmatch(r'\s*(?:(?:fw|fwd)\s*:\s*)*(?:purchase )?order received[.!]?\s*',data.subject,re.I)
                              and re.search(r'\byour (?:purchase )?order (?:has been|was|is) (?:submitted for processing|received|accepted)\b',' '.join(newest.split()),re.I))
    shipment_notice=bool(re.match(r'^(?:(?:fw|fwd)\s*:\s*)*(?:shipment notification|shipping confirmation|shipment confirmation)\b',data.subject,re.I)
                         and re.search(r'\b(?:ship(?:ped| date)|tracking|sold to|packing slip)\b',current+' '+extracted,re.I))
    # Read the customer's current decision separately from carrier links and quoted notices.
    work_order_update = bool(
        re.search(r'(?:^|[.!?]\s+|\n)\s*(?:this |the |your |our )?(?:quote|estimate|proposal) (?:has been|was|is) approved\b',newest,re.I)
        and re.search(r'\b(?:work order|WO)\s*(?:number|no\.?|#|:)\s*[:#]?\s*[\w-]*\d',newest,re.I)
        or re.search(r'\b(?:attached|enclosed|please see|here is|sending)\s+(?:(?:the|an?|is|our)\s+)*(?:updated|revised|amended) work order\b',newest,re.I)
    )
    receipt=intake_reading.expense(data.subject,current,extracted,source.get('original_sender') or data.sender)
    if re.search(r'guaranteed.*(?:seo|rankings)|buy followers|crypto giveaway',content,re.I):
        kind='Spam'
    elif reading.invoice_confirmation(data.subject,data.body,data.sender,files):
        kind='Invoice receipt confirmation'
    elif (re.search(r'\b(?:completed|signed|fully executed)\b',data.subject,re.I)
          and (re.search(r'\b(?:final agreement|agreement completed|all parties (?:have )?signed)\b',current+'\n'+extracted,re.I)
               or any(re.search(r'\bsigned\.pdf$',f,re.I) for f in files))
          and re.search(r'\b(?:agreement|contract|acrobat sign|docusign)\b',content+' '+str(source.get('original_sender','')),re.I)):
        kind='Signed agreement'
    elif followup:
        kind=followup
    elif material_pricing:
        kind='Estimate correspondence'
    elif work_order_update:
        kind='Work order correspondence'
    elif shipment_notice:
        kind='Shipment'
    elif billing_concern:
        kind='Invoice correspondence'
    elif service_concern:
        kind='Service concern'
    elif pickup:
        kind='Will-call pickup'
    elif schedule_followup:
        kind='Work order correspondence'
    elif paid_notice:
        kind='Payment inquiry'
    elif invoice_copy and not documents_requested:
        kind='Invoice correspondence'
    elif onboarding.get("site_visit"):
        kind="Estimate request"
    elif "Registration application" in onboarding.get("items",()):
        kind="Document request"
    elif receipt and not ((wants_payment and not bill_notice) or quote_request or visit_status or mixed_service or bid_invite or link_po or shipment_notice
                          or re.search(r'\b(?:service request|work order|request for service)\b',data.subject,re.I)
                          or (re.search(po_title,data.subject+' '+current,re.I) and receipt['payment_evidence']!='Payment shown')):
        kind='Expense receipt'
    elif bill_notice:
        kind='Supplier bill'
    elif wants_payment:
        kind='Payment inquiry'
    elif link_po and reading.portal_po(data.subject,current):
        kind='Customer purchase order'
    elif order_received or processing_receipt:
        kind='Shipment' if reading.FULFILLMENT.search(data.subject+'\n'+current) else 'Order confirmation'
    elif (bid_invite and construction) or trade_bid:
        kind='Large-scale bid'
    elif status_question and not quote_request:
        kind='Job status inquiry'
    elif internal_update:
        kind='Work order correspondence'
    elif visit_status or (site_reply and confirms_visit):
        kind='Schedule inquiry'
    elif re.search(r'\b(?:update|status|follow[ -]?up) (?:on|for) (?:my |our |the |that )?(?:existing |previous )?(?:estimate|quote|proposal)\b', current, re.I):
        kind='Estimate correspondence'
    elif (visit_for_quote or asks_for_assessment) and not link_po and not po_message:
        kind='Estimate request'
    elif mixed_service and not visit_for_quote:
        kind='Service request'
    elif quote_request:
        kind='Estimate request'
    elif re.search(r'\b(?:remittance|payment (?:status|confirmation|advice)|proof of payment|when (?:is|was|will).*?(?:due|paid)|past due reminder)\b',content,re.I):
        kind='Payment inquiry'
    elif (re.search(po_title,data.subject+' '+current,re.I) and
          re.search(r"\b(?:can|could|would|are you able to|please)\b.{0,55}\b(?:provide|send|confirm|check|share)\b.{0,40}\b(?:tracking|ship date|delivery date|order status)\b",current,re.I)):
        kind='Purchase order correspondence'
    elif link_po:
        kind='Customer purchase order'
    elif re.search(r'\b(?:shipped|shipment|shipping confirmation|tracking (?:number|no\.|#)|packing slip)\b',data.subject,re.I):
        kind='Shipment'
    elif re.search(r'\b(?:order (?:confirmation|acknowledg(?:e)?ment)|order (?:has been |is )?confirmed)\b',data.subject,re.I):
        kind='Order confirmation'
    elif not re.search(r'\b(invoice|bill|quote|estimate|proposal)\b',data.subject,re.I) and (re.search(r'\b(?:work order|service request|dispatch request)\b', data.subject,re.I) or re.search(r'^\s*(?:work order|service request)\s*(?:number|no\.?|#|:)\s*[#:]?\s*[A-Z0-9-]*\d', extracted,re.I|re.M)):
        kind='Service request'
    elif re.search(r'\b(invoice|bill)\b',content,re.I) and (data.lane=='Accounting' or supplier_evidence(content)) and not re.search(r'\b(remittance|paid|payment status)\b',content,re.I):
        kind='Supplier bill'
    elif re.search(r'(?im)^\s*(?:packing slip|shipping confirmation)\s*(?:$|[:#])',extracted) or re.search(r'\b(tracking|shipment|shipped)\b',content,re.I):
        kind='Shipment'
    elif re.search(r'\b(?:order (?:confirmation|acknowledg(?:e)?ment)|confirmed your order)\b',content,re.I):
        kind='Order confirmation'
    elif po_message:
        kind='Customer purchase order'
    elif documents_requested:
        service_also=re.search(r'\b(?:send|schedule|dispatch) (?:out )?(?:a |the |your )?(?:service )?(?:tech(?:nician)?|crew)|\b(?:please|could you) (?:repair|fix)\b',current,re.I)
        kind='Service request' if service_also else 'Document request'
    elif data.lane=='Accounting' or re.search(r'\b(payment|remittance)\b',content,re.I):
        kind='Payment inquiry'
    elif re.search(r'\b(quote|estimate|proposal|pricing)\b',content,re.I):
        kind='Estimate request'
    elif re.search(r'\b(repair|(?:please |can you |could you )fix|work order|dispatch|need help|service request|service call|send (?:someone|a tech(?:nician)?)|schedule (?:a |the )?(?:visit|service)|parts on order|waiting (?:on|for) parts|broken|stuck|won.t (?:open|close))\b',content,re.I):
        kind='Service request'
    else:
        kind='Question'
    priority=intake_reading.triage(data.subject+'\n'+current+'\n'+extracted) if kind in ('Service request','Service concern','Question','Schedule inquiry','Job status inquiry') else {}
    if kind=='Question' and priority.get('level') in ('Immediate review','Priority callback'):
        kind='Service request'
    from app.services.pds_estimate_replies import reference, requested_billing_po
    number,approved=reference(data.subject,data.body)
    is_reply=bool(re.match(r'(?i)^\s*(?:(?:fw|fwd)\s*:\s*)*re\s*:',data.subject))
    if not (billing_concern or material_pricing or shipment_notice or followup or paid_notice or invoice_copy) and kind not in ('Expense receipt','Document request','Will-call pickup','Service concern','Spam','Invoice receipt confirmation','Schedule inquiry','Job status inquiry','Large-scale bid','Signed agreement','Work order correspondence') and not wants_payment and not (link_po and kind=='Customer purchase order'):
        # A question about shipping or an invoice line stays with the numbered
        # document even when the quoted outgoing text mentions other paperwork.
        question=bool('?' in clean or re.search(r'\b(?:question|clarify|could you|can you|what|which|why)\b',clean,re.I))
        if is_reply and re.search(r'\bestimate\b|\bRE\d{5,}\b',data.subject,re.I):
            kind='Estimate approval' if approved else 'Estimate correspondence'
        elif is_reply and (re.search(r'\bJS\d{5,}\b',data.subject,re.I) or
                           (kind!='Supplier bill' and re.search(r'\binvoice\b',data.subject,re.I))):
            kind='Invoice correspondence'
        elif is_reply and re.search(po_title,data.subject,re.I) and (question or kind not in ('Shipment','Order confirmation','Supplier bill')):
            kind='Purchase order correspondence'
        elif approved and number and not po_message:
            kind='Estimate approval'
    from app.services.statement_review import portal
    statement_title=re.sub(r'[_-]+',' ',data.subject+' '+' '.join(files))
    activity_export = any(str(f).lower().endswith(('.xlsx','.csv','.tsv','.ods')) for f in files) and bool(
        re.search(r'appears on your statement as|card member.{0,100}account #|'
                  r'^(?=[^\r\n]*\bdate\b)(?=[^\r\n]*\b(?:description|merchant)\b)(?=[^\r\n]*\bdebit\b)(?=[^\r\n]*\bcredit\b)',extracted,re.I|re.M))
    statement_notice = bool(re.search(r'\bmonthly statement notification\b',data.subject,re.I)
                            and re.search(r'\byour monthly statement\b.{0,200}\b(?:is|is now) available\b',' '.join(newest.split()),re.I))
    if statement_notice or activity_export or portal(source.get('original_sender') or data.sender,data.subject,clean) or (files and re.search(r'\b(?:(?:credit )?card|bank|auto loan|monthly|billing|account|honda|amex|american express) statement\b',statement_title,re.I)):
        kind='Financial statement'
    if not followup and (intake_evidence.signed_copy(data.subject,data.body,data.sender) or intake_evidence.returned_customer_po(data.subject,data.body,data.sender,files)):
        kind='Customer purchase order'
    if kind not in ('Spam','Financial statement') and reading.REMINDER_REPLY.match(data.subject):
        kind='Invoice correspondence'
    from app.services import pds_po_evidence as evidence
    if not link_po or not reading.portal_po(data.subject,current):
        kind=evidence.classify(kind,data.subject,current+'\n'+extracted)
    pickup_pending=kind in ('Shipment','Order confirmation') and pds_shipment_inbox.will_call_method(content)
    if pickup_pending:
        kind='Will-call pickup'
    review=None
    # A direct request for future billing changes can arrive on an unrelated job thread.
    from app.services.customer_request_parse import parse as billing_change, forwarded as forwarded_change
    if (not files and not extracted and not source.get('mail_signal') and kind in (
            'Estimate request', 'Estimate correspondence', 'Service request', 'Work order correspondence',
            'Purchase order correspondence', 'Supplier bill', 'Question', 'Payment inquiry')
            and (change := (forwarded_change(data.subject,data.body,data.sender) if source else billing_change(data.subject, data.body)))):
        kind = 'Invoice correspondence' if change['field'] == 'invoice_email' else 'Payment inquiry'
    from app.services import document_requests
    if (kind not in ('Spam','Financial statement','Expense receipt','Shipment','Order confirmation','Invoice receipt confirmation')
            and not source.get('mail_signal') and (correction:=document_requests.intent(data.subject,data.body,data.sender))):
        kind='Estimate correspondence' if correction['kind']=='estimate' else 'Invoice correspondence'
    if kind in pds_billing_replies.REVIEWABLE:
        review = pds_billing_replies.assess(data.subject,data.body,data.sender)
        kind = pds_billing_replies.category(kind,data.subject,review) or kind
    from app.services.inbox_signals import signal
    notice=signal(data.subject,current,extracted)
    if notice and kind in ('Question','Expense receipt','Supplier bill','Invoice correspondence','Document request','Payment inquiry','Spam'):
        kind='Spam' if notice=='promotion' else 'Invoice correspondence'
        source['mail_signal']=notice
    if not source.get('mail_signal'):
        from app.services.pds_estimate_intent import refine
        kind=refine(kind,data.subject,current)
    suggested_work = ''
    if kind=='Estimate request':
        suggested_work='Sales lead'
    elif kind=='Service request':
        if re.search(r'\b(?:parts on order|waiting (?:on|for) parts|parts (?:are |were )?(?:ordered|backordered))\b', content, re.I):
            suggested_work='Parts on Order'
        elif re.search(r'\b(?:schedule|appointment|book a visit)\b', content, re.I):
            suggested_work='Schedule'
        else:
            suggested_work='Dispatch'
    name,email=reading.mailbox(source.get('original_sender','') if source else data.sender)
    site=first(r'^(?:job\s*site(?: address)?|service (?:address|location)|site address|location address|service site)\s*:\s*([^\r\n]+)',content)
    work=first(r'^(?:requested work|scope(?: of work)?|problem description|service requested|work requested|work description|issue description|description of work)\s*:\s*([^\r\n]+)',content)
    phone=first(r'^(?:site phone|contact phone|phone)\s*:\s*([+()\d][\d(). x+-]{6,25})',content)
    person=first(r'^(?:site contact(?: name)?|contact name|on-site contact(?: name)?)\s*:\s*([^\r\n]+)',content)
    if site_reply and kind=='Schedule inquiry':
        person=person or name
        phone=phone or first(r'\b(?:reach me at|call me at|cell:?)\s*(\(?\d{3}\)?[ .-]\d{3}[ .-]\d{4})',newest)
        work=email_request_text(re.sub(r'(?im)^\s*thank you[.!]?\s*$', '',newest)) or newest.strip()
    signature=signature_contact(original)
    office_author=email_domain_is_office(source.get('original_sender',data.sender))
    if office_author and kind in ('Service request','Estimate request','Customer purchase order'):
        # A forwarded dispatch can include the office sender's own signature.
        signature={}
        name=''
        email=''
    if not site and kind!='Customer purchase order':
        site=first(r'\b(?:at|located at)\s+(\d{1,7}\s+(?:[\w.-]+[ \t]+){0,7}(?:avenue of [\w-]+|street|st|avenue|ave|road|rd|boulevard|blvd|way|drive|dr|lane|ln|court|ct)\b(?:[ ,]+(?:suite|ste|unit|#)\s*#?\s*[\w-]+)?)',clean)
    if kind=='Schedule inquiry' and not site:
        street_no=re.search(r'\b(\d{3,6})\s+[a-z]',data.subject,re.I)
        if street_no:
            m=re.search(r'\b'+street_no[1]+r'\s+(?:[a-z][\w.-]+\s+){0,4}(?:road|ridge|street|lane|avenue|boulevard|drive|way|court)\b',original,re.I)
            if m:site=' '.join(m[0].split())
    carrier=first(r'\b(UPS|FedEx|USPS|DHL)\b',content)
    reference=first(r'\b(?:work order|WO)\s*(?:number|no\.?|#|:)\s*[:#]?\s*([\w-]*\d[\w-]*)',content)
    if not reference:
        reference=first(r'\b(WO[-–][A-Z0-9-]*\d[A-Z0-9-]*)\b',content)
    if kind=='Service request' and not reference:
        reference=first(r'\bservice request\s*(?:number|no\.?|#|:)\s*([A-Z0-9-]*\d[A-Z0-9-]*)',content)
    shipment_tracking=''
    if kind=='Shipment':
        parcel=evidence.FEDEX_URL.search(content)
        shipment_tracking=parcel[1] if parcel else ''
    reference_text=' '.join((data.subject,email_request_text(cover),clean,extracted,*files))
    portal=reading.portal_po(data.subject,clean)
    property_name=first(r'^property\s*:\s*([^\r\n]+)',clean) if portal else ''
    reply_address=reading.purchasing_contact(original) if portal else email or signature.get('email','')
    if schedule_followup:
        work=prior_message[:600]
    if office_message or internal_update:
        # The latest author is staff. The customer contact is the external recipient of that note.
        recipients=reading.addresses(pds_mail_threads.forwarded_headers(original).get('to','').replace(';',','))
        external=[addr for addr in recipients if not email_domain_is_office(addr)]
        reply_address=external[0] if len(external)==1 else ''
    fallback_address='' if office_message or kind in ('Order confirmation','Shipment','Will-call pickup','Customer purchase order','Large-scale bid','Signed agreement','Job status inquiry') else first(r'\b(\d{1,7}\s+(?:[\w.-]+\s+){1,6}(?:st(?:reet)?|ave(?:nue)?|rd|road|way|blvd|drive|dr|lane|ln|ct)\b)',content)
    if bill_notice or onboarding or (review and review['bill_to']):fallback_address=''
    packet = work_order_fields(data.subject, extracted) if kind in ('Service request','Estimate request') else {}
    if kind=='Large-scale bid':
        lines=[re.sub(r'https?://\S+','',line).strip() for line in (extracted+'\n'+current).splitlines()]
        scope_lines=[line for line in lines if re.search(r'\b(?:division 0?8|doors?|frames?|hardware|openings|auditorium entry|addenda|addendum|bid due|bids due|bids are due|quotes due|deadline|closing date|rfi requests|after hours|phased mobilizations)\b',line,re.I)]
        work='\n'.join(dict.fromkeys(scope_lines))[:3000] or 'Review the project documents for the door and hardware scope.'
    if onboarding.get('visit_scope'):
        work=onboarding['visit_scope']
    elif kind=='Document request' and onboarding:
        work='Requested paperwork · '+', '.join(onboarding['items'])
    estimate_review=('supplier_reprice' if material_pricing and kind=='Estimate correspondence' else
                     'after_service' if mixed_service and kind=='Service request' else
                     'site_visit' if (visit_for_quote or asks_for_assessment or onboarding.get('site_visit')) and kind=='Estimate request' else '')
    vendor_order=first(r'\border\s*#\s*([A-Z0-9-]*\d[A-Z0-9-]*)',data.subject) if kind in ('Shipment','Order confirmation','Will-call pickup') else ''
    if pickup_pending:
        vendor_order=first(r'\bsales order (?:number|no\.?|#)\s*[:#]?\s*([\w-]*\d[\w-]*)',content) or vendor_order
        carrier='Will call'
    if kind=='Order confirmation' and not vendor_order:
        vendor_order=first(r'\b(?:your order|order confirmation)\s*(?:number|no\.|#)?\s+([A-Z0-9-]*\d[A-Z0-9-]*)\b',data.subject)
        vendor_order=vendor_order or first(r'\byour order\s*(?:number|no\.|#)\s*([A-Z0-9-]*\d[A-Z0-9-]*)\b',current)
    supplier_po=''
    if kind in ('Shipment','Order confirmation','Will-call pickup'):
        references=evidence.tokens(content)
        if len(references)==1:
            supplier_po=next(iter(references))
            if re.search(r'(?i)\bPO-'+re.escape(supplier_po)+r'\b',content):
                supplier_po='PO-'+supplier_po
        sales=evidence.vendor_orders(content)
        if len(sales)==1:
            vendor_order=next(iter(sales))
        elif sales or vendor_order.upper().startswith('PO-') or vendor_order in references:
            vendor_order=''
        if kind=='Shipment' and not shipment_tracking:
            shipment_tracking=evidence.tracking_code(content)
    if followup and kind == followup:
        # Keep quoted work orders available in the original, never as a new ticket scope.
        source['inbox_followup'] = True
        work = email_request_text(newest) or newest.strip() or data.subject
    return dict(**source,vendor_onboarding=onboarding,expense_review=receipt if kind=='Expense receipt' else {},
                triage=priority if kind in ('Service request','Service concern','Question','Schedule inquiry','Job status inquiry') else {},
                bid_facts=intake_reading.bid_facts(bid_text) if kind=='Large-scale bid' else {},requested_documents=documents_requested,estimate_review=estimate_review,vendor_order_number=vendor_order,job_reference=reading.job_reference(reference_text),work_order_reference=reference,carrier=carrier,phone=phone or signature.get('phone',''),site_contact=person or signature.get('person',''),kind=kind,suggested_work=suggested_work,customer=onboarding.get('account') or first(r'^(?:customer(?: name)?|company|supplier|client(?: name)?|location name)\s*:\s*([^\r\n]+)',content) or property_name or signature.get('company') or name,address=packet.get('address') or site or fallback_address,
                contact=reply_address,scope=(packet.get('scope') or work or clean or extracted or data.subject)[:4000],owner='',note='',
                acceptance=not followup and bool(re.search(r'(?:must|required to|please)\s+accept|accept (?:this |the )?work order',content,re.I)),
                po_number=requested_billing_po(data.body) if kind=='Estimate approval' else supplier_po or (
                    first(r'\b(?:P\.?O\.?|purchase order)\s*(?:number|no\.?|#|:)\s*[:#]?\s*([\w-]*\d[\w-]*)',content) or first(r'\b(PO-?\d+)\b',content) or first(r'\b(?:PO|purchase order)\s+(\d[\w-]*)',content)),
                bill_number=first(r'\b(?:bill|invoice)\s*(?:number|no\.?|#|:)\s*[:#]?\s*([\w-]*\d[\w-]*)',content) or first(r'\b(?:bill|invoice)\s+(\d[\w-]*)',content),
                due_date=first(r'\bdue(?:\s+date)?\s*[:#]?\s*(\d{4}-\d\d-\d\d|\d{1,2}/\d{1,2}/\d{2,4})',content),
                amount=first(r'\b(?:invoice total|total due|balance due|grand total)\s*:?\s*\$?\s*([\d,]+\.\d\d)\b',content).replace(',',''),
                **({'pickup_pending':True} if pickup_pending else {}),
                tracking='' if pickup_pending else shipment_tracking or first(r'\b(1Z[A-Z0-9]{16})\b',content) or first(r'\btracking\s*(?:number|no\.?|#|:)?\s*[:#]?\s*([\w-]*\d[\w-]{5,})',content))


def read_attachment(name,raw,warnings,depth=0):
    """Return readable text and the original headers for an attached email."""
    from app.services import dispatch_files
    suffix=Path(name).suffix.lower()
    if dispatch_files.file_kind(name,'',raw)=='.pdf':
        try:
            from pypdf import PdfReader
            pages=PdfReader(BytesIO(raw)).pages
            clipped=len(pages)>20
            def page_text(page):
                nonlocal clipped
                # Forms often draw the labels before all values. Preserve their visual order.
                try:
                    layout = page.extract_text(extraction_mode='layout') or ''
                except (ValueError, TypeError, KeyError):
                    layout = ''
                value=layout if layout.strip() else page.extract_text() or ''
                if len(value)>18000:
                    clipped=True
                return value[:18000]
            text='\n'.join(page_text(page) for page in pages[:20])
            if clipped or not text.strip():
                warnings.append('Review the original PDF for additional work order details: '+name)
            return text,''
        except Exception:
            warnings.append('Review the original PDF: '+name)
    elif suffix in {'.eml','.msg'}:
        from app.services.outlook_intake import message_text
        try:
            envelope=None
            if suffix=='.eml' and depth==0:
                from email import policy
                from email.parser import BytesParser
                envelope=BytesParser(policy=policy.default).parsebytes(raw)
            try:
                message=message_text(raw,suffix)
            except HTTPException:
                if envelope is None or not envelope.is_multipart():
                    raise
                message='\n'.join(f'{key}: {envelope[key]}' for key in ('From','To','Cc','Subject') if envelope[key])
            parts=[email_request_text(message)]
            if envelope is not None:
                remaining=LIMIT
                for index,part in enumerate(envelope.iter_attachments()):
                    if index>=8:
                        warnings.append('Additional attachments are available in '+name)
                        break
                    filename=part.get_filename()
                    body=part.get_payload(decode=True)
                    if not filename or not body or len(body)>remaining:
                        continue
                    remaining-=len(body)
                    text,_=read_attachment(filename,body,warnings,depth+1)
                    if text:
                        parts.append(text)
            return '\n'.join(parts)[:48000],message
        except (HTTPException,ValueError,LookupError,TypeError,RecursionError):
            warnings.append('Review the original message: '+name)
    elif suffix in dispatch_files.TEXT | dispatch_files.OFFICE:
        try:
            text=dispatch_files.office_text(raw,suffix)[:24000]
            if suffix in {'.csv','.tsv','.xlsx','.ods'}:
                text=dispatch_files.intake_table(text,suffix)
            return text,''
        except (HTTPException,ValueError,OSError):
            warnings.append('Review the original attachment: '+name)
    elif photo_type(raw):
        warnings.append('Photo attached. Open the image to review its details: '+name)
    else:
        warnings.append('File saved for review. Open the original attachment: '+name)
    return '',''


@lru_cache(maxsize=128)
def legacy_shipment_reading(database_path,ident,version):
    # Source files are immutable. Cache only the suggested type and references.
    with closing(sqlite3.connect(database_path.resolve().as_uri()+'?mode=ro',uri=True)) as db:
        raw=db.execute('SELECT data FROM cases WHERE id=?',(ident,)).fetchone()
        if not raw:
            return {}
        row=json.loads(raw[0])
        if row['version']!=version:
            return {}
        texts=[]
        for name,body in db.execute('SELECT name,content FROM files WHERE case_id=?',(ident,)):
            texts.append(read_attachment(name,body,[])[0])
    data=Input(subject=row['subject'],sender=row['sender'],body=row['body'])
    result=classify(data,'\n'.join(texts),[f['name'] for f in row['files']])
    if result['kind']=='Customer purchase order':
        return {'suggested_kind':result['kind'],'job_reference':result['job_reference'],'po_number':result['po_number']}
    return {}


REVIEW_STEPS = {
    "Financial statement":"Open the statement and review its charges in Accounting",
    "Expense receipt":"Verify the payment and file the receipt in Accounting",
    "Service request": "Review dispatch intake", "Estimate request": "Review estimate draft",
    "Signed agreement": "Review executed agreement and audit record", "Work order correspondence": "Review the requested work order change", "Job status inquiry": "Check the ticket and reply", "Large-scale bid": "Review bid scope and deadline",
    "Document request": "Review the requested documents and draft a reply", "Question": "Review the question and draft a reply", "Schedule inquiry": "Check the visit and reply",
    "Estimate correspondence": "Review the estimate and reply", "Invoice correspondence": "Review the invoice and reply",
    "Purchase order correspondence": "Review the PO and reply", "Estimate approval": "Review the estimate approval",
    "Invoice receipt confirmation": "File the receipt confirmation", "Customer purchase order": "Match the PO to a job",
    "Supplier bill": "Review bill and PO", "Payment inquiry": "Review the payment inquiry",
    "Will-call pickup": "Match the pickup notice to its PO", "Service concern": "Review the service concern and related ticket",
    "Shipment": "Review shipment and PO", "Order confirmation": "Review order and PO",
}


def read_supplier_bill(fields,content,text,warnings):
    _,original,_=reading.forward(content.subject,content.body,content.sender)
    evidence,conflicts=pds_bill_reading.fields('\n'.join([content.subject,email_request_text(original or content.body),*text]))
    fields.update(evidence,bill_read_version=1,bill_conflicts=conflicts)
    for key in conflicts:
        fields[key]=''
        note='Multiple values for '+key.replace('_',' ')+'. Review the original bill.'
        if note not in warnings:warnings.append(note)


def prepare_estimate(row):
    from app.routers.documents import generate_description_from_data, proposal_from_intake
    scope = proposal_from_intake(row.get("scope") or "")
    from app.services import pds_proposal_scope as wording
    proposal = generate_description_from_data({"doc_type":"estimate","door_location":wording.heading(scope),"completion_forms":[{"recommendations":scope}]}) if scope else ""
    plan = wording.service_plan(scope)
    if plan:proposal = wording.proposal(plan)
    question = ""
    if not re.search(r"\b(?:replace|install|repair|adjust|inspect|furnish|provide|remove|supply|service|rekey|align|retrofit)\b",scope,re.I):
        question = "What work should PDS include in this estimate?"
    elif re.search(r"\b(?:new hardware|new parts|replacement hardware|replacement parts)\b",scope,re.I) and not re.search(r"\b(?:supplied by|will supply|customer.supplied|owner.furnished)\b",scope,re.I):
        question = "Which hardware and quantities should PDS include?"
    return {"proposal":proposal, "trip_qty":1, "fuel_qty":1, "scope_question":question, "reading_version":3, "labor_hours":plan[2] if plan else None}


def prepared_step(row):
    if row.get("routing_pending") or row.get("state")!="Review":
        return ""
    if row.get('estimate_review')=='site_visit' and row['kind']=='Estimate request':
        return 'Review the requested estimating visit'
    if row.get('estimate_review')=='supplier_reprice' and row['kind']=='Estimate correspondence':
        return 'Check supplier pricing and the customer’s approval conditions'
    if row.get('estimate_review')=='after_service' and row['kind']=='Service request':
        return 'Review the service visit and collect details for the follow-up estimate'
    if row.get("kind")=="Estimate request" and not row.get("prepared_estimate",{}).get("proposal"):
        return "Review estimate scope"
    return REVIEW_STEPS.get(row.get("kind"),"")


def read_case(req,row):
    view=reading.case_view(row)
    if row.get('mail_trust')=='office' and row.get('forwarded_by') and not row.get('original_sender') and row.get('kind')!='Spam':
        view['allow_office_example']=True
    if row.get("vendor_onboarding"):
        from app.routers import pds_calendar_tasks as tasks
        cache=getattr(req.state,"onboarding_tasks",None)
        if cache is None:
            cache=tasks.read(tasks.path_for(req))
            req.state.onboarding_tasks=cache
        task_id=str(uuid5(NAMESPACE_URL,'pds:vendor-review:'+row['id']))
        task=cache.get(task_id,{})
        view['vendor_reminder']={'id':task_id,'task':task if not task.get('deleted') else {},'deleted':bool(task.get('deleted'))}
    if row.get("kind") == "Shipment" and row.get("tracking"):
        from app.services.pds_shipment_tracking import notice_date
        view["shipment_eta"] = notice_date(row)
    from app.services.statement_review import portal
    source, original, _ = reading.forward(row['subject'],row.get('body',''),row.get('sender',''))
    view['statement_portal']=portal(source.get('original_sender') or row.get('sender',''),row['subject'],original or row.get('body',''))
    if row.get('kind')=='Large-scale bid':
        from app.routers.data import _parts_path, _read_parts_catalog
        models=getattr(req.state,'bid_catalog_models',None)
        if models is None:
            try:
                parts=_read_parts_catalog(_parts_path(req))["items"]
            except HTTPException as exc:
                if exc.status_code!=503:raise
                parts=[]
            models={str(p.get('part_number') or '').strip().casefold() for p in parts
                    if not p.get('catalog_archived') and (p.get('item_type') or 'part')=='part'}
            req.state.bid_catalog_models=models
        scope=' '.join([row.get('scope') or '',*(row.get('bid_facts') or {}).values()])
        references=[word for word in re.findall(r'[A-Za-z0-9]+(?:[./-][A-Za-z0-9]+)*',scope)
                    if re.search(r'[A-Za-z]',word) and re.search(r'\d',word) and word.casefold() in models]
        if references:
            view['bid_facts']={**(view.get('bid_facts') or {}),'Catalog models to review':', '.join(dict.fromkeys(word.upper() for word in references))}
    decision=view.get('work_order_review') or pds_work_order_review.inspect(row['subject'],row.get('body',''),row.get('files',[]),row.get('portal_anchors',[]))
    if decision and row.get('inbox_followup'):
        decision={**decision,'acceptance_required':False,'links':{}}
    if decision:
        if view.get('work_order_review') and ((decision.get('site') and not decision.get('address')) or
                                                (decision.get('acceptance_required') and not decision.get('links'))):
            fresh=pds_work_order_review.inspect(row['subject'],row.get('body',''),row.get('files',[]),row.get('portal_anchors',[]))
            if fresh.get('address'):decision={**decision,'address':fresh['address']}
            if fresh.get('links') and not decision.get('links'):decision={**decision,'links':fresh['links'],'portal_name':fresh.get('portal_name','')}
        if not view.get('work_order_reference'):
            view['work_order_reference']=first(r'\b(WO[-–][A-Z0-9-]*\d[A-Z0-9-]*)\b',row.get('subject',''))
        view['work_order_review']=decision
        if not row.get('history'):
            if decision.get('reported_status'):view['acceptance']=False
            elif decision.get('acceptance_required'):view['acceptance']=True
        if row.get('routing_pending') and not row.get('history'):
            if decision.get('address'):view['address']=decision['address']
            if decision.get('scope') and row['kind'] in ('Service request','Customer purchase order'):
                view['scope']=decision['scope']
                view['request_excerpt']=decision['scope'][:170]
            if decision.get('account') or decision.get('customer'):view['customer']=decision.get('account') or decision['customer']
    if row.get('kind')=='Service request' or (decision and (decision.get('nte') or decision.get('nte_conflict') or decision.get('scope'))):
        rates=getattr(req.state,'moses_visit_rates',None)
        if rates is None:
            from app.services.pricing_store import DEFAULTS
            pricing=getattr(req.app.state,'pricing_store',None)
            rates=pricing.load() if pricing else DEFAULTS
            req.state.moses_visit_rates=rates
        order=decision or {}
        scope=' '.join((row['subject'],order.get('scope') or view.get('scope','')))
        view['visit_review']=pds_work_order_review.visit_review(order,scope,rates)
    if 'requested_documents' not in view and re.search(r'\b(?:W[ -]?9s?|COIs?|certificates? of insurance|insurance certificates?)\b',row['subject']+'\n'+row.get('body',''),re.I):
        _,original,_=reading.forward(row['subject'],row.get('body',''),row['sender'])
        view['requested_documents']=reading.requested_documents(row['subject'],email_request_text(original or row.get('body','')))
    if view.get('forwarded_by'):
        staff=getattr(req.app.state,'users_store',None)
        if staff:
            addresses=getattr(req.state,'moses_office_addresses',None)
            if addresses is None:
                addresses={str(u.get('email') or '').strip().casefold() for u in staff.list_users()
                           if u.get('active') and u.get('role') in ('office','office_admin') and u.get('email')}
                req.state.moses_office_addresses=addresses
            view['office_forward']=reading.mailbox(view['forwarded_by'])[1].casefold() in addresses
    if (not row.get('intake_read_version') and row.get('kind')=='Shipment' and row.get('files')
        and row.get('routing_pending') and row.get('state')=='Review' and not row.get('history')):
        path=Path(req.app.state.data_dir)/'moses_intake.sqlite3'
        evidence=legacy_shipment_reading(path,row['id'],row['version'])
        for key,value in evidence.items():
            if value and not view.get(key):
                view[key]=value
    if view.get('kind')=='Estimate request' and not view.get('routing_pending') and view['state']=='Review' and (view.get('prepared_estimate') or {}).get('reading_version') != 3:
        view['prepared_estimate']=prepare_estimate(view)
    if view.get('office_priority'):
        evidence=(view.get('triage') or {}).get('reason')
        view['triage']={'level':view['office_priority'],'reason':'Reviewed by office'+(' · '+evidence if evidence else '')}
    if (intake_evidence.signed_copy(row['subject'],row.get('body',''),row['sender'])
            and email_domain_is_office(view.get('contact','')) and not row.get('intake_reviewed')):
        view['contact']=''
    if view.get('channel')=='Phone':
        view['request_excerpt']=(view.get('scope') or '')[:170]
    view['next_step']=('Review the linked job and follow up with the caller' if view.get('phone_job_created') and view['state']=='Review' else prepared_step(view))
    if view.get('state') == 'Review':
        action = inbox_reply_action(row)
        if action:
            view['reply_action'] = action
            view['next_step'] = action
        if view.get('kind') in pds_billing_replies.REVIEWABLE and view.get('channel','Email')=='Email':
            billing=pds_billing_replies.assess(row['subject'],row.get('body',''),row.get('sender',''))
            if billing:
                view.update(billing_review=billing,next_step=billing['summary'])
        if view.get('kind') in ('Shipment','Order confirmation','Will-call pickup') and not view.get('order_id'):
            pds_shipment_inbox.describe(req,view)
        context,_=pds_reply_drafts.contextual(view,req)
        context = pds_customer_answers.cue(view) or context
        if context:view['contextual_reply']=context
    return view


def refine_work_intake(db,row,req=None):
    """Apply source-backed corrections before the office sees the new inquiry."""
    order=row.get('work_order_review') or {}
    subject,body=row['subject'],row.get('body','')
    if pds_billing_replies.route(row):
        return True
    if row.get('kind')=='Invoice correspondence' and reading.REMINDER_REPLY.match(subject):
        return False
    if row.get('inbox_followup') or row.get('kind')=='Work order correspondence':
        return False
    if intake_evidence.provider_dispatch(subject,body,order):
        row.update(kind='Service request',suggested_work='Dispatch',lane='Reception',routing_pending=False,
                   customer=order.get('account') or row.get('customer',''),scope=intake_evidence.dispatch_scope(body,order))
        if order.get('address'):row['address']=order['address']
        _,original,_=reading.forward(subject,body,row.get('sender',''))
        text='\n'.join([original or body,*[f.get('excerpt','') for f in row.get('files',[])]])
        row['site_contact']=pds_work_order_review.value(text,'site contact(?: name)?|on[- ]site contact(?: name)?')
        row['phone']=pds_work_order_review.value(text,'site phone|site contact phone|contact phone')

        # Keep the cap and service instructions visible on the created ticket.
        facts=[(label,order.get(key)) for label,key in (('Service location','site'),('Priority','priority'),('NTE','nte'),('Site instructions','instructions'))]
        row['note']='\n'.join(f'{label}: {value}' for label,value in facts if value)
        return True
    if row.get('kind')=='Estimate approval' and not email_domain_is_office(row.get('original_sender') or row.get('sender','')):
        row.update(lane='Estimates',routing_pending=False)
        return True
    signed=intake_evidence.signed_copy(subject,body,row.get('sender',''))
    if row.get('kind')!='Customer purchase order' and not signed:return False
    if not row.get('po_number'):return False
    if signed:
        address,scope=intake_evidence.topic_fields(subject)
        row.update(customer='',contact='',site_contact='',phone='',scope=scope,address=address)
        key=row.get('thread_key')
        siblings=db.execute("SELECT data FROM cases WHERE json_extract(data,'$.thread_key')=? AND id!=? ORDER BY rowid DESC",(key,row['id']))
        for raw, in siblings:
            previous=json.loads(raw)
            author=previous.get('original_sender') or previous['sender']
            if (previous.get('po_number')!=row['po_number'] or not reading.mailbox(author)[1] or email_domain_is_office(author)
                    or previous.get('state') in ('Trash','Denied')):continue
            row['contact']=reading.mailbox(author)[1]
            if not row['customer']:
                row['customer']=first(r'^(?:customer(?: name)?|billing customer|issued by|company)\s*:\s*([^\r\n]+)',previous.get('body','')) or (previous.get('work_order_review') or {}).get('account','')
            if not row['address']:row['address']=previous.get('address','')
            break
        if req is not None:
            crm=getattr(req.app.state,'crm_store',None)
            if crm and row['contact'] and not row['customer']:
                ids={c.get('customer_id') for c in crm.list_contacts() if c.get('customer_id') and (c.get('email') or '').casefold()==row['contact'].casefold()}
                if len(ids)==1:
                    row['customer']=next((company.get('company_name','') for company in crm.list_customers() if company.get('id') in ids),'')
            calendar=getattr(req.app.state,'calendar_store',None)
            address_key=lambda s: re.sub(r'[^a-z0-9 ]','',s.casefold()).strip()
            if calendar and address and not row['customer']:
                names={j['customer'].strip() for j in calendar.list_jobs() if (j.get('platform') or 'pds')=='pds'
                       and j.get('customer') and address_key(j.get('address') or '').split(' ')[:len(address_key(address).split())]==address_key(address).split()}
                if len(names)==1:row['customer']=names.pop()
    elif not (intake_evidence.returned_customer_po(subject,body,row.get('sender',''),[f['name'] for f in row.get('files',[])])
              or reading.customer_po(subject,email_request_text(body),'',' '.join(f.get('excerpt','') for f in row.get('files',[])),[f['name'] for f in row.get('files',[])])):
        return False
    elif not (row.get('address') or intake_evidence.topic_fields(subject)[0] or row.get('work_order_review',{}).get('address')):
        return False
    if not signed:
        topic_address,topic_scope=intake_evidence.topic_fields(subject)
        if topic_address and not row.get('address'):row['address']=topic_address
        if topic_scope and (not row.get('scope') or re.search(r'\b(?:attach(?:ed|ment)|please (?:see|find)|get outlook)\b',row['scope'],re.I)):
            row['scope']=topic_scope
    row.update(kind='Customer purchase order',suggested_work='Dispatch',lane=destination('Customer purchase order'),routing_pending=False)
    return True


def store(req,data,source,files=(),warnings=(),auto_route=False,estimate=None,mail=None):
    case_id=uuid4().hex
    text=[]
    readings=[]
    warnings=list(warnings)
    attachments=[]
    with database(req) as db:
        prior=db.execute('SELECT id FROM cases WHERE source=?',(source,)).fetchone()
        if prior:
            return prior[0]
    # Reading scans can take several seconds. Keep it outside the SQLite writer transaction.
    from app.services.pds_scan_reading import printed_text
    embedded=[]
    scans=0
    filenames=[name.casefold() for name,_ in files]
    logos={name for name in reading.signature_image_names(data.body) if filenames.count(name)==1}
    for name,raw in files:
        notes=[]
        extracted,message=read_attachment(name,raw,notes)
        mime='application/pdf' if raw[:1024].lstrip().startswith(b'%PDF-') else photo_type(raw)
        if name.casefold() in logos and (mime or '').startswith('image/'):
            notes=[]
        elif not extracted.strip() and scans<2 and mime in {'image/jpeg','image/png','image/webp','application/pdf'}:
            scans+=1
            scan=printed_text(raw,mime)
            if scan:
                extracted=scan
                notes=['Verify the scanned text against '+name+'.']
        warnings.extend(notes)
        if extracted:
            text.append(extracted)
        readings.append(extracted.strip()[:1400])
        if message:
            embedded.append(message)
    with database(req) as db:
        db.execute('BEGIN IMMEDIATE')
        prior=db.execute('SELECT id FROM cases WHERE source=?',(source,)).fetchone()
        if prior:
            return prior[0]
        for (name,raw),excerpt in zip(files,readings):
            ident=uuid4().hex
            db.execute('INSERT INTO files VALUES(?,?,?,?)',(ident,case_id,name,raw))
            attachments.append(dict(id=ident,name=name,photo_type=photo_type(raw),excerpt=excerpt))
        content=data
        forwarded,_,_=reading.forward(data.subject,data.body,data.sender)
        if forwarded and not forwarded['original_sender'] and len(embedded)==1:
            content=data.model_copy(update={'body':data.body+'\n-----Forwarded message-----\n'+embedded[0]})
        if auto_route and pds_payment_evidence.example(data.subject,data.body,data.sender):
            # Keep the original for learning without publishing a matching PO or job to other workflows.
            fields=classify(data.model_copy(update={'subject':'Reply example','body':'','sender':''}),'')
            fields.update(forwarded)
            row=dict(id=case_id,intake_read_version=2,**data.model_dump(),**fields,files=attachments,warnings=list(warnings),
                     state='Review',version=1,created=now(),history=[],job_id='',reply_id='')
            row.update(mail or {})
            row.setdefault('channel','Email')
            row.update(thread_key=case_id,reply_example=True,kind='Question',lane='Reception',sender_rule=False,
                       acceptance=False,pickup_pending=False,suggested_work='',routing_pending=False,
                       auto_reason='Reply example only. No reply, job or accounting entry was created.')
            row.pop('auto_intake',None)
            row['history'].append(dict(at=now(),actor='Moses',action='Received reply example'))
            db.execute('INSERT INTO cases VALUES(?,?,?)',(case_id,source,json.dumps(row)))
            return case_id
        fields=classify(content,'\n'.join(text),[name for name,_ in files])
        # An attachment cover note or a bare email subject is not the requested repair.
        if fields['kind'] in ('Service request','Estimate request','Customer purchase order') and not any(t.strip() for t in text):
            body=email_request_text(data.body).strip()
            if not body or re.fullmatch(r'(?:please )?(?:see|find|review) (?:the )?attach(?:ed|ment)(?: (?:work order|request|file|document))?[.! ]*',body,re.I):
                fields['scope']=''
        if estimate:
            fields.update(kind='Question',customer=estimate.get('customer',''),address=estimate.get('address',''),
                          revision_filename=estimate['filename'],revision_number=estimate.get('number',''),scope=data.body)
        if files and not estimate and fields['kind'] in ('Question','Estimate request','Estimate correspondence','Service request'):
            evidence='\n'.join([data.subject,email_request_text(content.body),*text,*[name for name,_ in files]])
            if re.search(r'\b(?:signed|executed|signature certificate|certificate of completion)\b',evidence,re.I) and re.search(r'\b(?:estimate|proposal|quotation|RE\d{5,})\b',evidence,re.I):
                fields.update(kind='Estimate correspondence',suggested_work='',signature_review=True)
        if auto_route:
            proposed = destination(fields['kind'])
            data = data.model_copy(update={'lane': 'Reception' if proposed=='Spam' else proposed})
            fields['routing_pending'] = True
        if fields.get('pickup_pending'):
            fields['routing_pending']=False
            data=data.model_copy(update={'lane':'Parts & shipping'})
        if fields['kind']=='Invoice receipt confirmation' and not auto_route:
            data=data.model_copy(update={'lane':'Invoices'})
            fields['routing_pending']=False
        fields['due_date']=iso_date(fields['due_date'])
        fields['bill_date']=iso_date(first(r'\binvoice date\s*:?\s*([\d/-]+)',data.body+'\n'+'\n'.join(text)))
        if fields['kind']=='Supplier bill':
            read_supplier_bill(fields,content,text,warnings)
        decision=pds_work_order_review.inspect(content.subject,content.body,[{'excerpt':part} for part in text],(mail or {}).get('portal_anchors',[]))
        if decision:
            if fields.get('inbox_followup'):
                decision={**decision,'acceptance_required':False,'links':{}}
            fields['work_order_review']=decision
            if decision.get('reported_status'):fields['acceptance']=False
            elif decision.get('acceptance_required'):fields['acceptance']=True
            if decision.get('address'):fields['address']=decision['address']
            if decision.get('scope') and fields['kind'] in ('Service request','Customer purchase order'):fields['scope']=decision['scope']
            if decision.get('account') or decision.get('customer'):fields['customer']=decision.get('account') or decision['customer']
        fields['sender_rule']=bool(db.execute('SELECT 1 FROM acceptance_rules WHERE sender=?',(parseaddr(data.sender)[1].casefold(),)).fetchone())
        if fields['sender_rule'] and fields['kind'] in ('Service request','Estimate request'):
            fields['acceptance']=True
        row=dict(id=case_id,intake_read_version=2,**data.model_dump(),**fields,files=attachments,warnings=list(warnings),
                 state='Review',version=1,created=now(),history=[],job_id='',reply_id='')
        if content is not data:
            _, original, _ = reading.forward(content.subject,content.body,content.sender)
            row['original_headers'] = pds_mail_threads.forwarded_headers(original)
        row.update(mail or {})
        if row['kind'] in ('Shipment','Order confirmation','Will-call pickup'):
            # The card only shows an excerpt. Check references and instructions
            # on later PDF pages too, before allowing a silent match.
            from app.services import pds_po_evidence as po, pds_supplier_notices as notices
            from app.services.mail_filing_review import stop_requested
            full=po.clean('\n'.join(text))
            shown=po.clean('\n'.join(readings))
            if any(len(part.strip())>1400 for part in text) and (
                    po.tokens(full)!=po.tokens(shown) or po.vendor_orders(full)!=po.vendor_orders(shown)
                    or po.codes(full)!=po.codes(shown) or set(po.VENDOR.findall(full))!=set(po.VENDOR.findall(shown))
                    or po.UNSAFE.search(full) or notices.HOLD.search(full) or stop_requested(full)
                    or any(po.LIST.match(full,m.end()) for m in po.REFERENCE.finditer(full))
                    or po.PACKING_EXCEPTION.search(full)):
                row['warnings'].append('Review the full supplier attachment before linking this PO.')
        row.setdefault('channel','Email')
        row['thread_key']=pds_mail_threads.assign(db,row)
        row=reading.reminder_case(row)
        refine_work_intake(db,row,req)
        from app.services import document_requests
        if (not estimate and row.get('channel')=='Email' and not row.get('mail_signal')
                and row.get('kind') in ('Invoice correspondence','Payment inquiry','Estimate correspondence','Question',
                                        'Estimate approval','Estimate request','Service request','Job status inquiry')
                and (request_info:=document_requests.intent(data.subject,data.body,data.sender))):
            label='Estimate correspondence' if request_info['kind']=='estimate' else 'Invoice correspondence'
            row.update(kind=label,lane=destination(label),document_change=True,suggested_work='',acceptance=False,
                       next_step='Review requested '+request_info['kind']+' changes')

        # A signed-in office admin may supply an original directly. This authenticates
        # the intake, never the typed From line, an approval or a change to a customer.
        if (row.get('entered_by') and not row.get('mail_signal') and not row.get('document_change')
                and row['kind'] in ('Shipment','Order confirmation','Will-call pickup','Supplier bill',
                                    'Expense receipt','Financial statement','Payment inquiry')):
            row['mail_trust']='office'
        if row.get('mail_trust') and not row.get('pickup_pending') and (row['kind'] in ('Shipment','Order confirmation','Will-call pickup','Supplier bill') or
                row['mail_trust']=='office' and row['kind'] in ('Expense receipt','Financial statement')):
            row.update(auto_intake='pending',evidence_only=True)
        if auto_route and not row.get('mail_signal') and not row.get('document_change'):
            pds_payment_evidence.route(row,'\n'.join(text))
        if row['kind'] in ('Service request','Customer purchase order'):
            from app.services.pds_dispatch_scope import concise_scope
            row['scope']=concise_scope(row.get('scope',''))
        row['directory_links']=intake_reading.directory_links(intake_reading.directory_index(req),row)
        row.setdefault('routing_pending',False)
        if auto_route and not row.get('document_change'):
            pds_ready_work.prepare(req,row)
        if not row['routing_pending'] and row['kind']=='Estimate request':
            row['prepared_estimate']=prepare_estimate(row)
        db.execute('INSERT INTO cases VALUES(?,?,?)',(case_id,source,json.dumps(row)))
    return case_id


class PlainHTML(HTMLParser):
    """Read visible mail without turning styles, scripts or preheaders into intake facts."""
    blocks = {'div','p','tr','td','th','li','section','article','header','footer','blockquote',
              'h1','h2','h3','h4','h5','h6','table','ul','ol','pre','address'}
    void = {'area','base','br','col','embed','hr','img','input','link','meta','param','source','track','wbr'}

    def __init__(self):
        super().__init__()
        self.parts=[]
        self.links=[]
        self.anchors=[]
        self.anchor=None
        self.hidden=[]

    def boundary(self):
        if self.parts and not self.parts[-1].endswith('\n'):
            self.parts.append('\n')

    def handle_starttag(self,tag,attrs):
        values=dict(attrs)
        if tag == 'body' and 'head' in self.hidden:
            self.hidden.clear()
        if (self.hidden or tag in {'head','title','style','script','template','noscript'}
                or 'hidden' in values or re.search(
                    r'(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*hidden|mso-hide\s*:\s*all)\b',
                    values.get('style') or '',re.I)):
            if tag not in self.void:
                self.hidden.append(tag)
            return
        if tag=='a':
            href=values.get('href') or ''
            self.anchor=(href,[]) if pds_work_order_review.portal(href) else None
            if re.match(r'^https?://[^\s<>]+$',href,re.I) and href not in self.links and len(self.links)<30:
                self.links.append(href)
        if tag=='br':
            self.parts.append('\n')
        elif tag in self.blocks:
            self.boundary()
            if tag=='blockquote' or {'gmail_quote','yahoo_quoted'}.intersection((values.get('class') or '').split()):
                # Keep the quoted email visible, but never count it as a new approval.
                self.parts.append('> ')

    def handle_data(self,data):
        if self.hidden:
            return
        self.parts.append(data)
        if self.anchor:self.anchor[1].append(data)
    def handle_endtag(self,tag):
        if self.hidden:
            if tag == self.hidden[-1]:
                self.hidden.pop()
            return
        if tag in self.blocks:
            self.boundary()
        if tag=='a' and self.anchor:
            href,parts=self.anchor
            label=' '.join(''.join(parts).split())
            if len(self.anchors)<30 and re.fullmatch(pds_work_order_review.ACTION_LABEL,label,re.I):
                self.anchors.append({'label':label,'url':href})
            self.anchor=None


def provider(path):
    key=os.getenv('RESEND_API_KEY','')
    if not key:
        raise HTTPException(503,'Receiving API key required.')
    r=requests.get('https://api.resend.com/emails/receiving/'+path,headers={'Authorization':'Bearer '+key},timeout=12)
    if not r.ok:
        raise HTTPException(503,'Could not retrieve the received email. Retry delivery.')
    return r.json()


def receive(req,event):
    if event.get('type')!='email.received':
        return {'tracked':False}
    meta=event.get('data') or {}
    try:
        ident=str(UUID(meta['email_id']))
    except (KeyError,ValueError,TypeError):
        raise HTTPException(422,'Invalid received email ID.')
    routes={os.getenv('PDS_INBOUND_'+name.upper(),'').strip().casefold():name for name in ('Reception','Accounting')}
    routes.pop('',None)
    unified=os.getenv('PDS_INBOUND_MOSES','').strip().casefold()
    if unified:
        routes[unified]='Moses'
    addresses=(reading.addresses(meta['received_for']) if meta.get('received_for') else
               reading.addresses(meta.get('to')) | reading.addresses(meta.get('cc')))
    lanes={routes[a] for a in addresses if a in routes}
    from app.services import sdc_mail_intake as atlas
    atlas_recipient = atlas.receiving_address()
    atlas_delivery = bool(atlas_recipient and atlas_recipient in addresses)
    if atlas_delivery and lanes:
        # The provider's delivery envelope disambiguates a forwarded or copied message.
        # If absent, never copy a financial message into two separate workspaces.
        return {'tracked':False,'reason':'Ambiguous workspace recipients'}
    from app.services import mail_finance
    from app.services import moses_mail_actions
    if not atlas_delivery:
        if not unified and len(routes)!=2:
            raise HTTPException(503,'Configure two distinct PDS receiving addresses.')
        if not lanes:
            return {'tracked':False}
        with database(req) as db:
            prior=db.execute('SELECT id FROM cases WHERE source=?',(ident,)).fetchone()
        if prior:
            moses_mail_actions.process(req,ident)
            return {'tracked':True}
    else:
        with atlas.database(req) as db:
            prior = db.execute('SELECT id FROM tickets WHERE source=?',(ident,)).fetchone()
        if prior:
            mail_finance.process(req,'sdc',ident)
            return {'tracked':True,'id':prior['id']}
    email=provider(ident)
    body=email.get('text') or ''
    parser=PlainHTML();parser.feed(email.get('html') or '')
    parser.close()
    if not body.strip():
        body=''.join(parser.parts).strip()
    files=[];warnings=[]
    sender=email.get('from') or ''
    if atlas_delivery:
        from app.services import sdc_finance_evidence as evidence
        sender=evidence.original_sender(email)
        body=evidence.readable_body(email.get('subject') or '',body,''.join(parser.parts).strip(),sender,warnings)
    if meta.get('attachments') or email.get('attachments'):
        listing=provider(ident+'/attachments')
        used=0
        for item in listing.get('data',[]):
            name=Path(item.get('filename') or 'Attachment').name[:180]
            url=item.get('download_url','')
            if urlsplit(url).scheme!='https' or urlsplit(url).hostname!='cdn.resend.app' or used+int(item.get('size') or 0)>LIMIT or len(files)>=8:
                warnings.append('See original email for '+name);continue
            with requests.get(url,stream=True,timeout=12,allow_redirects=False) as reply:
                if reply.status_code!=200:
                    raise HTTPException(503,'Attachment not available. Retry delivery.')
                raw=bytearray()
                for chunk in reply.iter_content(65536):
                    raw.extend(chunk)
                    if used+len(raw)>LIMIT:
                        break
            if used+len(raw)>LIMIT:
                warnings.append('See original email for '+name);continue
            files.append((name,bytes(raw)));used+=len(raw)
        if listing.get('has_more'):
            warnings.append('Additional attachments are available in Outlook.')
    if len(body)>100000:warnings.append('See original email for the complete message.')
    item=Input(lane='Accounting' if 'Accounting' in lanes else 'Reception',sender=sender[:320],
               subject=(email.get('subject') or '(No subject)')[:500],body=body[:100000])
    if atlas_delivery:
        from app.services import center_checks
        if not files and not warnings and center_checks.returned(req, item):
            return {'tracked': True, 'internal_check': True}
        atlas_id = atlas.ingest(req,ident,item,files,warnings,automatic=mail_finance.atlas_automatic(req,email,body=body),
                                issued_on=atlas.meta_ad_receipts.provider_day(email))
        mail_finance.process(req,'sdc',ident)
        probe = os.getenv('SDC_ATLAS_MAIL_CHECK')
        if probe and item.subject == 'Atlas mailbox check '+probe:
            import logging
            logging.getLogger(__name__).warning('Atlas mailbox check received in SDC, ticket %s',atlas_id)
        return {'tracked':True,'id':atlas_id}
    mail=pds_mail_threads.envelope({**email,'to':email.get('to') or meta.get('to'),'cc':email.get('cc') or meta.get('cc')})
    mail['source_links']=parser.links
    mail['portal_anchors']=parser.anchors
    cc=reading.addresses(email.get('cc') or meta.get('cc'))
    mail['moses_cc']=bool(unified and unified in cc and unified not in reading.addresses(email.get('to') or meta.get('to')))
    if not mail['moses_cc']:
        from app.services import pds_simple_ack
        mail['mail_trust']=moses_mail_actions.trust(req,email)
        if pds_simple_ack.authenticated(email):
            mail['ack_authenticated']=True
    case_id=store(req,item,ident,files,warnings,auto_route=True,mail=mail)
    if pds_payment_evidence.example(item.subject,item.body,item.sender):
        return {'tracked':True,'id':case_id}
    try:
        pds_visit_watch.consume(req,ident,email,''.join(parser.parts).strip() if email.get('html') else None)
    except Exception:
        # Keep the inbound case available even if the optional scheduling step failed.
        import logging
        logging.getLogger(__name__).exception("Review the inbound estimating visit")
    if re.match(r'^re:\s*estimate\b',item.subject,re.I):
        pds_ready_work.process(req,ident,email,''.join(parser.parts).strip() if email.get('html') else None)
    moses_mail_actions.process(req,ident)
    return {'tracked':True,'id':case_id}


@router.post('/inbound')
async def inbound(req:Request):
    raw=bytearray()
    async for chunk in req.stream():
        raw.extend(chunk)
        if len(raw)>65536:
            raise HTTPException(413,'Webhook too large.')
    _,event=moses_resend_events.verify(bytes(raw),req.headers,secret_env='PDS_INBOUND_WEBHOOK_SECRET')
    return await run_in_threadpool(receive,req,event)


def enter_original(req, actor, item, files=()):
    from app.services import moses_mail_actions
    source='manual-'+uuid4().hex
    ident=store(req,item,source,files,auto_route=True,mail={'entered_by':actor['id']})
    try:
        moses_mail_actions.process(req,source)
    except Exception:
        # A stored original must not prompt a second upload on filing failure.
        import logging
        logging.getLogger(__name__).exception("Saved manual intake needs review")
        return {'id':ident, 'filing_warning':'Saved. Check the filing status before retrying.'}
    return {'id':ident}


@router.post('/cases')
def manual(req:Request,payload:Input):
    return enter_original(req,admin(req),payload)


def prepare_existing_inquiries(db,req=None):
    db.execute("CREATE TABLE IF NOT EXISTS intake_updates (name TEXT PRIMARY KEY)")
    pds_shipment_inbox.prepare_pickups(db)
    if not db.execute("SELECT 1 FROM intake_updates WHERE name='invoice-confirmations-v1'").fetchone():
        entries=db.execute("""SELECT id,data FROM cases WHERE json_extract(data,'$.state')='Review'
            AND json_extract(data,'$.kind') IN ('Supplier bill','Invoice correspondence','Payment inquiry','Question')
            AND COALESCE(json_extract(data,'$.owner'),'')='' AND COALESCE(json_extract(data,'$.reply_id'),'')=''
            AND COALESCE(json_array_length(data,'$.history'),0)=0""").fetchall()
        for ident,raw in entries:
            row=json.loads(raw)
            if reading.invoice_confirmation(row['subject'],row['body'],row['sender'],[f['name'] for f in row.get('files',[])]):
                row.update(kind='Invoice receipt confirmation',lane='Invoices',routing_pending=False,version=row['version']+1)
                db.execute('UPDATE cases SET data=? WHERE id=? AND data=?',(json.dumps(row),ident,raw))
        db.execute("INSERT OR IGNORE INTO intake_updates VALUES('invoice-confirmations-v1')")
    if not db.execute("SELECT 1 FROM intake_updates WHERE name='customer-inquiry-v767'").fetchone():
        for ident,raw in db.execute("""SELECT id,data FROM cases WHERE json_extract(data,'$.routing_pending')=1
            AND json_extract(data,'$.state')='Review' AND COALESCE(json_array_length(data,'$.history'),0)=0
            AND COALESCE(json_extract(data,'$.reply_id'),'')=''""").fetchall():
            row=json.loads(raw)
            hint=classify(Input(subject=row['subject'],body=row['body'],sender=row['sender']), '',[f['name'] for f in row.get('files',[])])
            if row['kind']=='Shipment' and hint['kind']=='Shipment' and hint['tracking'] and not row.get('tracking'):
                row.update(tracking=hint['tracking'],carrier=hint['carrier'] or row.get('carrier',''),version=row['version']+1)
                db.execute('UPDATE cases SET data=? WHERE id=? AND data=?',(json.dumps(row),ident,raw))
            if hint['kind'] in ('Job status inquiry','Schedule inquiry','Work order correspondence','Large-scale bid','Signed agreement') and hint['kind']!=row['kind'] and row['kind'] in ('Question','Service request','Estimate request','Schedule inquiry','Payment inquiry'):
                if hint['kind'] in ('Large-scale bid','Signed agreement'):
                    excerpts=[]
                    for file_id,name,file_data in db.execute('SELECT id,name,content FROM files WHERE case_id=?',(ident,)):
                        if name.lower().endswith(('.docx','.pdf','.txt')):
                            content,_=read_attachment(name,file_data,[])
                            if content:
                                excerpts.append(content)
                                for file in row.get('files',[]):
                                    if file['id']==file_id:file['excerpt']=content.strip()[:1400]
                    hint=classify(Input(subject=row['subject'],body=row['body'],sender=row['sender']), '\n'.join(excerpts),[f['name'] for f in row.get('files',[])])
                    row['scope']=hint['scope']
                if hint['kind']=='Work order correspondence':
                    row.update(contact=hint['contact'],scope=hint['scope'])
                if hint['kind']=='Schedule inquiry':
                    row['scope']=hint['scope']
                    for key in ('site_contact','phone'):
                        if hint[key]:row[key]=hint[key]
                row['address']=hint['address'] or (row['address'] if hint['kind']=='Schedule inquiry' else '')
                row.update(kind=hint['kind'],customer=hint['customer'] or row['customer'],lane=destination(hint['kind']),suggested_work='',version=row['version']+1)
                db.execute('UPDATE cases SET data=? WHERE id=? AND data=?',(json.dumps(row),ident,raw))
        db.execute("INSERT OR IGNORE INTO intake_updates VALUES('customer-inquiry-v767')")
    if not db.execute("SELECT 1 FROM intake_updates WHERE name='pending-correspondence-v768'").fetchone():
        pending=db.execute("""SELECT id,data FROM cases WHERE json_extract(data,'$.routing_pending')=1
            AND json_extract(data,'$.state')='Review' AND COALESCE(json_array_length(data,'$.history'),0)=0
            AND COALESCE(json_extract(data,'$.owner'),'')='' AND COALESCE(json_extract(data,'$.reply_id'),'')=''
            AND json_extract(data,'$.kind') IN ('Question','Estimate request','Service request','Customer purchase order','Shipment','Order confirmation','Job status inquiry','Estimate correspondence')""").fetchall()
        for ident,raw in pending:
            row=json.loads(raw)
            fresh=classify(Input(**row),'',[f['name'] for f in row.get('files',[])])
            new_kind=fresh['kind'] in ('Will-call pickup','Work order correspondence','Invoice correspondence','Service concern') and row['kind']!=fresh['kind']
            shipping_fix=row['kind']=='Job status inquiry' and fresh['kind']=='Shipment'
            if new_kind or shipping_fix or fresh.get('estimate_review'):
                if fresh.get('estimate_review'):row['estimate_review']=fresh['estimate_review']
                if shipping_fix:
                    for key in ('vendor_order_number','carrier','tracking','po_number'):
                        if fresh[key]:row[key]=fresh[key]
                row.update({key:fresh[key] for key in ('kind','scope','suggested_work','contact','address')})
                row.update(lane=destination(row['kind']),version=row['version']+1)
                db.execute('UPDATE cases SET data=? WHERE id=? AND data=?',(json.dumps(row),ident,raw))
        db.execute("INSERT OR IGNORE INTO intake_updates VALUES('pending-correspondence-v768')")
    if not db.execute("SELECT 1 FROM intake_updates WHERE name='pending-intake-v769'").fetchone():
        pending=db.execute("""SELECT id,data FROM cases WHERE json_extract(data,'$.routing_pending')=1
            AND json_extract(data,'$.state')='Review' AND COALESCE(json_array_length(data,'$.history'),0)=0
            AND COALESCE(json_extract(data,'$.owner'),'')='' AND COALESCE(json_extract(data,'$.reply_id'),'')=''
            AND COALESCE(json_extract(data,'$.job_id'),'')='' AND COALESCE(json_extract(data,'$.intake_reviewed'),0)=0""").fetchall()
        for ident,raw in pending:
            row=json.loads(raw)
            content=Input(**row)
            files=row.get('files',[])
            excerpts=[f['excerpt'] for f in files if f.get('excerpt')]
            fresh=classify(content,'\n'.join(excerpts),[f['name'] for f in files])
            new_kind=fresh['kind']
            allowed={
                'Supplier bill':('Payment inquiry','Question'),
                'Order confirmation':('Shipment','Payment inquiry','Question'),
                'Large-scale bid':('Estimate request','Question'),
                'Service request':('Estimate request',) if fresh['estimate_review']=='after_service' else (),
            }
            changed=False
            if row['kind'] in allowed.get(new_kind,()):
                row.update({key:fresh[key] for key in ('kind','scope','address','suggested_work','estimate_review')})
                row.update(lane=destination(new_kind))
                row.pop('prepared_estimate',None)
                if new_kind=='Order confirmation':
                    row.update(tracking='',carrier='')
                if new_kind=='Supplier bill':
                    read_supplier_bill(row,content,excerpts,row.setdefault('warnings',[]))
                changed=True
            if row['kind']==new_kind=='Order confirmation' and fresh['vendor_order_number'] and not row.get('vendor_order_number'):
                row['vendor_order_number']=fresh['vendor_order_number']
                changed=True
            existing=row.get('work_order_review') or {}
            if existing.get('site') and not existing.get('address'):
                packet=pds_work_order_review.inspect(content.subject,content.body,files,row.get('portal_anchors',[]))
                if packet.get('address'):
                    row['work_order_review']={**existing,'address':packet['address']}
                    row['address']=packet['address']
                    changed=True
            if changed:
                row['version']+=1
                db.execute('UPDATE cases SET data=? WHERE id=? AND data=?',(json.dumps(row),ident,raw))
        db.execute("INSERT OR IGNORE INTO intake_updates VALUES('pending-intake-v769')")
    if not db.execute("SELECT 1 FROM intake_updates WHERE name='document-requests-v770'").fetchone():
        pending=db.execute("""SELECT id,data FROM cases WHERE json_extract(data,'$.routing_pending')=1
            AND json_extract(data,'$.state')='Review' AND json_extract(data,'$.kind') IN ('Question','Payment inquiry')
            AND COALESCE(json_array_length(data,'$.history'),0)=0 AND COALESCE(json_extract(data,'$.owner'),'')=''
            AND COALESCE(json_extract(data,'$.reply_id'),'')='' AND COALESCE(json_extract(data,'$.job_id'),'')=''
            AND COALESCE(json_extract(data,'$.intake_reviewed'),0)=0""").fetchall()
        for ident,raw in pending:
            row=json.loads(raw)
            files=row.get('files',[])
            hint=classify(Input(**row),'\n'.join(f.get('excerpt','') for f in files),[f['name'] for f in files])
            if hint['kind']=='Document request':
                row.update(kind=hint['kind'],requested_documents=hint['requested_documents'],lane=destination(hint['kind']),version=row['version']+1)
                db.execute('UPDATE cases SET data=? WHERE id=? AND data=?',(json.dumps(row),ident,raw))
        db.execute("INSERT OR IGNORE INTO intake_updates VALUES('document-requests-v770')")
    if not db.execute("SELECT 1 FROM intake_updates WHERE name='expenses-v771'").fetchone():
        pending=db.execute("""SELECT id,data FROM cases WHERE json_extract(data,'$.routing_pending')=1
            AND json_extract(data,'$.state')='Review' AND COALESCE(json_array_length(data,'$.history'),0)=0
            AND COALESCE(json_extract(data,'$.intake_reviewed'),0)=0 AND COALESCE(json_extract(data,'$.owner'),'')=''
            AND COALESCE(json_extract(data,'$.job_id'),'')='' AND COALESCE(json_extract(data,'$.reply_id'),'')=''""").fetchall()
        for ident,raw in pending:
            row=json.loads(raw)
            files=row.get('files',[])
            fresh=classify(Input(**{**row,'lane':'Reception'}),'\n'.join(f.get('excerpt','') for f in files),[f['name'] for f in files])
            updates={k:fresh[k] for k in ('triage','bid_facts') if fresh.get(k) and row['kind']==fresh['kind']}
            if fresh['kind']=='Expense receipt' and row['kind'] in ('Question','Payment inquiry','Order confirmation','Supplier bill','Expense receipt'):
                updates.update(kind='Expense receipt',expense_review=fresh['expense_review'],lane='Accounting',suggested_work='')
            if updates:
                row.update(updates,version=row['version']+1)
                db.execute('UPDATE cases SET data=? WHERE id=? AND data=?',(json.dumps(row),ident,raw))
        db.execute("INSERT OR IGNORE INTO intake_updates VALUES('expenses-v771')")
    if not db.execute("SELECT 1 FROM intake_updates WHERE name='work-intake-778'").fetchone():
        for ident,raw in db.execute("SELECT id,data FROM cases WHERE json_extract(data,'$.state')='Review' ORDER BY rowid").fetchall():
            row=json.loads(raw)
            if row.get('history') or row.get('reply_id') or row.get('job_id') or row.get('intake_reviewed'):continue
            from app.services.pds_estimate_replies import reference
            if row.get('kind')=='Estimate correspondence' and reference(row['subject'],row.get('body',''))[1]:
                row['kind']='Estimate approval'
            if not row.get('work_order_review') and re.search('work order|dispatch',row.get('subject',''),re.I):
                row['work_order_review']=pds_work_order_review.inspect(row['subject'],row.get('body',''),row.get('files',[]),row.get('portal_anchors',[]))
            prior=row.get('thread_key')
            if intake_evidence.signed_copy(row['subject'],row.get('body',''),row.get('sender','')):
                row['thread_key']=pds_mail_threads.numbered_thread(db,row) or prior
            if refine_work_intake(db,row,req):
                row['version']+=1
                db.execute('UPDATE cases SET data=? WHERE id=? AND data=?',(json.dumps(row),ident,raw))
        db.execute("INSERT OR IGNORE INTO intake_updates VALUES('work-intake-778')")

    if not db.execute("SELECT 1 FROM intake_updates WHERE name='assessment-782'").fetchone():
        for ident,raw in db.execute("""SELECT id,data FROM cases WHERE json_extract(data,'$.state')='Review'
                AND json_extract(data,'$.kind') IN ('Question','Payment inquiry','Document request','Estimate request') AND json_extract(data,'$.routing_pending')=1
                AND COALESCE(json_array_length(data,'$.history'),0)=0""").fetchall():
            row=json.loads(raw)
            if row.get("job_id") or row.get("reply_id") or row.get("intake_reviewed"):continue
            hint=classify(Input(subject=row["subject"],body=row["body"],sender=row["sender"]), "")
            if hint.get("estimate_review")=="site_visit" or hint.get("vendor_onboarding"):
                for field in ("kind","suggested_work","estimate_review","vendor_onboarding","requested_documents"):
                    row[field]=hint[field]
                if hint["vendor_onboarding"]:
                    for field in ("scope","customer","address"):
                        row[field]=hint[field]
                    if req:
                        row['directory_links']=intake_reading.directory_links(intake_reading.directory_index(req),row)
                row.update(lane=destination(row['kind']),version=row["version"]+1)
                db.execute("UPDATE cases SET data=? WHERE id=?",(json.dumps(row),ident))
        db.execute("INSERT OR IGNORE INTO intake_updates VALUES('assessment-782')")

    if not db.execute("SELECT 1 FROM intake_updates WHERE name='work-order-updates-783'").fetchone():
        pending=db.execute("""SELECT id,data FROM cases WHERE json_extract(data,'$.state')='Review'
            AND json_extract(data,'$.routing_pending')=1 AND json_extract(data,'$.kind') IN ('Shipment','Estimate correspondence','Service request','Question')
            AND COALESCE(json_array_length(data,'$.history'),0)=0""").fetchall()
        for ident,raw in pending:
            row=json.loads(raw)
            if any(row.get(key) for key in ('owner','reply_id','job_id','intake_reviewed')):continue
            files=row.get('files',[])
            fresh=classify(Input(subject=row['subject'],body=row['body'],sender=row['sender']),'\n'.join(f.get('excerpt','') for f in files),[f['name'] for f in files])
            if fresh['kind']=='Work order correspondence':
                row.update(kind=fresh['kind'],lane=destination(fresh['kind']),suggested_work='',version=row['version']+1)
                if fresh['work_order_reference']:row['work_order_reference']=fresh['work_order_reference']
                db.execute('UPDATE cases SET data=? WHERE id=? AND data=?',(json.dumps(row),ident,raw))
        db.execute("INSERT OR IGNORE INTO intake_updates VALUES('work-order-updates-783')")

    if not db.execute("SELECT 1 FROM intake_updates WHERE name='onsite-assessment-785'").fetchone():
        pending=db.execute("""SELECT id,data FROM cases WHERE json_extract(data,'$.state')='Review'
            AND json_extract(data,'$.kind')='Question' AND json_extract(data,'$.routing_pending')=1
            AND COALESCE(json_array_length(data,'$.history'),0)=0""").fetchall()
        for ident,raw in pending:
            row=json.loads(raw)
            if any(row.get(key) for key in ('owner','reply_id','job_id','intake_reviewed')):continue
            files=row.get('files',[])
            hint=classify(Input(subject=row['subject'],body=row['body'],sender=row['sender']),
                          '\n'.join(f.get('excerpt','') for f in files),[f['name'] for f in files])
            if hint.get('estimate_review')=='site_visit':
                row.update(kind=hint['kind'],lane=destination(hint['kind']),estimate_review='site_visit',
                           suggested_work=hint['suggested_work'],version=row['version']+1)
                db.execute('UPDATE cases SET data=? WHERE id=? AND data=?',(json.dumps(row),ident,raw))
        db.execute("INSERT OR IGNORE INTO intake_updates VALUES('onsite-assessment-785')")

    if not db.execute("SELECT 1 FROM intake_updates WHERE name='purchasing-notices-7942'").fetchone():
        previous = {'Shipment': 'Customer purchase order', 'Job status inquiry': 'Order confirmation'}
        rows = db.execute("""SELECT id,data FROM cases WHERE json_extract(data,'$.state') IN ('Review','Resolved')
            AND json_extract(data,'$.routing_pending')=1
            AND json_extract(data,'$.kind') IN ('Shipment','Job status inquiry')""").fetchall()
        for ident, raw in rows:
            row = json.loads(raw)
            if any(row.get(key) for key in ('owner','reply_id','job_id','bill_id','expense_id','intake_reviewed','tracking')):
                continue
            if any(event.get('action') not in ('Resolve','Moved to Reviewed','Moved to Inbox','Moved to Trash') for event in row.get('history',[])):
                continue
            files = row.get('files',[])
            hint = classify(Input(subject=row['subject'], body=row['body'], sender=row['sender']),
                            '\n'.join(f.get('excerpt','') for f in files),[f['name'] for f in files])
            if row['kind']=='Shipment' and not reading.portal_po(row['subject'],row['body']):
                continue
            if row['kind']=='Job status inquiry' and not re.fullmatch(r'\s*(?:(?:fw|fwd)\s*:\s*)*(?:purchase )?order received[.!]?\s*',row['subject'],re.I):
                continue
            if hint['kind'] != previous[row['kind']]:
                continue
            row.update(kind=hint['kind'], lane=destination(hint['kind']), carrier='',
                       suggested_work=hint['suggested_work'], version=row['version']+1)
            if hint['po_number'] and not row.get('po_number'):
                row['po_number'] = hint['po_number']
            db.execute('UPDATE cases SET data=? WHERE id=? AND data=?',(json.dumps(row),ident,raw))
        db.execute("INSERT OR IGNORE INTO intake_updates VALUES('purchasing-notices-7942')")

    if not db.execute("SELECT 1 FROM intake_updates WHERE name='office-followups-7951'").fetchone():
        prior = {'Purchase order correspondence': {'Customer purchase order','Will-call pickup'},
                 'Estimate correspondence': {'Estimate approval'}, 'Payment inquiry': {'Financial statement'}}
        rows = db.execute("""SELECT id,data FROM cases WHERE json_extract(data,'$.state') IN ('Review','Resolved')
            AND json_extract(data,'$.routing_pending')=1 AND json_extract(data,'$.kind') IN
            ('Purchase order correspondence','Estimate correspondence','Payment inquiry')""").fetchall()
        for ident,raw in rows:
            row=json.loads(raw)
            if any(row.get(k) for k in ('owner','intake_reviewed','job_id','reply_id','bill_id','expense_id','signature_review','statement_id','tracking')):
                continue
            # Filing a message leaves the original machine classification in place.
            # Keep manual decisions, linked records, and discarded mail untouched.
            if row.get('inbox_folder')=='Trash' or any(
                    event.get('action') not in ('Resolve','Moved to Reviewed','Moved to Inbox','Moved to Trash')
                    for event in row.get('history',[])):
                continue
            files=row.get('files',[])
            fresh=classify(Input(subject=row['subject'],body=row['body'],sender=row['sender']),
                           '\n'.join(f.get('excerpt','') for f in files),[f['name'] for f in files])
            if fresh['kind'] not in prior[row['kind']]:
                continue
            row.update(kind=fresh['kind'],lane=destination(fresh['kind']),suggested_work=fresh['suggested_work'],
                       version=row['version']+1)
            if fresh['po_number'] and not row.get('po_number'):
                row['po_number']=fresh['po_number']
            if fresh['kind']=='Estimate approval':
                # The email may also quote a different PO from the old thread.
                row['po_number']=fresh['po_number']
                if not email_domain_is_office(row.get('original_sender') or row['sender']):
                    row['routing_pending']=False
            elif fresh['kind']=='Customer purchase order':
                address,scope=intake_evidence.topic_fields(row['subject'])
                if address and not row.get('address'):
                    row['address']=address
                if scope and (not row.get('scope') or re.search(r'\battach(?:ed|ment)\b',row['scope'],re.I)):
                    row['scope']=scope
                if row.get('address') and row.get('po_number'):
                    row['routing_pending']=False
            db.execute('UPDATE cases SET data=? WHERE id=? AND data=?',(json.dumps(row),ident,raw))
        db.execute("INSERT OR IGNORE INTO intake_updates VALUES('office-followups-7951')")

    if not db.execute("SELECT 1 FROM intake_updates WHERE name='current-replies-796'").fetchone():
        # Only replace a first-pass recommendation. Never reopen filed mail or
        # touch assignments, approvals, replies, or previously edited tickets.
        rows = db.execute("""SELECT id,data FROM cases WHERE json_extract(data,'$.state')='Review'
            AND json_extract(data,'$.version')=1 AND json_extract(data,'$.routing_pending')=1
            AND json_extract(data,'$.kind') IN ('Service request','Customer purchase order','Question','Invoice correspondence')
            AND COALESCE(json_array_length(data,'$.history'),0)=0""").fetchall()
        for ident,raw in rows:
            row=json.loads(raw)
            if row.get('channel','Email')!='Email' or any(row.get(k) for k in (
                    'owner','intake_reviewed','job_id','reply_id','inbox_folder','bill_id','expense_id',
                    'signature_review','statement_id','tracking','revision_filename','office_accepted_at')):
                continue
            files=row.get('files',[])
            fresh=classify(Input(subject=row['subject'],body=row.get('body',''),sender=row['sender']),
                           '\n'.join(f.get('excerpt','') for f in files),[f['name'] for f in files])
            if fresh.get('inbox_followup') and row['kind'] in ('Service request','Customer purchase order','Question'):
                row.update(inbox_followup=True,acceptance=False,scope=fresh['scope'],triage=fresh['triage'])
                if row.get('work_order_review'):
                    row['work_order_review'].update(acceptance_required=False,links={})
            elif row['kind']=='Question' and fresh['kind']=='Payment inquiry' and MARKED_PAID.match(row['subject']):
                row['bill_number']=fresh['bill_number']
            elif not ((row['kind'],fresh['kind']) in {('Question','Invoice correspondence'),('Invoice correspondence','Payment inquiry')}
                      and re.search(r'\bJS\d{4,}\b',row['subject'],re.I)):
                continue
            row.update(kind=fresh['kind'],lane=destination(fresh['kind']),suggested_work='',version=row['version']+1)
            db.execute('UPDATE cases SET data=? WHERE id=? AND data=?',(json.dumps(row),ident,raw))
        db.execute("INSERT OR IGNORE INTO intake_updates VALUES('current-replies-796')")

    from app.services import inbox_signals
    inbox_signals.revisit(db)
    pds_billing_replies.prepare_legacy(db)
    # Older deliveries kept the provider ID but not the destination address.
    # With dedicated addresses configured their original route is ambiguous.
    if not os.getenv('PDS_INBOUND_MOSES') or any(os.getenv('PDS_INBOUND_'+k) for k in ('ACCOUNTING','RECEPTION')):
        return
    pending = db.execute("""SELECT id,source,data FROM cases WHERE length(source)=36
                         AND json_extract(data,'$.state')='Review' AND json_extract(data,'$.version')=1
                         AND json_type(data,'$.routing_pending') IS NULL""").fetchall()
    for ident,source,raw in pending:
        try:
            UUID(source)
        except ValueError:
            continue
        row=json.loads(raw)
        hint=classify(Input(**{**row,'lane':'Reception'}),'')
        if row['kind']=='Question' or hint['kind']!='Question':
            row['kind']=hint['kind']
        for key in ('bill_number','po_number','tracking','suggested_work'):
            if not row.get(key) and hint[key]:
                row[key]=hint[key]
        target=destination(row['kind'])
        row.update(routing_pending=True,lane='Reception' if target=='Spam' else target,version=2)
        db.execute('UPDATE cases SET data=? WHERE id=? AND data=?',(json.dumps(row),ident,raw))



def review_brief(req,rows):
    """Attach private reply state to response copies, never to stored cases."""
    from app.services.pds_morning_brief import summarize, flag_reason, waiting_for_po
    for row in rows:
        summary = case_reply_summary(req,row)
        row['reply_status'] = summary['status'] if summary else ''
        row['my_reply'] = summary if str(row.get('reply_owner'))==str(req.state.auth_user['id']) else None
        if reason := flag_reason(row):
            row['review_flag'] = reason
        if waiting_for_po(row):
            row['waiting_for_po'] = True
    return summarize(rows)


class VisitPermission(BaseModel):
    version: int
    enable: bool
    confirm: bool = False
    start: date | None = None
    end: date | None = None
    half_day: bool = False


@router.post('/cases/{ident}/visit-watch')
def configure_visit(req:Request, ident:str, payload:VisitPermission):
    return pds_visit_watch.configure(req,ident,payload)


@router.get('/cases')
def index(req:Request):
    actor=admin(req)
    pds_shipment_inbox.recheck(req)
    with database(req) as db:
        prepare_existing_inquiries(db,req)
        rows=[read_case(req,json.loads(r[0])) for r in db.execute('SELECT data FROM cases ORDER BY rowid DESC')]
        ready=pds_ready_work.preview(req,db,rows=rows)
    prepared={entry['id']:entry for bucket in ready.values() for entry in bucket}
    for row in rows:
        if row['id'] in prepared:row['ready_work']=prepared[row['id']]
    brief=review_brief(req,rows)
    for row in rows:
        if row.get('visit_watch'):
            plan=row['visit_watch']
            if plan['state']=='watching' and (row['version']!=plan['version'] or
                    plan['end']<str(pds_visit_watch.clock().astimezone(pds_visit_watch.PACIFIC).date())):
                plan['state']='paused'
        elif row.get('my_reply') and row.get('reply_status')=='submitted' and row.get('kind')=='Estimate request':
            sent=_case_reply(req,row)
            target=pds_visit_watch.offer(row,sent,actor['id'])
            if target:
                day=pds_visit_watch.clock().astimezone(pds_visit_watch.PACIFIC).date()
                monday=day+dates.timedelta(days=7-day.weekday())
                row['visit_option']=dict(target=target,cc=sent['cc'],start=str(monday),end=str(monday+dates.timedelta(days=3)))
    staff=getattr(req.app.state,'users_store',None)
    owners=sorted({u.get('name') or u.get('username') for u in staff.list_users() if u.get('active') and u.get('role') in ('office','office_admin') and (u.get('name') or u.get('username'))},key=str.casefold) if staff else []
    owner=actor.get('name') or actor.get('username') or str(actor['id'])
    return {'items':rows,'ready_work':ready,'review_brief':brief,'assigned_ids':[r['id'] for r in rows if r['state']=='Review' and r.get('inbox_folder') not in ('Reviewed','Trash') and r.get('owner')==owner],'owners':owners,'receiving_address':os.getenv('PDS_INBOUND_MOSES','').strip(),'configured':bool((os.getenv('PDS_INBOUND_MOSES') or (os.getenv('PDS_INBOUND_ACCOUNTING') and os.getenv('PDS_INBOUND_RECEPTION'))) and os.getenv('PDS_INBOUND_WEBHOOK_SECRET') and os.getenv('RESEND_API_KEY'))}


@router.get('/ready-work')
def ready_work(req:Request):
    admin(req)
    with database(req) as db:
        return pds_ready_work.preview(req,db)


@router.get('/inquiries')
def open_inquiries(req:Request):
    access.office(req)
    with database(req) as db:
        prepare_existing_inquiries(db,req)
        results=db.execute("""SELECT id,json_extract(data,'$.subject'),COUNT(*) OVER()
                              FROM cases WHERE json_extract(data,'$.state')='Review'
                              AND json_extract(data,'$.routing_pending')=1
                              AND COALESCE(json_extract(data,'$.inbox_folder'),'') NOT IN ('Reviewed','Trash')
                              ORDER BY rowid DESC LIMIT 3""").fetchall()
    return {'total':results[0][2] if results else 0,
            'items':[{'id':key,'subject':subject} for key,subject,_ in results if access.unlocked(req)]}


def inbox_brief(req):
    admin(req)
    with database(req) as db:
        prepare_existing_inquiries(db,req)
        pending = "json_extract(data,'$.state')='Review' AND json_extract(data,'$.routing_pending')=1 AND COALESCE(json_extract(data,'$.inbox_folder'),'') NOT IN ('Reviewed','Trash')"
        count = db.execute("SELECT count(*) FROM cases WHERE "+pending).fetchone()[0]
        entries = db.execute("SELECT data FROM cases WHERE "+pending+" ORDER BY rowid LIMIT 3").fetchall()
    lines = [f"{count} new {'inquiry needs' if count == 1 else 'inquiries need'} routing." if count else "Your inquiry queue is clear."]
    for (raw,) in entries:
        row = read_case(req,json.loads(raw))
        lines.append(f"• {row['subject']} → {destination(row.get('suggested_kind') or row['kind'])}")
    if count:
        lines.append("Open Moses Center to approve a suggestion or use Edit / assign to change it.")
    return dict(workspace="pds",read_only=True,answer="\n".join(lines),workspace_card={"key":"receptionist","title":"Moses Center"})


def reply_summary(req,row):
    if row.get('reply_owner') != str(req.state.auth_user['id']) or not row.get('reply_id'):
        return None
    return case_reply_summary(req,row)


def _case_reply(req,row):
    ident,owner=row.get('reply_id'),row.get('reply_owner')
    if not owner or not re.fullmatch('[a-f0-9]{32}',ident or ''):
        return None
    path=Path(req.app.state.data_dir)/'pds_business_mail'/hashlib.sha256(str(owner).encode()).hexdigest()/(ident+'.json')
    if not path.is_file():
        return None
    draft=json.loads(path.read_text())
    if draft.get('case_id')==row['id']:
        return draft


def case_reply_summary(req,row):
    draft=_case_reply(req,row)
    if draft:
        return {key:draft.get(key) for key in ('id','status','subject')}


def issued_job_scope(req, row):
    """Resolve only the exact PDF issued in this inquiry's reply."""
    draft = _case_reply(req,row)
    if not draft or draft.get('status') != 'submitted' or not draft.get('provider_id') or not draft.get('estimate_file'):
        return None
    filename = draft['estimate_file']
    if not re.fullmatch(r'RE[0-9]+\.pdf', filename):
        raise HTTPException(409,'Review the issued estimate link before creating the job.')
    store = req.app.state.documents_store
    doc = store.get_document(filename)
    pdf = store.dir / filename
    issued = [f.get('sha256') for f in draft.get('attachments',[]) if f.get('filename') == filename]
    if not doc or doc.get('type') != 'estimate' or not pdf.is_file() or issued != [hashlib.sha256(pdf.read_bytes()).hexdigest()]:
        raise HTTPException(409,'The saved PDF differs from the issued estimate. Review the estimate revision first.')
    from app.services.pds_estimate_replies import approved_scope
    return {'number':doc['number'], 'digest':issued[0], 'description':approved_scope(doc)}


@router.get('/cases/{ident}/job-scope')
def preview_job_scope(req:Request,ident:str):
    admin(req)
    with database(req) as db:
        hit=db.execute('SELECT data FROM cases WHERE id=?',(ident,)).fetchone()
    if not hit:
        raise HTTPException(404,'Request unavailable.')
    return {'estimate':issued_job_scope(req,json.loads(hit[0]))}


def missing_details(row):
    if row.get('job_id') or row.get('kind') not in ('Service request', 'Estimate request', 'Customer purchase order'):
        return []
    if row.get('kind')=='Customer purchase order' and row.get('job_reference'):
        return []
    required = [('customer', 'customer name'), ('address', 'jobsite address'), ('scope', 'requested work'),
                ('site_contact', 'on-site contact name')]
    return [label for key, label in required if not str(row.get(key) or '').strip()]


def suggested_reply(row, req=None, *, answer_info=None):
    plan=pds_customer_answers.prepare(req,row,allow_copy=answer_info is not None)
    if plan:
        if answer_info is not None:
            answer_info.update(plan['info'])
        return plan['body']
    context,wording=pds_reply_drafts.contextual(row,req)
    customer,reply=pds_customer_requests.contextual(row,req,existing=context)
    if customer:
        context,wording=customer,reply
    kind=row['kind']
    message={
        'Customer purchase order': 'Thanks for sending the PO. We’ll check it against the job and get back to you if anything needs a closer look.',
        'Service request': 'Thank you for your service request. Our office will review the work and follow up with the next steps.',
        'Estimate request': 'Thanks for the details. We’ll put together an estimate and let you know if we need anything else.',
        'Estimate approval': 'Thank you for your approval. Our office will check the estimate details and follow up about scheduling.',
        'Estimate correspondence': 'Which part of the proposal would you like clarified or revised? If the scope has changed, please include the opening and the work you’d like added or removed.',
        'Invoice correspondence': 'Which line or part of the invoice would you like clarified? The item name or amount will help us address the right charge.',
        'Purchase order correspondence': 'Thanks for checking in. We’ll review the purchase order and get back to you.',
        'Supplier bill': 'Thank you for sending the bill. Our accounting team will review it and contact you if we need additional information.',
        'Payment inquiry': 'To help us confirm the payment details, please send the payment date and check number or transaction reference. Please leave out bank and card details.',
        'Schedule inquiry': 'Let me check with dispatch on the timing for your visit. I’ll get back to you with an update.',
        'Shipment': 'Thank you for the shipping update. Our office will review the details against the purchase order.',
        'Service concern': 'Thanks for letting us know. I’ll review the service ticket with our team and follow up with you.',
        'Will-call pickup': 'Thanks for the pickup notice. I’ll pass it along to our parts team.',
        'Order confirmation': 'Thank you for the order confirmation. Our office will review it against the purchase order.',
    }.get(kind,'Thanks for reaching out. Let me check on this and get back to you.')
    if row.get('job_number'):
        message=f"Thank you for your request. We have recorded it under job {row['job_number']}. Our office will follow up with the next steps."
    if inbox_reply_action(row) == 'Review requested installation dates':
        message='Thanks for the update. I’ll check the requested installation dates with dispatch and follow up to confirm availability.'
    if kind=='Estimate approval' and row.get('job_number'):
        message=f"Thank you for approving the estimate. We have recorded your approval on job {row['job_number']}. Our office will be in touch about the next steps."
    if kind=='Estimate approval':
        from app.services.pds_estimate_replies import reference, scheduling_request, requested_billing_po, latest_response
        number,approved=reference(row.get('subject',''),row.get('body',''))
        latest=latest_response(row.get('body',''))
        requested=scheduling_request(email_request_text(latest))
        if approved and requested:
            message=f'Thank you for approving estimate {number}. I’ll check availability for {requested[1]} and follow up to confirm.'
        po=requested_billing_po(latest)
        if approved and po:
            message=f'Thank you for approving estimate {number}. I’ve noted your request to reference {po} on the invoice.'
            if requested:message+=f' I’ll check availability for {requested[1]} and follow up.'
    if kind=='Will-call pickup':
        po=row.get('po_number','')
        label=(po if po.upper().startswith('PO') else 'PO '+po) if po else 'the order'
        message=(f'Thanks for the update. Can you confirm when {label} will be available for pickup?'
                 if row.get('pickup_pending') else
                 f'Thanks for confirming {label} is ready for will call. We’ll coordinate pickup with our parts team.')
    if kind=='Customer purchase order' and intake_evidence.returned_customer_po(
            row.get('subject',''),row.get('body',''),row.get('sender',''),[f['name'] for f in row.get('files',[])]):
        message='Thanks for sending the fully signed purchase order. We’ll match the signed copy to the job.'
    if kind=='Customer purchase order' and row.get('job_number') and row.get('po_number'):
        message=f"Thank you for sending purchase order {row['po_number']}. We have linked it to job {row['job_number']}."
    if kind in ('Invoice correspondence','Estimate correspondence','Invoice receipt confirmation','Payment inquiry') and re.fullmatch(
            r'\s*(?:(?:got it|received|all set)[,!. ]*)?(?:thanks|thank you)(?: so much| very much)?[!. ]*',row.get('body',''),re.I):
        message='You’re welcome! Please let us know if you need anything else.'
    if kind == "Estimate request" and row.get("estimate_review") == "site_visit":
        message = "Thanks for reaching out. We can arrange a visit to look at the door. What days or times work for access?"
    if not context and kind == 'Service request':
        from app.services.pds_dispatch_reply import service_reply
        message = service_reply(req,row)
    if not context and req and kind in ('Job status inquiry','Schedule inquiry','Question'):
        message=pds_inquiry_jobs.reply(req,row) or message
    if row.get('inbox_followup') and kind=='Schedule inquiry' and re.search(r'\b(?:reschedule|move)\b',row.get('scope',''),re.I):
        message='Thanks for letting us know. I’ll check with dispatch about moving the visit and follow up to confirm availability.'
    if kind=='Document request':
        _,original,_=reading.forward(row['subject'],row.get('body',''),row['sender'])
        documents=row.get('requested_documents') or reading.requested_documents(row['subject'],email_request_text(original or row.get('body','')))
        message='Thanks for reaching out. I’ll check with our office on '+('our '+' and '.join(documents) if documents else 'the paperwork you requested')+' and follow up with you.'
    onboarding=row.get("vendor_onboarding") or {}
    if onboarding.get("site_visit") and kind=="Estimate request":
        topics=[item.removeprefix("Confirm ") for item in onboarding["items"]]
        message="Thanks for reaching out. We’ll check availability for an on-site assessment. Our office will also follow up on "+" and ".join(topics)+"."
    if onboarding.get("initial") and kind=="Document request":
        message="Thank you for sending the registration packet. Our office will review the application and supporting documents and follow up with you."
    from app.services import document_requests
    if kind in ('Invoice correspondence','Payment inquiry','Estimate correspondence','Question') and (
            request_info:=document_requests.intent(row.get('subject',''),row.get('body',''),row.get('sender',''))):
        if not context or request_info["field"]!="billing_address":
            context,wording=True,document_requests.wording(request_info)
    if context:message=wording
    missing = [] if context else missing_details(row)
    if missing:
        details = ", ".join(missing[:-1]) + " and " + missing[-1] if len(missing) > 1 else missing[0]
        message += " Could you send us the " + details + "?"
    from app.services.pds_mail_signature import signed_text
    department = "reception"
    if row.get('mail_signal')=='paperwork':
        message='Thanks for letting us know you need the invoice and signed paperwork. Does your billing team require a specific sign-off form, or will the signed service ticket work?'
    if kind.startswith("Estimate"):
        department = "estimate"
    elif kind in {"Invoice correspondence", "Supplier bill"}:
        department = "invoice"
    if req and kind in ('Schedule inquiry','Job status inquiry','Service request','Question','Estimate request') and getattr(req.app.state,'data_dir',None):
        from app.services import pds_reply_style
        from app.services.office_preferences import adapt_style
        if adapt_style(req, "pds"):
            with database(req) as db:
                message=pds_reply_style.apply(message,pds_reply_style.summary(db))
        from app.services.office_preferences import draft_wording
        message = draft_wording(req, 'pds', message)
    return signed_text(message + '\n\nMoses\nPriority Door Systems', department)


def _morning_queues(req,db):
    from app.services.pds_morning_brief import waiting_for_po
    queues={name:0 for name in ('Inquiries','Reception','Accounting','Parts & shipping','Spam')}
    details={}
    tickets=[]
    rows=[]
    for (raw,) in db.execute("""SELECT data FROM cases
        WHERE COALESCE(json_extract(data,'$.inbox_folder'),'') NOT IN ('Reviewed','Trash')
        AND (json_extract(data,'$.state') IN ('Review','Approved') OR json_extract(data,'$.reply_id')!=''
             OR json_extract(data,'$.inbox_folder')='Inbox') ORDER BY rowid DESC"""):
        row=reading.case_view(pds_shipment_inbox.pickup_view(json.loads(raw)))
        row['reply_action']=inbox_reply_action(row)
        if row['state']=='Review' and (row['kind']=='Shipment' or row.get('pickup_pending')) and not row.get('order_id'):
            pds_shipment_inbox.describe(req,row)
        rows.append(row)
        if row['state']=='Review' and not waiting_for_po(row):
            lane='Inquiries' if row.get('routing_pending') else destination(row['kind'])
            queues[lane]=queues.get(lane,0)+1
            if len(tickets)<3 and lane!='Spam':
                tickets.append({'id':row['id'],'subject':row['subject'],'lane':lane})
            by_kind=details.setdefault(lane,{})
            by_kind[row['kind']]=by_kind.get(row['kind'],0)+1
    brief=review_brief(req,rows)
    replies=sum(a['count'] for a in brief['actions'] if a['name'] in ('Draft replies','Deliveries to verify'))
    assignments = brief.pop('assignments')
    ready = {}
    for group in pds_ready_work.preview(req,db,rows=rows).values():
        for draft in group:
            action = assignments.get(draft['id'])
            if action and action not in ('Draft replies','Deliveries to verify'):
                ready.setdefault(action, []).append(draft)
    waiting = [dict(id=row['id'], title=row['subject'][:125],
                    description=(row.get('shipment_review') or {}).get('summary') or row.get('auto_reason') or 'Waiting for Web Connector')
               for row in rows if row.get('waiting_for_po')]
    flags = [dict(id=row['id'], title=row['subject'][:125] or row['kind'], description=row['review_flag'])
             for row in rows if assignments.get(row['id']) == 'Flagged messages']
    if flags:
        ready['Flagged messages'] = flags
    return {'show':True,'inquiries':queues['Inquiries'],'awaiting_review':sum(queues.values())-queues['Inquiries'],
            **({'review_brief':brief} if rows else {}), **({'ready_work':ready} if ready else {}),
            **({'waiting_for_sync':waiting} if waiting else {}),
            'queues':queues,'details':details,'replies':replies,**({'tickets':tickets} if tickets and access.unlocked(req) else {})}


@router.get('/morning-update')
def morning_update(req: Request, days: int = 1):
    """Read a consistent live snapshot without consuming the daily recap or replaying intake."""
    from app.services.pds_morning_activity import completed, received
    access.office(req)
    if days not in (1,7):
        raise HTTPException(422,'Choose the last 24 hours or 7 days.')
    end=datetime.now(timezone.utc)
    start=end-dates.timedelta(days=days)
    root=getattr(req.app.state,'data_dir',None) or req.app.state.calendar_store.data_dir
    path=Path(root)/'moses_intake.sqlite3'
    result=dict(show=True,days=days,as_of=end.isoformat(),received=dict(count=0,items=[]),
                completed=dict(since=start.isoformat(),groups=[]))
    if not path.is_file():
        return result
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=10)) as db:
        db.execute('BEGIN')
        result.update(_morning_queues(req,db))
        result['completed']=completed(db,start,end)
        waiting={item['id'] for item in result.get('waiting_for_sync',[])}
        result['received']=received(db,start,end,result['completed']['groups'],waiting=waiting)
    return result


@router.post('/morning-review')
def morning_review(req:Request):
    from zoneinfo import ZoneInfo
    actor=access.office(req)
    today=datetime.now(ZoneInfo('America/Los_Angeles'))
    if today.hour<8:return {'show':False}
    pds_shipment_inbox.recheck(req)
    with database(req) as db:
        db.execute('CREATE TABLE IF NOT EXISTS morning_reviews(actor TEXT PRIMARY KEY, day TEXT NOT NULL)')
        db.execute('BEGIN IMMEDIATE')
        seen=db.execute('SELECT day FROM morning_reviews WHERE actor=?',(actor['id'],)).fetchone()
        day=today.date().isoformat()
        if seen and seen[0]==day:return {'show':False}
        prepare_existing_inquiries(db,req)
        result=_morning_queues(req,db)
        from app.services.pds_morning_activity import activity
        completed=activity(db,actor['id'],today)
        db.execute('INSERT OR REPLACE INTO morning_reviews VALUES(?,?)',(actor['id'],day))
    if completed['groups']:
        result['completed']=completed
    return result


_thumbnail_slots = BoundedSemaphore(2)


def _thumbnail(raw):
    """Decode only a bounded first frame. Original photos stay in the existing private store."""
    from PIL import Image, ImageOps
    if not photo_type(raw) or len(raw) > LIMIT:
        raise HTTPException(415, 'Use the original attachment.')
    try:
        with Image.open(BytesIO(raw), formats=('PNG','JPEG','GIF','WEBP')) as image:
            # Downsample camera JPEGs during decoding, before allocating a full-size buffer.
            image.draft('RGB', (320, 320))
            if image.width * image.height > 16_000_000:
                raise ValueError('Oversized preview')
            image.thumbnail((320, 320))
            oriented = ImageOps.exif_transpose(image).convert('RGBA')
            # Drawing onto a new canvas omits embedded text, EXIF and location metadata.
            canvas = Image.new('RGB', oriented.size, 'white')
            canvas.paste(oriented, mask=oriented.getchannel('A'))
            output = BytesIO()
            canvas.save(output, format='JPEG', quality=82)
            return output.getvalue()
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        raise HTTPException(415, 'Preview unavailable. Use the original attachment.') from exc


@router.get('/files/{ident}')
def attachment(req:Request,ident:str,preview:bool=False,thumbnail:bool=False):
    admin(req)
    from urllib.parse import quote
    # Queue previews before loading full camera files into memory.
    with _thumbnail_slots if thumbnail else nullcontext():
        with database(req) as db:
            found=db.execute('SELECT name,content FROM files WHERE id=?',(ident,)).fetchone()
        if not found:
            raise HTTPException(404,'Attachment unavailable.')
        if thumbnail:
            return Response(_thumbnail(found[1]), media_type='image/jpeg',
                            headers={'Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff'})
    if preview:
        mime='application/pdf' if found[1].startswith(b'%PDF-') else photo_type(found[1])
        if not mime:raise HTTPException(415,'Open the original attachment to review this file.')
        return Response(found[1],media_type=mime,headers={'Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff'})
    return Response(found[1],media_type='application/octet-stream',headers={'Content-Disposition':"attachment; filename*=UTF-8''"+quote(found[0],safe=''),'Cache-Control':'no-store','X-Content-Type-Options':'nosniff'})


@router.get('/cases/{ident}/intake-preview')
def intake_preview(req: Request, ident: str):
    admin(req)
    with database(req) as db:
        record = db.execute('SELECT data FROM cases WHERE id=?', (ident,)).fetchone()
        if not record:
            raise HTTPException(404, "Request unavailable.")
        row = json.loads(record[0])
        # Existing saved reviews can include deliberate edits or intentionally empty fields.
        if row.get('intake_read_version', 0) >= 2:
            return {'fields': {}}
        reviewed = row.get('state') != 'Review' or row.get('intake_reviewed') or any(
            event.get('action') == 'Save review' for event in row.get('history', [])
        )
        for name, raw in db.execute('SELECT name,content FROM files WHERE case_id=? ORDER BY rowid', (ident,)):
            text, _ = read_attachment(name, raw, [])
            fields = work_order_fields(row['subject'], text)
            if fields.get('scope'):
                return {'fields': {} if reviewed else fields, 'source_fields': fields, 'filename': name}
    return {'fields': {}}


@router.get('/document-source')
def document_source(req: Request, case_id: str = '', job_id: str = ''):
    admin(req)
    with database(req) as db:
        if case_id:
            records = db.execute('SELECT data FROM cases WHERE id=?',(case_id,))
        elif job_id:
            records = db.execute("SELECT data FROM cases WHERE json_extract(data,'$.job_id')=? ORDER BY rowid DESC LIMIT 12",(job_id,))
        else:
            return {'items': []}
        items = []
        seen = set()
        for (record,) in records:
            row = json.loads(record)
            if row.get('state') == 'Trash':
                continue
            for message in pds_mail_threads.timeline(req,db,row):
                key=(message.get('case_id'),message['date'],message['direction'],message['subject'])
                if key in seen:
                    continue
                seen.add(key)
                body=message.get('body') or ''
                items.append(dict(subject=message['subject'],sender=message.get('original_sender') or message.get('sender',''),
                                  excerpt=email_request_text(body)[:800],files=[f for f in message.get('files',[]) if f.get('id') and message['direction']=='Received']))
    return {'items': items}


@router.get('/cases/{ident}/reply-pdf')
def reply_pdf(req:Request,ident:str,revision:str):
    actor=admin(req)
    with database(req) as db:
        hit=db.execute('SELECT data FROM cases WHERE id=?',(ident,)).fetchone()
    if not hit:
        raise HTTPException(404,'Inquiry unavailable.')
    row=json.loads(hit[0])
    if row.get('reply_owner')!=str(actor['id']) or not row.get('reply_id'):
        raise HTTPException(403,'Open your own reply first.')
    plan=pds_customer_answers.prepare(req,row)
    if not plan or not plan['doc'] or plan['info']['revision']!=revision:
        raise HTTPException(409,'Reopen the current document before reviewing this reply.')
    from app.services.pds_reply_document import copy_pdf
    original=plan['attachment'] or copy_pdf(req,plan['doc'])
    if not original:
        raise HTTPException(409,'Open the original document in the Business Hub.')
    return Response(original[1],media_type='application/pdf',headers={
        'Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff',
        'Content-Disposition':'inline; filename="'+original[0]+'"'})


@router.post('/cases/{ident}/reply-wording')
def reply_wording(req:Request, ident:str):
    actor=admin(req)
    with database(req) as db:
        hit=db.execute('SELECT data FROM cases WHERE id=?',(ident,)).fetchone()
        if not hit:
            raise HTTPException(404,'Inquiry unavailable.')
        row=json.loads(hit[0])
    if row.get('reply_owner') != actor['id'] or not row.get('reply_id'):
        raise HTTPException(403,'Open your own reply draft to revise its wording.')
    if pds_business_mail.load(req,row['reply_id'])['status']!='draft':
        raise HTTPException(409,'Only an editable reply can be rewritten.')
    from app.services.office_email_writing import reply_copy
    info={}
    baseline=suggested_reply(row,req,answer_info=info)
    if info:
        # Never ask a free-form rewrite to reinterpret prices, dates or policy.
        return dict(body=baseline,generated=True,customer_answer=info)
    return reply_copy('pds',row,baseline)


@router.get('/cases/{ident}/conversation')
def conversation(req:Request,ident:str):
    admin(req)
    with database(req) as db:
        found=db.execute('SELECT data FROM cases WHERE id=?',(ident,)).fetchone()
        if not found:raise HTTPException(404,'Inquiry unavailable.')
        return {'messages':pds_mail_threads.timeline(req,db,json.loads(found[0]))}


class InboxFiling(BaseModel):
    version: int = Field(ge=1)
    folder: Literal['Reviewed', 'Trash', 'Inbox']
    related_versions: dict[str, int] = Field(default_factory=dict, max_length=500)


@router.post('/cases/{ident}/filing')
def file_inquiry(req: Request, ident: str, payload: InboxFiling):
    actor = admin(req)
    with database(req) as db:
        db.execute('BEGIN IMMEDIATE')
        versions = {ident: payload.version, **payload.related_versions}
        if ident in payload.related_versions:
            raise HTTPException(422, 'The same inquiry was supplied twice.')
        thread = None
        updated = []
        for case_id, version in versions.items():
            hit = db.execute('SELECT data FROM cases WHERE id=?', (case_id,)).fetchone()
            if not hit:
                raise HTTPException(404, 'Inquiry unavailable.')
            row = json.loads(hit[0])
            if row['version'] != version:
                raise HTTPException(409, 'This conversation changed. Refresh before filing it.')
            key = row.get('thread_key') or case_id
            if thread is not None and key != thread:
                raise HTTPException(409, 'These messages belong to different conversations.')
            thread = key
            if row.get('channel') == 'Phone':
                raise HTTPException(422, 'Use the phone review action for a call.')
            row['inbox_folder'] = payload.folder
            row['version'] += 1
            row['history'].append(dict(at=now(), actor=actor.get('name') or actor['id'],
                                       action='Moved to ' + payload.folder))
            db.execute('UPDATE cases SET data=? WHERE id=?', (json.dumps(row), case_id))
            updated.append(row)
        return updated[0]


class TrashReview(BaseModel):
    version:int
    restore:bool=False


@router.post('/cases/{ident}/trash')
def trash(req:Request,ident:str,payload:TrashReview):
    actor=admin(req)
    with database(req) as db:
        db.execute('BEGIN IMMEDIATE')
        hit=db.execute('SELECT data FROM cases WHERE id=?',(ident,)).fetchone()
        if not hit:raise HTTPException(404,'Case unavailable.')
        row=json.loads(hit[0])
        expected='Trash' if payload.restore else 'Review'
        if row['version']!=payload.version or row['state']!=expected:
            raise HTTPException(409,'This inquiry changed. Refresh and review it again.')
        if row.get('reply_id') and not payload.restore:
            raise HTTPException(409,'This ticket has a reply draft or sent message. Resolve it to keep the correspondence in History.')
        row.update(state='Review' if payload.restore else 'Trash',version=row['version']+1)
        row['history'].append(dict(at=now(),actor=actor.get('name') or actor['id'],
                                   action='Restored inquiry' if payload.restore else 'Moved to Trash'))
        db.execute('UPDATE cases SET data=? WHERE id=?',(json.dumps(row),ident))
        return row


class PaperworkItem(BaseModel):
    version: int
    item: str = Field(max_length=100)
    complete: bool


@router.post('/cases/{ident}/paperwork')
def update_paperwork(req:Request,ident:str,payload:PaperworkItem):
    actor=admin(req)
    with database(req) as db:
        db.execute('BEGIN IMMEDIATE')
        found=db.execute('SELECT data FROM cases WHERE id=?',(ident,)).fetchone()
        if not found:raise HTTPException(404,'Inquiry unavailable.')
        row=json.loads(found[0])
        if row.get('state') not in ('Review','Approved'):
            raise HTTPException(409,'Reopen the inquiry before editing its paperwork.')
        items=(row.get('vendor_onboarding') or {}).get('items',[])
        if payload.item not in items:raise HTTPException(422,'Choose an item on the paperwork list.')
        checked=set(row.get('paperwork_complete',[]))
        if (payload.item in checked)==payload.complete:return read_case(req,row)
        if row['version']!=payload.version:raise HTTPException(409,'This inquiry changed. Reopen it before editing.')
        if payload.complete:checked.add(payload.item)
        else:checked.discard(payload.item)
        row['paperwork_complete']=[item for item in items if item in checked]
        row['version']+=1
        action='Checked' if payload.complete else 'Reopened'
        row['history'].append(dict(at=now(),actor=actor.get('name') or actor['id'],action=f'{action} paperwork · {payload.item}'))
        db.execute('UPDATE cases SET data=? WHERE id=?',(json.dumps(row),ident))
        return read_case(req,row)


class Decision(BaseModel):
    ticket_stamp:str|None=Field(default=None,pattern=r'^[a-f0-9]{64}$')
    link_work_job_id:str=Field(default='',max_length=150)
    accepted_by_office:bool=False
    office_priority:Literal['Routine','Clarify urgency','Priority callback','Immediate review']|None=None
    reply_job_id:str|None=Field(default=None,max_length=120)
    estimate_digest: str | None = Field(default=None,pattern=r'^[a-f0-9]{64}$')
    job_description: str | None = Field(default=None,max_length=20000)
    action: Literal['Save review','Approve job','Approve lead','Approve routing','Approve parts order','Approve schedule','Draft reply','Resolve','Deny','Reopen']
    schedule_day:date|None=None
    version:int
    kind:Kind
    customer:str=Field(max_length=300)
    address:str=Field(max_length=600)
    contact:str=Field(max_length=320)
    scope:str=Field(max_length=8000)
    owner:str=Field(max_length=180)
    intake_reviewed:bool|None=None
    assign_to_me:bool=False
    note:str=Field(max_length=2000)
    phone:str|None=Field(default=None,max_length=100)
    site_contact:str|None=Field(default=None,max_length=200)
    po_number:str|None=Field(default=None,max_length=150)
    vendor_order_number:str|None=Field(default=None,max_length=100)
    bill_number:str|None=Field(default=None,max_length=100)
    amount:str|None=Field(default=None,max_length=30)
    bill_date:str|None=Field(default=None,max_length=10)
    due_date:str|None=Field(default=None,max_length=10)
    acceptance:bool=False
    sender_rule:bool|None=None


@router.post('/cases/{ident}')
def review(req:Request,ident:str,payload:Decision):
    actor=admin(req)
    with database(req) as db:
        db.execute('BEGIN IMMEDIATE')
        found=db.execute('SELECT data FROM cases WHERE id=?',(ident,)).fetchone()
        if not found:raise HTTPException(404,'Case unavailable.')
        row=reading.reminder_case(json.loads(found[0]))
        if row['version']!=payload.version:raise HTTPException(409,'This case changed. Reopen it before saving.')
        if row['state']=='Trash':raise HTTPException(409,'Restore the inquiry before editing it.')
        action=payload.action
        if row['state']!='Review' and action!='Reopen' and not (action=='Draft reply' and row['state'] in ('Approved','Resolved')):raise HTTPException(409,'Reopen this case first.')
        schedule_reply = inbox_reply_action(row) == 'Review requested installation dates'
        contextual=action=='Draft reply' and (pds_customer_answers.cue(row) or pds_reply_drafts.contextual(row)[0])
        direct_reply=action=='Draft reply' and (schedule_reply or contextual or row.get("estimate_review")=="site_visit" or row['kind'] in ('Job status inquiry','Schedule inquiry','Question','Document request'))
        if payload.ticket_stamp and not (payload.reply_job_id or payload.link_work_job_id):
            raise HTTPException(409,'Choose the ticket again before linking.')
        if payload.reply_job_id and (action=='Draft reply' or payload.reply_job_id!=row.get('reply_job_id')):
            candidates=pds_inquiry_jobs.matches(req,row)
            if not direct_reply or not pds_inquiry_jobs.current_choice(candidates,payload.reply_job_id,payload.ticket_stamp):
                raise HTTPException(409,'Reopen the matching tickets before choosing one.')
        if row.get('routing_pending') and not direct_reply and action not in ('Approve routing','Save review','Resolve','Deny','Reopen'):
            raise HTTPException(409,'Approve the inbox destination first.')
        if payload.sender_rule is not None and payload.sender_rule!=row.get('sender_rule',False):
            sender=parseaddr(row['sender'])[1].casefold()
            if '@' not in sender:raise HTTPException(422,'A sender email is required for this rule.')
            if payload.sender_rule:
                db.execute('INSERT OR IGNORE INTO acceptance_rules VALUES(?)',(sender,))
            else:
                db.execute('DELETE FROM acceptance_rules WHERE sender=?',(sender,))
            row['sender_rule']=payload.sender_rule
        if payload.kind!=row['kind'] and action not in ('Approve routing','Resolve','Deny'):
            raise HTTPException(409,'Approve the new inbox destination after changing the message type.')
        if action=='Approve routing' and payload.kind=='Customer purchase order' and not row.get('job_reference'):
            row['job_reference']=read_case(req,row).get('job_reference','')
        if payload.kind!=row['kind']:
            row.pop('inbox_followup',None)
            row['suggested_work']={'Estimate request':'Sales lead','Service request':'Dispatch'}.get(payload.kind,'')
        row.update(payload.model_dump(exclude_none=True,exclude={'version','action','sender_rule','schedule_day','assign_to_me','job_description','estimate_digest','reply_job_id','link_work_job_id','ticket_stamp','accepted_by_office'}))
        if action in ('Save review','Approve routing'):
            row['directory_links']=intake_reading.directory_links(intake_reading.directory_index(req),row)
        if payload.accepted_by_office:
            if action!='Save review' or row['kind']!='Service request' or not (row.get('work_order_review') or {}).get('acceptance_required'):
                raise HTTPException(422,'This intake does not require provider acceptance.')
            row.update(office_accepted_at=now(),office_accepted_by=actor['id'],acceptance=False)
        if payload.link_work_job_id and (action!='Approve job' or row['kind'] not in ('Service request','Work order correspondence') or row.get('job_id')):
            raise HTTPException(422,'Review the open work order before linking a job.')
        if payload.assign_to_me:
            row['owner']=actor.get('name') or actor.get('username') or str(actor['id'])
        if action=='Approve routing' and row['kind']=='Expense receipt' and not row.get('expense_review'):
            row['expense_review']=intake_reading.expense(row['subject'],row['body'],'\n'.join(f.get('excerpt','') for f in row.get('files',[])),row.get('original_sender') or row['sender'])
        if action=='Approve routing':
            row['routing_pending']=False
            target=destination(row['kind'])
            row['lane']='Reception' if target=='Spam' else target
        if row['kind']=='Estimate request' and not row.get('routing_pending') and action in ('Approve routing','Save review','Reopen'):
            row['prepared_estimate']=prepare_estimate(row)
        elif row['kind']!='Estimate request':
            row.pop('prepared_estimate',None)
        if action in ('Approve job','Approve lead','Approve parts order','Approve schedule'):
            estimate = issued_job_scope(req,row)
            if payload.estimate_digest and (not estimate or estimate['digest'] != payload.estimate_digest):
                raise HTTPException(409,'The issued estimate changed. Reopen the job preview.')
            job_scope = row['scope']
            if estimate:
                job_scope = payload.job_description if payload.estimate_digest and payload.job_description is not None else estimate['description']
            linking_update = bool(payload.link_work_job_id and row['kind']=='Work order correspondence')
            if (row['kind'] not in ('Service request','Estimate request') and not linking_update) or (not payload.link_work_job_id and not all(x.strip() for x in (row['customer'],row['address'],job_scope))):
                raise HTTPException(422,'Review the request type, customer, address and scope first.')
            if action=='Approve schedule' and not payload.schedule_day:
                raise HTTPException(422,'Choose the calendar date first.')
            if not row['job_id']:
                estimating_visit = action=='Approve schedule' and row['kind']=='Estimate request' and row.get('estimate_review')=='site_visit'
                fields=dict(kind='sales_lead' if action=='Approve lead' or estimating_visit else 'dispatch',
                            status={'Approve lead':'Sales Lead','Approve schedule':'Scheduled','Approve parts order':'Parts on Order'}.get(action,'Dispatch'),
                            date=payload.schedule_day.isoformat() if action=='Approve schedule' else '',pds_register=True,
                            customer=row['customer'],address=row['address'],job_notes=job_scope,description=job_scope,
                            **({'estimate_number':estimate['number']} if estimate else {}),
                            email=row['contact'],phone=row.get('phone',''),contact=row.get('site_contact',''),po_number=row.get('po_number',''),office_notes='\n'.join(filter(None,[row['note'],'Customer work order '+row['work_order_reference'] if row.get('work_order_reference') else '', 'Check work order acceptance with customer.' if row['acceptance'] else ''])),created_by=actor['id'],created_by_name=actor.get('name') or actor['id'])
                # The reply address can belong to the sender of a forwarded work order.
                fields["site_contact_email"]=""
                if action=='Approve schedule':
                    # Publish the date in both the weekly calendar and the ticket's visit fields.
                    fields["initial_visit"] = dict(employee_ids=[],time="",order="")
                fields["_intake_directory"]=getattr(req.app.state,"crm_store",None)
                try:
                    if payload.link_work_job_id:
                        candidates=[j for j in pds_inquiry_jobs.matches(req,row) if not linking_update or j['reason'] in ('Customer work order','Job number','Purchase order','Document number','Jobsite address')]
                        if not pds_inquiry_jobs.current_choice(candidates,payload.link_work_job_id,payload.ticket_stamp):
                            raise HTTPException(409,'Reopen the possible matches and choose a current job.')
                        job=req.app.state.calendar_store.link_work_order(payload.link_work_job_id,row,actor)
                    else:
                        job=req.app.state.calendar_store.create_job(fields,intake_id='center-'+ident,intake_digest=ident)
                except ValueError as exc:
                    raise HTTPException(422,str(exc)) from exc
                existing={a.get('filename') for a in job.get('attachments',[])}
                files=[]
                for file_id,raw in db.execute('SELECT id,content FROM files WHERE case_id=?',(ident,)):
                    ext='pdf' if raw.startswith(b'%PDF') else 'png' if raw.startswith(b'\x89PNG\r\n\x1a\n') else 'jpg' if raw.startswith(b'\xff\xd8\xff') else ''
                    name='intake-'+file_id+'.'+ext
                    if ext and name not in existing:files.append((name,raw))
                if files:req.app.state.calendar_store.add_job_attachments(job['id'],files)
                row.update(job_id=job['id'],job_number=job['job_number'])
            row['state']='Approved'
        elif action=='Draft reply':
            if row.get('channel')=='Phone' and '@' not in row.get('contact',''):
                raise HTTPException(422,'Use the confirmed callback number or add a verified email address.')
            if row['kind']=='Spam':raise HTTPException(422,'Reclassify this message before drafting a reply.')
            if row['reply_id'] and row.get('reply_owner')!=actor['id']:
                raise HTTPException(409,'Another reviewer already owns the reply for this ticket.')
            if not row['reply_id']:
                defaults=pds_mail_threads.reply_defaults(row,pds_business_mail.approver_address(req))
                answer_info={}
                message=suggested_reply({**row,'reply_job_id':payload.reply_job_id or ''},req,answer_info=answer_info)
                draft=pds_business_mail.Draft(**{**defaults,'cc':';'.join(defaults['cc'])},body=message)
                if direct_reply:
                    if payload.reply_job_id:
                        row.pop('ticket_override',None)
                        row.pop('ticket_detached',None)
                    row.update(routing_pending=False,lane=destination(row['kind']) if schedule_reply or contextual else 'Reception',reply_job_id=payload.reply_job_id or '')
                row['reply_owner']=actor['id']
                row['reply_id']=pds_business_mail.save(req,hashlib.sha256(('reply'+ident).encode()).hexdigest()[:32],draft,case_id=ident,answer_info=answer_info)['id']
        elif action in ('Reopen','Resolve','Deny'):
            row['state']={'Reopen':'Review','Resolve':'Resolved','Deny':'Denied'}[action]
            if row.get('phone_message_id'):
                from app.routers.pds_phone_intake import mark_message
                mark_message(req,row['phone_message_id'],action!='Reopen')
        if row.get('inbox_folder')=='Inbox' and row['state'] not in ('Review','Approved'):
            row.pop('inbox_folder')
        row['version']+=1
        row['history'].append(dict(at=now(),actor=actor.get('name') or actor['id'],action=('Routed to '+target if action=='Approve routing' else action),owner=row['owner']))
        db.execute('UPDATE cases SET data=? WHERE id=?',(json.dumps(row),ident))
    return row


def case_estimates(req,ident):
    admin(req)
    with database(req) as db:
        hit=db.execute('SELECT data FROM cases WHERE id=?',(ident,)).fetchone()
    if not hit:raise HTTPException(404,'Case unavailable.')
    row=json.loads(hit[0])
    docs=[d for d in req.app.state.documents_store.list_documents()
          if d.get('type')=='estimate' and d.get('platform','pds')=='pds'
          and ((row.get('job_id') and row['job_id']==d.get('job_id'))
               or str(d.get('save_key','')).startswith(ident+'-'))]
    return row,docs


@router.get('/cases/{ident}/reply-defaults')
def original_recipients(req:Request,ident:str):
    row,_=case_estimates(req,ident)
    if not row.get('reply_id') or row.get('reply_owner')!=str(admin(req)['id']):
        raise HTTPException(403,'Open your own reply to review its recipients.')
    draft=pds_business_mail.load(req,row['reply_id'])
    defaults=pds_mail_threads.reply_defaults(row,pds_business_mail.approver_address(req),estimate=bool(draft.get('estimate_file')))
    context,_=pds_reply_drafts.contextual(row,req)
    context=pds_customer_answers.cue(row) or context
    if context:defaults['contextual_reply']=context
    from app.services.pds_estimate_replies import reference
    sender = reading.mailbox(row['sender'])[1]
    if (row['kind'] in ('Estimate correspondence','Estimate approval','Work order correspondence')
            and sender and not email_domain_is_office(sender)
            and reference(row['subject'],row.get('body',''))[1]):
        defaults['approval_reply']=suggested_reply({**row,'kind':'Estimate approval'},req)
    return defaults


@router.get('/cases/{ident}/estimates')
def estimates(req:Request,ident:str):
    _,docs=case_estimates(req,ident)
    return {'items':[{'filename':d['filename'],'number':d['number'],'customer':d.get('customer',''),'from_request':str(d.get('save_key','')).startswith(ident+'-')} for d in docs]}


@router.get('/cases/{ident}/bill-preview')
def bill_preview(req:Request,ident:str):
    admin(req)
    with database(req) as db:
        record=db.execute('SELECT data FROM cases WHERE id=?',(ident,)).fetchone()
        if not record:raise HTTPException(404,'Case unavailable.')
        row=json.loads(record[0])
        if row.get('kind')!='Supplier bill' or row['state']!='Review' or row.get('bill_read_version'):
            return {'fields':{},'conflicts':row.get('bill_conflicts',[])}
        _,original,_=reading.forward(row['subject'],row['body'],row['sender'])
        evidence=[row['subject'],email_request_text(original or row['body'])]
        for name,raw in db.execute('SELECT name,content FROM files WHERE case_id=?',(ident,)):
            evidence.append(read_attachment(name,raw,[])[0])
        fields,conflicts=pds_bill_reading.fields('\n'.join(evidence))
        return {'fields':{k:v for k,v in fields.items() if not row.get(k)},'conflicts':conflicts}


@router.post('/cases/{ident}/estimate-draft')
def intake_estimate_draft(req: Request, ident: str, version: int):
    from app.routers.documents import proposal_from_intake
    from app.services import pds_estimate_intake
    admin(req)
    with database(req) as db:
        stored=db.execute('SELECT data FROM cases WHERE id=?',(ident,)).fetchone()
        if not stored:raise HTTPException(404,'Request unavailable.')
        row=json.loads(stored[0])
    if row['version']!=version or row['state']!='Review' or row['kind']!='Estimate request' or row.get('routing_pending'):
        raise HTTPException(409,'Refresh this request before opening the estimate.')
    scope=proposal_from_intake(row.get('scope') or '')
    if not scope or not row.get('customer','').strip():
        raise HTTPException(422,'Enter the customer and proposed work.')
    details=pds_estimate_intake.review_details(req,{'scope':scope,'customer':row['customer'],'address':row.get('address','')})
    # A customer can promise to supply hardware in a separate sentence.
    if re.search(r"\b(?:(?:customer|owner|client)[ -](?:supplied|provided|furnished)|(?:will|shall) (?:supply|provide)|(?:supplied|provided|furnished) by)\b",scope,re.I):
        details['parts']=[]
    else:
        # Only auto-add unique exact models explicitly being supplied. A
        # numeric reference or a part mentioned for adjustment requires review.
        for group in details['parts']:
            group['auto']=False
            clauses=re.split(r'(?<=[.!?])\s+|[;\n]',scope)
            supplying=[line for line in clauses if re.search(r'\b(?:furnish|supply|install|provide)\b',line,re.I) and
                       not re.search(r'\b(?:if|existing|unless|only if|do not|customer|owner)\b',line,re.I) and
                       re.search(r'(?<![\w-])'+re.escape(group['term'])+r'(?![\w-])',line,re.I)]
            group['exact']=bool(group['exact'] and len(supplying)==1)
    return details


@router.get('/cases/{ident}/related-jobs')
def related_jobs(req:Request,ident:str):
    admin(req)
    with database(req) as db:
        saved=db.execute('SELECT data FROM cases WHERE id=?',(ident,)).fetchone()
        if not saved:raise HTTPException(404,'Case unavailable.')
        row=read_case(req,json.loads(saved[0]))
    return {'items':pds_inquiry_jobs.matches(req,row)}


@router.get('/po-jobs')
def search_po_jobs(req:Request,q:str='',case_id:str=''):
    admin(req)
    query=q.strip().casefold()
    if len(query)<2:return {'items':[]}
    keys=('job_number','customer','address','estimate_number','sent_quote_number','po_number','invoice_number','contact','site_contact_name')
    matches=[]
    documents=getattr(req.app.state,'documents_store',None)
    estimate_jobs=set()
    estimate_numbers=set()
    if documents and reading.ESTIMATE.fullmatch(query):
        for doc in documents.list_documents():
            if (doc.get('platform') or 'pds')=='pds' and doc.get('type')=='estimate' and str(doc.get('number') or '').casefold()==query:
                if doc.get('job_id'):
                    estimate_jobs.add(doc['job_id'])
                elif doc.get('job_number'):
                    estimate_numbers.add(doc['job_number'])
    for job in pds_inquiry_jobs.unique_jobs(req.app.state.calendar_store):
        fields=[str(job.get(k) or '').casefold() for k in keys]
        if job['id'] in estimate_jobs or job['job_number'] in estimate_numbers:
            job={**job,'matched_estimate_number':query.upper()}
            fields.append(query)
        if all(term in ' '.join(fields) for term in query.split()):
            matches.append((query not in fields,job))
    matches.sort(key=lambda pair:pair[0])
    result = {'items':[dict(pds_inquiry_jobs.ticket_details(job),matched_estimate_number=job.get('matched_estimate_number','')) for _,job in matches[:30]]}
    if case_id:
        with database(req) as db:
            found = db.execute('SELECT data FROM cases WHERE id=?', (case_id,)).fetchone()
            if not found:
                raise HTTPException(404, 'Inquiry unavailable.')
            case = read_case(req, json.loads(found[0]))
        def clean(value):
            return ' '.join(str(value or '').casefold().split())

        reference = clean(case.get('po_number'))
        customer = clean(case.get('customer'))
        address = clean(case.get('address'))
        job_ref = clean(case.get('job_reference'))
        exact = [job for _, job in matches if reference and clean(job.get('po_number')) == reference]
        if query == reference and len(exact) == 1:
            job = exact[0]
            refs = {clean(job.get(k)) for k in ('job_number','estimate_number','sent_quote_number','matched_estimate_number')}
            if (customer and clean(job.get('customer')) == customer
                    and (not address or clean(job.get('address')) == address)
                    and (not job_ref or job_ref in refs)):
                result['direct_match_id'] = job['id']
    return result


class ApprovalReview(BaseModel):
    send_orders:list[str]=Field(default_factory=list,max_length=50)
    description: str | None = Field(default=None, max_length=20000)
    version:int
    fingerprint:str=Field(pattern=r'^[a-f0-9]{64}$')


def estimate_review(req,db,ident):
    from app.services import pds_estimate_replies as replies
    hit=db.execute('SELECT data FROM cases WHERE id=?',(ident,)).fetchone()
    if not hit:raise HTTPException(404,'Inquiry unavailable.')
    row=json.loads(hit[0])
    if row.get('state')!='Review' or row.get('routing_pending') or row.get('kind')!='Estimate approval':
        raise HTTPException(409,'Route this customer reply to Estimates first.')
    doc,digest=replies.match(req,row)
    plan=replies.work(req,doc,admin(req),billing_po=replies.requested_billing_po(row['body']))
    fields=dict(**plan,number=doc['number'],customer=doc['customer'],address=doc.get('service_address') or doc.get('address') or '',pdf_sha256=digest)
    from app.services import pds_approval_orders
    fields['purchase_orders']=pds_approval_orders.preview(req,plan['job_id'],doc['number'])
    fields['fingerprint']=hashlib.sha256(json.dumps(fields,sort_keys=True).encode()).hexdigest()
    return row,doc,fields


@router.get('/cases/{ident}/estimate-approval')
def preview_estimate_approval(req:Request,ident:str):
    admin(req)
    with database(req) as db:return estimate_review(req,db,ident)[2]


@router.post('/cases/{ident}/estimate-approval')
def record_estimate_approval(req:Request,ident:str,payload:ApprovalReview):
    from app.services import pds_estimate_replies as replies
    from app.services.file_transaction import file_transaction
    actor=admin(req)
    with database(req) as db:
        db.execute('BEGIN IMMEDIATE')
        with file_transaction(req.app.state.documents_store.index_path),file_transaction(req.app.state.calendar_store.path):
            row,doc,plan=estimate_review(req,db,ident)
            if row['version']!=payload.version or plan['fingerprint']!=payload.fingerprint:
                raise HTTPException(409,'The ticket or estimate changed. Review the current version.')
            selected={o["record_id"]:o for o in plan["purchase_orders"] if o["record_id"] in payload.send_orders}
            if set(selected)!=set(payload.send_orders):
                raise HTTPException(409,"Refresh the prepared supplier orders before approval.")
            job=replies.work(req,doc,actor,apply=True,description=payload.description,billing_po=replies.requested_billing_po(row['body']))
            req.app.state.document_approvals_store.set_approval('estimate:'+doc['number'],dict(approved=True,
                approved_at=job.get('approved_at'),estimate_number=doc['number'],filename=doc['filename'],customer=doc['customer']))
            row.update(state='Approved',job_id=job['id'],job_number=job['job_number'],version=row['version']+1,approved_order_sends=list(selected.values()))
            row['history'].append(dict(at=now(),actor=actor.get('name') or actor['id'],action='Recorded approval of '+doc['number']+' on '+job['job_number']))
            db.execute('UPDATE cases SET data=? WHERE id=?',(json.dumps(row),ident))
    if selected:
        return send_approved_orders(req,ident)
    return row


@router.post('/cases/{ident}/send-approved-orders')
def send_approved_orders(req:Request,ident:str):
    from app.services import pds_approval_orders
    admin(req)
    with database(req) as db:
        hit=db.execute("SELECT data FROM cases WHERE id=?",(ident,)).fetchone()
        row=json.loads(hit[0]) if hit else {}
    if row.get("kind")!="Estimate approval" or row.get("state")!="Approved":
        raise HTTPException(409,"Review the customer approval first.")
    for entry in row.get("approved_order_sends",[]):
        if entry.get("delivery")=="Sent":
            continue
        try:
            state=pds_approval_orders.deliver(req,entry)
        except HTTPException as exc:
            state=str(exc.detail)[:250]
        with database(req) as db:
            db.execute("BEGIN IMMEDIATE")
            row=json.loads(db.execute("SELECT data FROM cases WHERE id=?",(ident,)).fetchone()[0])
            match=next((o for o in row.get("approved_order_sends",[]) if o["fingerprint"]==entry["fingerprint"]),None)
            if match and match.get("delivery")!="Sent":
                match["delivery"]=state
                row["version"]+=1
                db.execute("UPDATE cases SET data=? WHERE id=?",(json.dumps(row),ident))
    return row


class CustomerPO(BaseModel):
    ticket_stamp:str|None=Field(default=None,pattern=r'^[a-f0-9]{64}$')
    customer:str|None=Field(default=None,max_length=300)
    address:str|None=Field(default=None,max_length=600)
    scope:str|None=Field(default=None,max_length=8000)
    contact:str|None=Field(default=None,max_length=320)
    site_contact:str|None=Field(default=None,max_length=200)
    phone:str|None=Field(default=None,max_length=100)
    note:str|None=Field(default=None,max_length=2000)
    version:int
    po_number:str=Field(min_length=1,max_length=150)
    job_id:str=Field(default='',max_length=150)


@router.post('/cases/{ident}/customer-po')
def approve_customer_po(req:Request,ident:str,payload:CustomerPO):
    actor=admin(req)
    number=payload.po_number.strip()
    if not number:raise HTTPException(422,'Enter the customer PO number.')
    with database(req) as db:
        db.execute('BEGIN IMMEDIATE')
        found=db.execute('SELECT data FROM cases WHERE id=?',(ident,)).fetchone()
        if not found:raise HTTPException(404,'Inquiry unavailable.')
        row=json.loads(found[0])
        if row['version']!=payload.version or row['state']!='Review' or row.get('routing_pending') or row.get('job_id') or row['kind']!='Customer purchase order':
            raise HTTPException(409,'Review the current customer PO ticket before linking.')
        row.update(payload.model_dump(include={'customer','address','scope','contact','site_contact','phone','note'},exclude_none=True))
        linked={json.loads(raw).get('job_id') for (raw,) in db.execute("SELECT data FROM cases WHERE json_extract(data,'$.thread_key')=? AND json_extract(data,'$.po_number')=? AND id!=?",(row.get('thread_key') or ident,number,ident))}
        linked.discard('');linked.discard(None)
        if linked and (len(linked)!=1 or payload.job_id and payload.job_id not in linked):
            raise HTTPException(409,'This thread is already linked to another job. Open the linked ticket.')
        target=payload.job_id or next(iter(linked),'')
        if payload.ticket_stamp:
            current=[pds_inquiry_jobs.ticket_details(j) for j in req.app.state.calendar_store.list_jobs()
                     if j.get('id')==target and pds_inquiry_jobs.eligible(j)]
            if not payload.job_id or not pds_inquiry_jobs.current_choice(current,target,payload.ticket_stamp):
                raise HTTPException(409,'The ticket changed. Search again and check the current job before linking this PO.')
        if not target:
            if not all(row.get(k,'').strip() for k in ('customer','address','scope')):
                raise HTTPException(422,'Enter the customer, jobsite and requested work to create a job.')
            same=lambda a,b: bool(a and b and ' '.join(a.casefold().split())==' '.join(b.casefold().split()))
            prior=[j.get('job_number') for j in req.app.state.calendar_store.list_jobs() if (j.get('platform') or 'pds')=='pds'
                   and j.get('job_number') and same(j.get('po_number'),number) and same(j.get('customer'),row.get('customer'))
                   and j.get('reception_intake_id')!='center-'+ident]
            if prior:raise HTTPException(409,'This customer PO is already on job '+', '.join(prior)+'. Choose the existing ticket to attach the paperwork.')
        files=[]
        documents=db.execute("""SELECT f.id,f.name,f.content FROM files f JOIN cases c ON c.id=f.case_id
            WHERE c.id=? OR (json_extract(c.data,'$.thread_key')=? AND json_extract(c.data,'$.po_number')=?
            AND json_extract(c.data,'$.kind')='Customer purchase order' AND json_extract(c.data,'$.state') NOT IN ('Trash','Denied'))""",
            (ident,row.get('thread_key') or ident,number))
        for key,name,raw in documents:
            ext='pdf' if raw.startswith(b'%PDF') else 'png' if raw.startswith(b'\x89PNG') else 'jpg' if raw.startswith(b'\xff\xd8') else ''
            if ext:
                files.append(('intake-'+key+'.'+ext,raw))
            elif Path(name).suffix.lower() in {'.htm','.html'}:
                text,_=read_attachment(name,raw,[])
                if text.strip():
                    label=re.sub(r'[^A-Za-z0-9_-]+','-',number)[:60]
                    files.append((f'Customer-PO-{label}-{key}.txt',text.encode('utf-8')))
        try:
            job=req.app.state.calendar_store.apply_customer_po(row,target,number,actor,files,
                directory=getattr(req.app.state,"crm_store",None))
        except ValueError as exc:
            raise HTTPException(422,str(exc)) from exc
        row.update(state='Approved',po_number=number,job_id=job['id'],job_number=job['job_number'],version=row['version']+1)
        row['history'].append(dict(at=now(),actor=actor.get('name') or actor['id'],action=f"Linked PO {number} to job {job['job_number']}"))
        db.execute('UPDATE cases SET data=? WHERE id=?',(json.dumps(row),ident))
        return row


class AttachEstimate(BaseModel):
    version:int
    filename:str=Field(pattern=r'^RE[0-9]+\.pdf$')


@router.post('/cases/{ident}/estimate-attachment')
def attach_estimate(req:Request,ident:str,payload:AttachEstimate):
    row,docs=case_estimates(req,ident)
    if not any(d['filename']==payload.filename for d in docs):
        raise HTTPException(409,'Select a saved estimate linked to this inquiry or job.')
    if row.get('reply_owner')!=str(admin(req)['id']):
        raise HTTPException(403,'Open your reply draft first.')
    draft=pds_business_mail.load(req,row['reply_id'])
    if draft['status']!='draft' or draft['version']!=payload.version:
        raise HTTPException(409,'Reopen the latest draft.')
    path=req.app.state.documents_store.dir/payload.filename
    if not path.is_file():raise HTTPException(404,'Estimate PDF unavailable.')
    raw=path.read_bytes()
    if len(raw)>pds_business_mail.MAX_FILE_BYTES:raise HTTPException(413,'Estimate exceeds the email attachment limit.')
    item=pds_business_mail.files.save(req,draft['id'],payload.filename,raw)
    number=payload.filename[:-4]
    from app.services.pds_mail_signature import SIGN_OFF, signed_text, split_disclosure
    body=split_disclosure(draft['body'])[0].removesuffix('\n\nMoses\nPriority Door Systems').removesuffix('\n\n'+SIGN_OFF)
    if draft.get('estimate_file'):
        previous=draft['estimate_file'][:-4]
        body=body.replace('Please find estimate '+previous+' attached.', 'Please find estimate '+number+' attached.')
    elif not draft['attachments'] and body==split_disclosure(suggested_reply(row))[0].removesuffix('\n\nMoses\nPriority Door Systems'):
        body=f"Thank you for the opportunity to quote this work. Please find estimate {number} attached. Let us know if you have questions or would like to proceed."
    subject=draft['subject']
    if draft.get('estimate_file') and draft['estimate_file']!=payload.filename:
        previous=draft['estimate_file'][:-4]
        subject=subject.replace(previous,number)
        body=body.replace('“Approved '+previous+'”','“Approved '+number+'”')
    if 'To approve this estimate' not in body:body+=f'\n\nTo approve this estimate, reply “Approved {number}”.'
    cc=draft['cc']
    if not draft.get('estimate_file'):
        from app.services.moses_email_transport import merged_cc
        from app.services.pds_mail_signature import DEPARTMENTS
        cc=merged_cc(draft['to'],cc,[DEPARTMENTS['estimate']])
    return pds_business_mail.save(req,draft['id'],pds_business_mail.Draft(version=payload.version,
        to=';'.join(draft['to']),cc=';'.join(cc),subject=subject,body=signed_text(body, 'estimate'),attachment_ids=[a['id'] for a in draft['attachments'] if a['filename'] not in (draft.get('estimate_file'),payload.filename)]+[item['id']]),
        estimate_file=payload.filename)


class BillReview(BaseModel):
    order_version:str=Field(default='',max_length=64)
    version:int
    order_id:str=Field(min_length=1,max_length=150)
    vendor_order_number:str=Field(default='',max_length=100)
    bill_number:str=Field(min_length=1,max_length=100)
    amount:str=Field(pattern=r'^\d{1,9}(\.\d{1,2})?$')
    due_date:str=Field(default='',max_length=10)
    bill_date:str=Field(max_length=10)
    file_id:str=Field(default='',max_length=50)


class ExistingBill(BaseModel):
    version:int
    bill_id:str=Field(min_length=1,max_length=160)


@router.post('/cases/{ident}/link-bill')
def link_bill(req:Request,ident:str,payload:ExistingBill):
    from app.routers import accounting_ledger as ledger
    actor=admin(req)
    ledger.guard(req,'pds')
    with database(req) as db:
        db.execute('BEGIN IMMEDIATE')
        found=db.execute('SELECT data FROM cases WHERE id=?',(ident,)).fetchone()
        if not found:raise HTTPException(404,'Case unavailable.')
        row=json.loads(found[0])
        if row.get('routing_pending') or row['state']!='Review' or row['version']!=payload.version or row['kind']!='Supplier bill':
            raise HTTPException(409,'Refresh and review the supplier bill first.')
        bill=next((b for b in ledger.listing('pds','bills',req)['items'] if b['id']==payload.bill_id and b.get('status')!='Voided'),None)
        if not bill:raise HTTPException(404,'Supplier bill unavailable.')
        row.update(state='Approved',bill_id=bill['id'],po_number=bill.get('po_number') or row.get('po_number',''),version=row['version']+1)
        row['history'].append(dict(at=now(),actor=actor.get('name') or actor['id'],action='Linked existing supplier bill '+str(bill.get('bill_number') or bill['id'])))
        db.execute('UPDATE cases SET data=? WHERE id=?',(json.dumps(row),ident))
    return row


@router.post('/cases/{ident}/supplier-bill')
def record_bill(req:Request,ident:str,payload:BillReview):
    from datetime import date
    from tempfile import TemporaryDirectory
    from app.routers import accounting_ledger as ledger, pds_purchase_orders as orders
    actor=admin(req)
    ledger.guard(req,'pds')
    with database(req) as db:
        db.execute('BEGIN IMMEDIATE')
        found=db.execute('SELECT data FROM cases WHERE id=?',(ident,)).fetchone()
        if not found:raise HTTPException(404,'Case unavailable.')
        row=json.loads(found[0])
        if row.get('routing_pending') or row['state']!='Review' or row['version']!=payload.version or row['kind']!='Supplier bill':
            raise HTTPException(409,'Refresh and review the supplier bill first.')
        from app.services import pds_po_review
        selected=pds_po_review.selected(orders.list_orders(req,payables=True)['items'],payload.order_id,payload.order_version)
        try:
            date.fromisoformat(payload.bill_date)
            if payload.due_date:date.fromisoformat(payload.due_date)
        except ValueError:
            raise HTTPException(422,'Check the bill and due dates.')
        data=dict(supplier=selected.get('vendor') or selected.get('supplier'),po_id=selected['id'],po_number=selected['po_number'],
                  bill_number=payload.bill_number.strip(),amount=payload.amount,bill_date=payload.bill_date,
                  due_date=payload.due_date,vendor_order_number=payload.vendor_order_number.strip(),moses_case=ident)
        previous=next((b for b in ledger.listing('pds','bills',req)['items'] if b.get('moses_case')==ident),None)
        if previous:
            bill=previous
        else:
            with TemporaryDirectory() as folder:
                original=None
                if payload.file_id:
                    source=db.execute('SELECT name,content FROM files WHERE id=? AND case_id=?',(payload.file_id,ident)).fetchone()
                    if not source:raise HTTPException(404,'Original attachment unavailable.')
                    raw=source[1]
                    ext='pdf' if raw.startswith(b'%PDF') else 'png' if raw.startswith(b'\x89PNG\r\n\x1a\n') else 'jpg' if raw.startswith(b'\xff\xd8\xff') else ''
                    if not ext:raise HTTPException(422,'Select a PDF, PNG or JPEG original.')
                    Path(folder,'original').write_bytes(raw)
                    original=({'name':Path(source[0]).stem[:120]+'.'+ext},Path(folder))
                bill=ledger._create('pds','bills',req,data,original=original)['item']
        row.update({key:bill.get(key,data[key]) for key in ('po_number','bill_number','vendor_order_number','amount','bill_date','due_date')})
        row.update(state='Approved',bill_id=bill['id'],version=row['version']+1)
        row['history'].append(dict(at=now(),actor=actor.get('name') or actor['id'],action='Recorded bill '+bill['bill_number']))
        db.execute('UPDATE cases SET data=? WHERE id=?',(json.dumps(row),ident))
    return row


@router.post('/manual')
async def upload_manual(req:Request):
    actor=admin(req)
    from starlette.datastructures import UploadFile
    async with req.form(max_files=8,max_fields=4,max_part_size=120000) as form:
        try:
            item=Input(**{k:form.get(k,'') for k in ('lane','sender','subject','body')})
        except ValueError:
            raise HTTPException(422,'Choose an inbox and enter a subject.')
        files=[];used=0
        for file in form.getlist('files'):
            if not isinstance(file,UploadFile):raise HTTPException(422,'Invalid attachment.')
            raw=await file.read(LIMIT-used+1);used+=len(raw)
            if used>LIMIT:raise HTTPException(413,'Attachments exceed 8 MB.')
            files.append((Path(file.filename or 'Attachment').name[:180],raw))
    return await run_in_threadpool(enter_original,req,actor,item,files)


class TrackingReview(BaseModel):
    order_version:str=Field(default='',max_length=64)
    slip_file_id:str=Field(default='',max_length=150)
    version:int
    order_id:str=Field(min_length=1,max_length=150)
    tracking:str=Field(default='',max_length=160)


@router.post('/cases/{ident}/tracking')
def record_tracking(req:Request,ident:str,payload:TrackingReview):
    from app.routers import accounting_ledger as ledger, pds_purchase_orders as orders
    from app.services.doorks_po_lock import po_write_lock
    actor=admin(req)
    ledger.guard(req,'pds')
    tracking=payload.tracking.strip()
    from app.services import pds_po_review
    reviewed=pds_po_review.selected(orders.list_orders(req,payables=True)['items'],payload.order_id,payload.order_version,tracking)
    with database(req) as db:
        db.execute('BEGIN IMMEDIATE')
        found=db.execute('SELECT data FROM cases WHERE id=?',(ident,)).fetchone()
        if not found:raise HTTPException(404,'Case unavailable.')
        row=json.loads(found[0])
        if row.get('routing_pending') or row['state']!='Review' or row['version']!=payload.version or row['kind'] not in ('Shipment','Order confirmation','Will-call pickup'):
            raise HTTPException(409,'Refresh and review the shipment first.')
        if row.get('pickup_pending') and tracking:
            raise HTTPException(422,'This will-call notice does not confirm a carrier shipment.')
        original=None
        if payload.slip_file_id:
            from app.routers import receipts
            original=db.execute("SELECT name,content FROM files WHERE id=? AND case_id=?",(payload.slip_file_id,ident)).fetchone()
            if not original or Path(original[0]).suffix.lower() not in receipts.ALLOWED or len(original[1])>receipts.MAX_SIZE:
                raise HTTPException(422,"Choose an original packing slip from this message.")
        def file_original(order):
            if not original:
                return
            details=dict(document_type="Packing Slip",moses_case=ident,po_number=order["po_number"],linked_order_id=order["id"],
                         source_file_id=payload.slip_file_id,amount=0,expense_lines=[],employee=actor.get("name") or actor["id"],
                         date=now()[:10],vendor=order.get("vendor") or order.get("supplier",""),uploaded_by_id=actor["id"],
                         authorization_status="Pending Authorization",notes="",category="Other",receipt_number="",card_last4="")
            slip=receipts.save_moses_receipt(req,details,original)
            row.update(packing_slip_id=slip["id"],job_id=slip.get("job_id",""),job_number=slip.get("job_number",""))

        if payload.order_id.startswith('qbpo-'):
            order=reviewed
            file_original(order)
        else:
            with po_write_lock(req,'pds'), orders._lock:
                path,_=orders._paths(req,create=False)
                items=orders._read(path,[])
                order=pds_po_review.locked_selection(items,reviewed,tracking)
                if tracking and order.get("tracking_number") not in (None, "", tracking):
                    known = tracking in (order.get("shipment_notices") or {})
                    same_po = str(row.get("po_number") or "").strip().casefold() == order["po_number"].casefold()
                    if not known and not same_po:
                        raise HTTPException(409, "Different tracking is already linked. Verify the PO number before adding another package.")
                file_original(order)
                if tracking:
                    from app.services.pds_shipment_tracking import record_notice
                    first_notice = not order.get("shipment_notices")
                    if (first_notice and row["kind"]=="Shipment" and order.get("job_id")
                            and str(order.get("status") or "").casefold() in {"ordered","submitted","draft"}
                            and str(order.get("received_status") or "").casefold()!="received"):
                        order["shipment_dispatch_pending"] = ident
                    record_notice(order, row, tracking)
                    order.update(updated_at=now(), updated_by=actor.get("name") or actor["id"], updated_by_id=actor["id"])
                    orders._write(path,items)
                    if order.get("shipment_dispatch_pending")==ident:
                        from app.services.pds_sent_orders import advance_dispatch
                        advance_dispatch(req, order, eligible={"dispatch","new","approved","quote sent"})
                        order.pop("shipment_dispatch_pending")
                        orders._write(path,items)
        if row.pop('packing_source',None):
            # The reviewed order now supplies the link. Drop the provisional suggestion.
            row.pop('ticket_override',None)
            row.pop('auto_reason',None)
        row.update(state='Approved',order_id=order['id'],po_number=order['po_number'],tracking=tracking,version=row['version']+1)
        row['history'].append(dict(at=now(),actor=actor.get('name') or actor['id'],action=('Updated tracking on ' if tracking else 'Linked purchase order ')+order['po_number']))
        db.execute('UPDATE cases SET data=? WHERE id=?',(json.dumps(row),ident))
    return row


class PhoneNote(BaseModel):
    request_id: UUID
    caller: str = Field(min_length=1,max_length=160)
    callback: str = Field(max_length=35)
    company: str = Field(default='',max_length=200)
    address: str = Field(default='',max_length=400)
    message: str = Field(min_length=3,max_length=1800)


def phone_case(req,source,fields,job=None):
    caller=fields['contact']
    text=fields.get('message') or fields['job_notes']
    company=fields.get('customer','')
    subject='Call · '+(company or caller)+' · '+text.splitlines()[0][:95]
    content=Input(sender=caller,subject=subject,body=text)
    metadata=dict(channel='Phone',site_contact=caller,phone=fields['phone'],contact='',customer=company,
                  address=fields.get('address',''),scope=text,triage=intake_reading.triage(text))
    if source.startswith('pds-phone-message-'):metadata['phone_message_id']=source.removeprefix('pds-phone-message-')
    if job:
        kind='Estimate request' if job['kind']=='sales_lead' else 'Service request'
        metadata.update(job_id=job['id'],job_number=job['job_number'],kind=kind,lane=destination(kind),
                        routing_pending=False,suggested_work='',state='Review',phone_job_created=True)
    return store(req,content,source,auto_route=True,mail=metadata)


@router.post('/phone-note')
def phone_note(req:Request,payload:PhoneNote):
    admin(req)
    from app.routers.pds_phone_intake import Intake
    try:
        phone=Intake.callback_number(payload.callback)
    except ValueError as exc:
        raise HTTPException(422,'Enter a callback number.') from exc
    if not payload.caller.strip() or not payload.message.strip():
        raise HTTPException(422,'Enter the caller and their request.')
    return {'id':phone_case(req,'office-call-'+str(payload.request_id),dict(contact=payload.caller.strip(),phone=phone,
                            message=payload.message.strip(),customer=payload.company.strip(),address=payload.address.strip()))}


@router.get('/assigned')
def assigned_cases(req:Request):
    actor=access.office(req)
    owner=actor.get('name') or actor.get('username') or str(actor['id'])
    with database(req) as db:
        cases=db.execute("""SELECT id,json_extract(data,'$.subject'),json_extract(data,'$.lane') FROM cases
                 WHERE json_extract(data,'$.owner')=? AND json_extract(data,'$.state')='Review'
                 ORDER BY rowid DESC""",(owner,)).fetchall()
    if not access.unlocked(req):return {'items':[],'locked':True,'count':len(cases)}
    return {'items':[dict(id=i,subject=s,lane=lane) for i,s,lane in cases]}


class ExpenseDraft(BaseModel):
    version:int
    vendor:str=Field(default='',max_length=180)
    date:dates.date|None=None
    amount:str=Field(default='',pattern=r'^(?:\d{1,8}(?:\.\d{1,2})?)?$')
    category:str=Field(default='',max_length=100)
    employee:str=Field(default='',max_length=150)
    card_last4:str=Field(default='',pattern=r'^(?:\d{4})?$')
    receipt_number:str=Field(default='',max_length=120)
    job_number:str=Field(default='',max_length=80)
    po_number:str=Field(default='',max_length=80)
    notes:str=Field(default='',max_length=2000)
    lines:list[dict]=Field(default_factory=list,max_length=250)
    file_id:str=Field(default='',max_length=80)


class ExpenseReview(ExpenseDraft):
    vendor:str=Field(min_length=1,max_length=180)
    date:dates.date
    amount:str=Field(pattern=r'^\d{1,8}(?:\.\d{1,2})?$')
    category:str=Field(min_length=1,max_length=100)
    payment_confirmed:Literal[True]


@router.post('/cases/{ident}/expense-draft')
def save_expense_draft(req:Request,ident:str,payload:ExpenseDraft):
    from app.routers import accounting, receipts
    actor=admin(req)
    accounting.require_office(req)
    with database(req) as db:
        db.execute('BEGIN IMMEDIATE')
        found=db.execute('SELECT data FROM cases WHERE id=?',(ident,)).fetchone()
        if not found:raise HTTPException(404,'Inquiry unavailable.')
        row=json.loads(found[0])
        if row.get('routing_pending') or row['state']!='Review' or row['kind']!='Expense receipt' or row['version']!=payload.version:
            raise HTTPException(409,'Refresh the expense before saving.')
        if payload.file_id and not any(f['id']==payload.file_id for f in row['files']):
            raise HTTPException(422,'Choose an attachment from this inquiry.')
        draft=payload.model_dump(exclude={'version','lines'},mode='json')
        draft['lines']=receipts.expenses.lines(payload.lines)
        db.execute('CREATE TABLE IF NOT EXISTS expense_drafts(case_id TEXT PRIMARY KEY,data TEXT NOT NULL)')
        db.execute('INSERT OR REPLACE INTO expense_drafts VALUES(?,?)',(ident,json.dumps(draft)))
        row['version']+=1
        row['history'].append(dict(at=now(),actor=actor.get('name') or actor['id'],action='Saved expense details for review'))
        db.execute('UPDATE cases SET data=? WHERE id=?',(json.dumps(row),ident))
    return {'version':row['version']}


@router.post('/cases/{ident}/expense')
def record_expense(req:Request,ident:str,payload:ExpenseReview):
    from app.routers import receipts, accounting
    actor=admin(req)
    accounting.require_office(req)
    with database(req) as db:
        db.execute('BEGIN IMMEDIATE')
        found=db.execute('SELECT data FROM cases WHERE id=?',(ident,)).fetchone()
        if not found:raise HTTPException(404,'Inquiry unavailable.')
        row=json.loads(found[0])
        if row.get('expense_id') and row['state']=='Approved':return row
        if row.get('routing_pending') or row['state']!='Review' or row['kind']!='Expense receipt' or row['version']!=payload.version:
            raise HTTPException(409,'Refresh the expense before saving.')
        details=payload.model_dump(exclude={'version','payment_confirmed','file_id','lines'},mode='json')
        details.update(expense_lines=receipts.expenses.lines(payload.lines,payload.amount),amount=receipts.expenses.cents(payload.amount)/100,
                       moses_case=ident,document_type='Receipt',authorization_status='Pending Authorization',
                       uploaded_by_id=str(actor['id']),customer='',stock_reference='')
        if not details['vendor'].strip() or not details['category'].strip() or details['amount']<=0:
            raise HTTPException(422,'Confirm the merchant, category and positive amount paid.')
        if payload.file_id:
            original=db.execute('SELECT name,content FROM files WHERE id=? AND case_id=?',(payload.file_id,ident)).fetchone()
            if not original or Path(original[0]).suffix.lower() not in receipts.ALLOWED:
                raise HTTPException(422,'Choose an original receipt image or PDF from this inquiry.')
        else:
            original=('Reviewed expense.txt',('\n'.join(f'{k}: {v}' for k,v in details.items() if k in
                ('vendor','date','amount','category','employee','card_last4','receipt_number','job_number','po_number','notes'))+
                '\nSource inquiry: '+ident).encode())
        if details['job_number']:
            matches=[j for j in req.app.state.calendar_store.list_jobs() if (j.get('platform') or 'pds')=='pds' and
                     (j.get('job_number') or '').casefold()==details['job_number'].strip().casefold()]
            if len(matches)==1:details.update(job_id=matches[0]['id'],customer=matches[0].get('customer') or '')
        if details['po_number']:
            from app.routers import pds_purchase_orders
            matches=[o for o in pds_purchase_orders.list_orders(req,payables=True)['items']
                     if (o.get('po_number') or '').casefold()==details['po_number'].strip().casefold()]
            if len(matches)==1:details['po_id']=matches[0]['id']
        saved=receipts.save_moses_receipt(req,details,original)
        row.update(state='Approved',expense_id=saved['id'],version=row['version']+1)
        row['history'].append(dict(at=now(),actor=actor.get('name') or actor['id'],action='Filed in Accounting receipts'))
        db.execute('UPDATE cases SET data=? WHERE id=?',(json.dumps(row),ident))
    return row


@router.get('/directory/{entity}/{record_id}')
def directory_activity(req:Request,entity:Literal['customer','contact'],record_id:str):
    admin(req)
    lookup=intake_reading.directory_index(req)
    result=[]
    with database(req) as db:
        cases=db.execute("SELECT data FROM cases WHERE json_extract(data,'$.state') NOT IN ('Trash','Denied') ORDER BY rowid DESC")
        for (raw,) in cases:
            r=json.loads(raw)
            links=r.get('directory_links') or intake_reading.directory_links(lookup,r)
            if links.get(entity+'_id')==record_id:
                result.append({k:r.get(k) for k in ('id','subject','kind','lane','state','channel','created')})
    return {'items':result}


@router.get('/cases/{ident}/expense-preview')
def expense_preview(req:Request,ident:str):
    from app.routers import accounting,receipts
    admin(req)
    accounting.require_office(req)
    with database(req) as db:
        found=db.execute('SELECT data FROM cases WHERE id=?',(ident,)).fetchone()
        db.execute('CREATE TABLE IF NOT EXISTS expense_drafts(case_id TEXT PRIMARY KEY,data TEXT NOT NULL)')
        draft=db.execute('SELECT data FROM expense_drafts WHERE case_id=?',(ident,)).fetchone()
    if not found:raise HTTPException(404,'Inquiry unavailable.')
    row=json.loads(found[0])
    if row['kind']!='Expense receipt':raise HTTPException(409,'Review the expense classification first.')
    expense={**(row.get('expense_review') or {}),**(json.loads(draft[0]) if draft else {})}
    last4=expense.get('card_last4')
    if last4 and not expense.get('employee'):
        items=receipts._load(receipts._paths(req)[1])
        people={r['employee'].strip() for r in items if not r.get('deleted_at') and r.get('authorization_status')=='Authorized'
                and r.get('card_last4')==last4 and r.get('employee','').strip()}
        if len(people)==1:expense['employee_hint']=people.pop()
    return expense



class FilingVersion(BaseModel):
    version:int


@router.post('/cases/{ident}/undo-shipment')
def undo_shipment(req:Request,ident:str,payload:FilingVersion):
    from app.services.moses_mail_actions import undo
    actor=admin(req)
    if req.state.auth_role!='office_admin':
        raise HTTPException(403,'Office Admin required to restore tracking.')
    return undo(req,ident,payload.version,actor['id'])


@router.post('/cases/{ident}/retract-filing')
def retract_filing(req:Request,ident:str,payload:FilingVersion):
    from app.routers import accounting
    from app.services.mail_finance import retract
    actor=admin(req)
    accounting.require_office(req)
    if req.state.auth_role!='office_admin':raise HTTPException(403,'Office Admin required to reverse an accounting filing.')
    return retract(req,'pds',ident,payload.version,actor['id'])


def statement_source(db, ident, file_id):
    found=db.execute('SELECT data FROM cases WHERE id=?',(ident,)).fetchone()
    file=db.execute('SELECT name,content FROM files WHERE case_id=? AND id=?',(ident,file_id)).fetchone()
    if not found or not file:
        raise HTTPException(404,'Statement attachment unavailable.')
    row=json.loads(found[0])
    if row.get('kind')!='Financial statement' or row.get('state')!='Review':
        raise HTTPException(409,'Reopen the financial statement in the inbox to review it.')
    return row,file


@router.post('/cases/{ident}/statement/{file_id}/preview')
async def preview_statement(req:Request,ident:str,file_id:str):
    from fastapi import UploadFile
    from io import BytesIO
    from app.routers import accounting
    admin(req)
    accounting.require_office(req)
    with database(req) as db:
        row,(name,raw)=statement_source(db,ident,file_id)
    result=await accounting.extract('statements',req,UploadFile(BytesIO(raw),filename=name))
    fields=result['fields']
    if not fields.get('transactions'):
        raise HTTPException(422,'No charges could be read. Review the original file.')
    fields['issuer']=fields.get('issuer') or (row.get('statement_portal') or {}).get('name','')
    packed=json.dumps(fields,sort_keys=True)
    token=hashlib.sha256(packed.encode()).hexdigest()
    with database(req) as db:
        db.execute('CREATE TABLE IF NOT EXISTS statement_previews(case_id TEXT,file_id TEXT,version INTEGER,token TEXT,fields TEXT,PRIMARY KEY(case_id,file_id))')
        db.execute('INSERT OR REPLACE INTO statement_previews VALUES(?,?,?,?,?)',(ident,file_id,row['version'],token,packed))
    return dict(fields=fields,version=row['version'],token=token)


class StatementApproval(FilingVersion):
    token:str=Field(pattern=r'^[0-9a-f]{64}$')


@router.post('/cases/{ident}/statement/{file_id}/approve')
def approve_statement(req:Request,ident:str,file_id:str,payload:StatementApproval):
    from app.routers import accounting
    from app.services import mail_finance
    actor=admin(req)
    accounting.require_office(req)
    with database(req) as db:
        db.execute('BEGIN IMMEDIATE')
        row,(name,raw)=statement_source(db,ident,file_id)
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='statement_previews'").fetchone():
            raise HTTPException(409,'Review the statement before filing.')
        saved=db.execute('SELECT fields FROM statement_previews WHERE case_id=? AND file_id=? AND version=? AND token=?',
                         (ident,file_id,payload.version,payload.token)).fetchone()
        if row['version']!=payload.version or not saved:
            raise HTTPException(409,'The statement changed. Review the current charges.')
        record,created=mail_finance.save_pds_statement(req,ident,name,raw,json.loads(saved[0]))
        filing=dict(record=record,created=created,collection='statements',approved_by=actor['id'])
        mail_finance.snapshot(req,'pds',filing)
        row.update(state='Approved',lane='Accounting',routing_pending=False,version=row['version']+1,statement_id=record,auto_filing=filing)
        row['history'].append(dict(at=now(),actor=actor.get('name') or actor['id'],action='Approved statement for Accounting'))
        db.execute('UPDATE cases SET data=? WHERE id=?',(json.dumps(row),ident))
        db.execute('DELETE FROM statement_previews WHERE case_id=?',(ident,))
        return dict(record=record,created=created)


@router.post('/cases/{ident}/office-example')
def office_example(req:Request,ident:str,payload:FilingVersion):
    actor=admin(req)
    with database(req) as db:
        db.execute('BEGIN IMMEDIATE')
        hit=db.execute('SELECT data FROM cases WHERE id=?',(ident,)).fetchone()
        if not hit:
            raise HTTPException(404,'Message unavailable.')
        row=json.loads(hit[0])
        if (row.get('version')!=payload.version or row.get('mail_trust')!='office'
                or not row.get('forwarded_by') or row.get('original_sender') or row.get('kind')=='Spam'
                or row.get('inbox_folder')=='Trash' or row.get('state') in ('Trash','Denied')):
            raise HTTPException(409,'Reopen a verified office forward with missing sender details.')
        if not row.get('office_example'):
            first=re.split(r'(?im)^\s*(?:from:|on .{1,220} wrote:|>+|--+original message|begin forwarded message:)',row.get('body',''),1)[0].strip()
            if not 5<=len(first.split()) or len(first)>4000:
                raise HTTPException(422,'Forward a short office reply with its From line.')
        row.update(office_example=not row.get('office_example'),example_reviewer=actor['id'],version=payload.version+1)
        db.execute('UPDATE cases SET data=? WHERE id=?',(json.dumps(row),ident))
    return {'included':row['office_example']}


@router.get('/reply-style')
def office_reply_style(req:Request):
    admin(req)
    from app.services import pds_reply_style
    with database(req) as db:
        return pds_reply_style.summary(db)


from app.services import pds_ticket_mail
router.include_router(pds_ticket_mail.router)
