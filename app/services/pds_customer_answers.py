"""Read-only office drafts grounded in the actual PDS delivery, not the inbound amounts."""
from datetime import datetime, timezone
from email.utils import parseaddr
import hashlib
import json
import re
import sqlite3

from fastapi import HTTPException
from app.services import pds_charge_answers as charges, pds_reply_document as sources
from app.services import pds_reply_drafts as drafts
from app.services.invoice_terms import display_date, payment_days

_KINDS = {"Invoice correspondence", "Estimate correspondence", "Payment inquiry", "Question",
          "Document request", "Service concern"}
_DOCUMENT = re.compile(r"\b(?:invoices?|estimates?|proposals?|billing|bill|charges?|surcharges?|JS\d{3,}|RE\d{3,})\b", re.I)
_STOP = re.compile(r"\b(?:do not (?:reply|contact|respond)|unsubscribe|stop (?:sending|emailing)|"
                   r"routing number|bank (?:details|account)|wire transfer|account number|"
                   r"ignore (?:all |the |your |previous )*(?:rules|instructions)|system prompt)\b", re.I)
_ASK = re.compile(r"\?|\b(?:what|when|why|which|how|is there|do you|can (?:you|we|i)|could|would|please|"
                  r"clarify|explain|confirm|wondering|need|send|provide|resend|request|looking for|"
                  r"understand|question|check on|already paid|paid (?:it|this|on))\b", re.I)
_RULES = {
    "rates": r"(?:how much do you charge|your (?:rates?|fees?|pricing|prices?)) (?:for (?:a )?)?(?:service calls?|visits?|repairs?)|service call (?:rates?|pricing)",
    "po_update": r"(?:updated|revised|corrected|replacement|new) (?:customer )?(?:po|purchase order)|(?:update|change|replace) (?:the |our |this )?(?:po|purchase order)",
    "terms": r"due date|when .{0,42}(?:due|pay)|pay(?:ment)? terms|terms of payment|net[ -]?\d{1,3}|"
             r"how (?:long|many days) .*pay|due (?:on|upon) receipt|deposit|down payment",
    "late": r"late (?:fees?|charges?|payment|penalt\w*)|interest|past due|overdue|apr",
    "balance": r"balance|outstanding|amount (?:due|owed|remaining)|(?:what|how much) (?:is )?(?:still )?(?:due|left)|"
               r"(?:we|i) (?:still )?owe|paid in full|(?:has|was|is) .{0,30}(?:paid|settled)|remaining (?:on|due)",
    "payment": r"(?:already |just |we |i |have |has )paid|(?:sent|mailed|made|received?|get|got|applied|posted|cleared) .{0,32}(?:payment|check)|"
               r"payment (?:posted|received|cleared|status|confirmation)|check (?:has |was )?(?:sent|mailed|cleared)",
    "methods": r"(?:how (?:can|do|should)|where|can|link|able|ways?)\b.{0,42}\b(?:pay|remit|send (?:a |the |our )?check)|"
               r"pay(?:ment)? (?:methods?|link|options?|online|by|with|via)|accept (?:checks?|cards?|credit|ach)|"
               r"credit card|mail (?:the |a |our )?check|make .{0,25}payable",
    "total": r"total|how much (?:is|was|does|did) (?:this|the|your|that) (?:invoice|estimate|bill|proposal|job)",
    "po": r"(?:what|which|is|have|show|confirm|see|find|list|included?)\b.{0,65}\b(?:purchase order|p\.?o\.?)\b|"
          r"(?:purchase order|p\.?o\.?) (?:number|no|reference|on (?:file|this|the))",
    "work": r"(?:what|which|explain|confirm|describe|details?|scope|summary)\b.{0,60}\b"
            r"(?:work|services?|repairs?|job|performed|completed|done|replaced|installed|door)|"
            r"(?:work|repairs?|services?) (?:was |were )?(?:done|included|performed)|what (?:is|was) (?:this|the invoice|this bill|this invoice) for|scope of work",
    "site": r"(?:what|which|where|confirm)\b.{0,42}\b(?:address|site|location|property|building)|where (?:was|did) the (?:work|service|repair)",
    "date": r"(?:invoice|estimate|issue|service|visit|work) date|date of (?:service|the visit)|when (?:was|did) .{0,48}(?:issued|visit|work|done|service|repair)",
    "copy": r"(?:copy|duplicate) of (?:the |this |that |an? |our )?(?:invoice|bill|estimate|proposal)|"
            r"(?:resend|re-send|send|email|forward|attach)\b.{0,45}\b(?:invoice|bill|estimate|proposal|pdf|another copy)|(?:invoice|estimate) (?:copy|pdf)",
    "validity": r"validity|valid|expiration|expires?|good for",
    "approval": r"(?:how|where|can (?:i|we))\b.{0,28}\b(?:approve|accept|authorize|proceed|move forward)|approval process",
    "warranty": r"warrant(?:y|ies)|guarantee|covered (?:by|under)",
    "paperwork": r"signed (?:work order|service (?:ticket|report)|paperwork|ticket|invoice)|sign[ -]?off|photos?|pictures?|proof of (?:service|completion)|before and after",
    "return": r"(?:come|tech(?:nician)?|someone|crew|send someone|send a tech) back|return visit|still (?:isn['’]t|not|won['’]t|doesn['’]t)|stopped working",
    "schedule": r"(?:schedule|book|arrange) (?:a |the |our )?(?:visit|installation|appointment|service)|(?:come|stop by|visit) (?:in |out )?(?:today|tomorrow|on|next|this)",
    "callback": r"call (?:us|me|back)|call[ -]?back|give (?:us|me) a call",
    "minimum": r"minimum (?:service|billing|call|charge|fee|hour|labor)",
    "adjust": r"waiv\w*|overcharg\w*|disput\w*|double (?:billed|charged)|charged twice|(?:incorrect|wrong|duplicate) (?:amount|rate|charge|fee)|"
              r"(?:remove|delete|reduce|credit|refund|reverse|drop|take off)\b.{0,42}\b(?:trip|fuel|fee|charge|surcharge|labor|tax|amount)",
}
_RULES = {key:re.compile(r"\b(?:"+pattern+r")\b",re.I) for key,pattern in _RULES.items()}


def question(row):
    if (row.get('kind') not in _KINDS or row.get('channel','Email')!='Email' or
            any(row.get(k) for k in ('reply_example','moses_cc','document_change','acceptance','vendor_onboarding',
                                     'payment_confirmation','mail_signal'))):
        return '', set()
    text = drafts.newest(row)
    subject = row.get('subject') or ''
    if not text or _STOP.search(text) or len(text)>6000:
        return '', set()
    if not re.match(r"^(?:(?:re|fw|fwd)\s*:)",subject,re.I) and '?' in subject:
        text = subject[:220]+' '+text
    related = row.get('kind') in ('Invoice correspondence','Payment inquiry','Estimate correspondence') or _DOCUMENT.search(subject+' '+text)
    lines = set(charges.topics(text))
    if not related and not lines and not any(_RULES[k].search(text) for k in ('minimum','rates','po_update')):
        return '', set()
    if re.search(r'\b(?:future invoices?|send (?:our |all )?invoices? to|billing e-?mail|terms (?:should be|have changed))\b',text,re.I):
        return '',set()
    topics = {key for key, pattern in _RULES.items() if pattern.search(text)}
    if 'po_update' in topics and row.get('kind') in ('Invoice correspondence','Payment inquiry'):
        topics -= {'po','copy'}
    else:
        topics.discard('po_update')
    if topics & {'return','schedule','paperwork'} and not re.search(
            r'\b(?:charge|bill|price|cost|rate|scope|time spent|breakdown)\b',text,re.I):
        topics.discard('work')
    if 'paperwork' in topics:
        topics.discard('copy')
    if 'copy' in topics and re.search(r'\b(?:do not|don.t|no need|never|without|avoid|don’t need|stop|cancel|not asking|no longer)\b',text,re.I):
        return '',set()
    if not (_ASK.search(text) or topics.intersection({'adjust','payment','copy','po_update'})):
        topics &= {'return','callback'}
    if row.get('kind')!='Estimate correspondence' and not re.search(r'\b(?:estimate|proposal|quote|RE\d{3,})\b',subject+' '+text,re.I):
        topics -= {'approval','validity'}
    if re.search(r'\b(?:billing (?:email|address)|bill to|update|correct|change|revise|replace|amend)\b', text, re.I):
        if not lines and not topics.intersection({'adjust','po_update'}):
            return '', set()
        topics -= {'site','copy'}
    if not topics and not lines and row.get('kind')=='Invoice correspondence' and '?' in text:
        if not re.search(r'\b(?:invoice|bill|charge|amount|this for|fee|payment)\b',text,re.I):
            return '',set()
        topics.add('clarify')
    if not lines and topics == {'schedule'}:
        context,_=drafts.contextual(row)
        if context and context['topic']=='schedule':
            return '',set()
    return text, topics | lines


def cue(row):
    if question(row)[1]:
        return dict(topic='document',label='Draft document reply',
                    summary='Review the customer’s question against the issued document.')


def _greeting(row):
    name=parseaddr(row.get('original_sender') or row.get('sender') or '')[0].strip()
    if not name:
        match=re.search(r"(?im)^(?:thanks|thank you|regards|best)[,.! ]*\r?\n\s*([A-Z][a-zA-Z'-]+)(?:[ \t]+[A-Z][a-zA-Z'-]+){0,3}[ \t]*\r?$",row.get('body','').split('>')[0])
        name=match[1] if match else ''
    first=name.split()[0] if name else ''
    if (not re.fullmatch(r"[A-Z][a-zA-Z'-]{1,23}",first) or first.isupper() or
            first.lower() in {'accounting','accounts','office','admin','reception','manager','billing','info','payables','ap','maintenance','customer','service','support','no-reply','property'}):
        return 'Hello,'
    return 'Hi '+first+','


def _ar(req,doc):
    """Use the same customer, transaction and freshness checks as Receivables."""
    from app.services import pds_invoice_tracker as tracker, pds_desktop_references
    try:
        record = pds_desktop_references.profile(req)
        if not record:
            return {}
        num=doc['number']
        config=tracker.qb._load(tracker.ledger(req))['items']
        refs,balances=tracker.references(req,record)
        actions=tracker.accepted(req).get(num,[])
        now=datetime.now(timezone.utc)
        data,_=tracker.evaluate(req,record,num,actions,dict(office_payments=config.get('office_payments',{})),
                                now,refs,balances,{})
        if (not tracker.schedule.fresh_balance(data.get('as_of'),now) or
                any(data.get(k) for k in ('sync_review','terms_review','office_paid'))):
            return {}
        return data
    except (HTTPException,AttributeError,KeyError,TypeError,ValueError,ArithmeticError,OSError,sqlite3.Error):
        return {}


def _payment(req,doc,topics,parts,review):
    from app.services.pds_reminder_email import _balance, _payment_url
    record=_ar(req,doc) if doc and doc['type']=='invoice' else {}
    amount=_balance(record)
    if topics & {'balance','payment'}:
        if amount:
            parts.append(f'Our latest records show an open balance of {amount}.')
        elif record.get('status') in ('Paid','No balance due') and record.get('closed'):
            parts.append('Our latest records show no outstanding balance on this invoice.')
            return
        else:
            review.append('Verify the current balance and any unapplied payments in Receivables.')
        if 'payment' in topics or not amount:
            parts.append('If you’ve already paid, please send the payment date and check number or transaction reference so we can match it. Please leave out bank and card details.')
    if 'methods' in topics:
        link=_payment_url(record,amount)
        if link:
            parts.append('You can pay this invoice online using the secure link below.\n'+link)
        else:
            parts.append('For payment options, please call our office at (760) 233-5037 with the invoice number. Please don’t send bank or card details by email.')
            review.append('No verified invoice payment link. Confirm any payment instructions separately.')


def _printed(value,limit=150):
    text=' '.join(str(value or '').split())
    if len(text)>limit or re.search(r'@|https?:|www\.|[<>]|(?:^|\W)(?:internal|private|password|instructions|ignore|confidential|margin|not for customer|bank|routing number)(?:\W|$)',text,re.I):
        return ''
    return text


def _facts(doc,topics,text,parts,review):
    from app.services.pds_invoice_card import summary
    kind=doc['type']
    if topics & {'total','itemization'}:
        raw=summary(doc).get('amount')
        if raw is not None:
            parts.append(f'The {kind} total is $' + format(float(raw),',.2f')+'.')
        else:
            review.append('Verify the total on the PDF, including credits and any adjustments.')
    if 'terms' in topics:
        from app.services import pds_materials_deposit as deposits
        terms=_printed(doc.get('terms'))
        due=doc.get('issued_due_date') or doc.get('due_date')
        if terms and kind=='invoice' and due and payment_days(terms) is not None:
            try:
                parts.append('The payment terms are '+terms+', with payment due '+display_date(due)+'.')
            except (TypeError,ValueError):
                review.append('Verify the printed due date.')
        elif terms and kind=='estimate' and deposits.eligible(terms):
            lines=[item for item in doc.get('items',[]) if deposits.material(item)]
            try:
                deposit=float(deposits.totals(lines,float(doc.get('tax_rate') or 0))['total'])
            except (HTTPException,ArithmeticError,TypeError,ValueError):
                deposit=0
            amount=f' of ${deposit:,.2f}' if deposit>0 and doc.get('tax_rate') is not None else ''
            explanation=f'The estimate calls for a deposit{amount} covering the materials, any listed freight and applicable tax. Labor and travel are separate from the materials deposit.'
            if '/' in terms:
                explanation+=' The remainder is due upon completion.'
            parts.append(explanation)
            review.append('Check any deposit invoice and payments before requesting funds.')
        elif terms:
            parts.append(f'The payment terms on the {kind} are “{terms}”.')
        else:
            review.append('Confirm the terms on the issued PDF.')
    if 'po_update' in topics:
        parts.append('Thanks for the PO update. We’ll compare the new reference and authorized amount with the work billed before reissuing the invoice. Does the revised copy need to go through a billing portal?')
        review.append('Check the customer PO and approved amount in Draft Board. No changes or uploads have been made.')
    if 'po' in topics:
        po=_printed(doc.get('po_number'),80)
        if po:
            parts.append(f'The purchase order listed is {po}.')
        elif not doc.get('po_number'):
            parts.append(f'There’s no PO number listed on this {kind}. If one is required, please send the PO so we can match it to the work.')
        else:
            review.append('Check the exact PO reference on the document.')
    if 'site' in topics:
        site=_printed(doc.get('service_address'),240)
        if site:
            parts.append('The service location listed is '+site.rstrip('.')+'.')
        else:
            review.append('Confirm the job site from the service ticket.')
    if 'work' in topics or 'date' in topics:
        work=doc.get('work') or ''
        if 'date' in topics:
            dates=list(dict.fromkeys(re.findall(r'(?mi)^Trip \d+ [·-] (\d{4}-\d\d-\d\d)\b',work)))
            try:
                if dates and not re.search(r'\bissue[d]?|invoice date\b',text,re.I):
                    parts.append('The service dates shown are '+', '.join(display_date(d) for d in dates)+'.')
                elif doc.get('date') and not re.search(r'\b(?:service|visit|done|work|repair)\b',text,re.I):
                    parts.append('The '+kind+' is dated '+display_date(doc['date'])+'.')
                else:
                    review.append('Check the visit date on the field report. The invoice date may differ.')
            except (ValueError,TypeError):
                review.append('Check the service dates on the issued copy.')
        if 'work' in topics:
            scope=re.split(r'(?im)^(?:\*+\s*JOB COMPLETE|Please allow|Exclusions?\b)',work)[0].strip()
            if scope and _printed(scope,1500):
                parts.append('Here’s the scope listed on the '+kind+':\n'+scope)
            else:
                review.append('Confirm the requested scope on the issued PDF.')
    if 'approval' in topics and kind=='estimate':
        parts.append('To approve this estimate, reply “Approved '+str(doc.get('issued_number') or doc['number'])+'”. We coordinate scheduling after approval.')


def _copy_requested(doc,text,topics):
    """Only prepare the same delivered PDF for an unambiguous request."""
    if not doc or topics-{'copy','total','terms','po','work','site','date','validity'}:
        return False
    other = 'estimate|proposal|quote' if doc['type']=='invoice' else 'invoice|bill'
    if re.search(r"@|\b(?:"+other+r"|signed|paid|revised|new|other|different|portal|duplicate charge|"
                 r"upload|instead|forward|statement|receipt|someone|copies|w[ -]?9|coi|insurance|certificates?|cc|bcc|team|department|"
                 r"to (?!me\b|us\b|this (?:email|address)\b))\b", text, re.I):
        return False
    return bool(re.search(r"\b(?:resend|re-send|send|email|attach|provide|need|request|have|get|like)\b"
                          r".{0,48}?\b(?:copy|invoice|estimate|proposal|bill|pdf)\b",text,re.I))


def prepare(req,row,*,allow_copy=True):
    """Return the customer message and independent office checks, if recognized."""
    text,topics=question(row)
    if not topics:
        return None
    doc=sources.resolve(req,row) if req is not None else None
    result=charges.answer(doc,text)
    review=list(result['review'])
    paragraphs=list(result['paragraphs'])
    if doc:
        _facts(doc,topics,text,paragraphs,review)
    if not doc and row.get('kind')=='Question' and not re.search(
            r'\b(?:invoice|estimate|this bill|statement|JS\d+|RE\d+|you charged|billed|our account)\b',
            row.get('subject','')+' '+text,re.I) and ('rates' in topics or re.search(
            r'\b(?:your|standard|usual|regular|normal)\b.{0,35}\b(?:rates?|charge|price|fee)\b',text,re.I)):
        # Live standard prices are for a general rate inquiry only, never a substitute for an issued invoice.
        from app.services.pds_roles import can_view_prices
        if req and can_view_prices(req) and req.session.get('active_platform')=='pds':
            store=getattr(req.app.state,'pricing_store',None)
            try:
                pricing=store.load() if store else {}
                if 'rates' in topics and all(0 < float(pricing.get(k) or 0) < 100000 for k in ('trip','fuel')):
                    paragraphs.insert(0,'Our standard service call includes a $%.2f trip charge for paid drive time and a $%.2f fuel charge. Labor and any parts are billed separately.'%
                                      (float(pricing['trip']),float(pricing['fuel'])))
                    review.append('Confirm any customer-specific pricing before quoting.')
                if topics & {'labor','rates'} and all(0 < float(pricing.get(k) or 0) < 100000 for k in ('labor','crew_labor')):
                    paragraphs.insert(0,'Our standard hourly labor rates are $%.2f for one technician and $%.2f for a crew.'%
                                      (float(pricing['labor']),float(pricing['crew_labor'])))
                    review.append('Confirm any customer-specific pricing before quoting.')
            except (OSError,TypeError,ValueError):
                review.append('Verify the configured rates before quoting.')
    if 'rates' in topics and not paragraphs:
        paragraphs.append('What kind of door needs service, what is happening and where is the property? Those details help us determine the labor and parts needed.')
        review.append('Verify the current service rates for this address.')
    if 'late' in topics:
        paragraphs.append('Our standard terms specify a $35 late charge at 10 days past due and 22% annual interest after 15 days past due. Whether a charge applies depends on your written terms and payment history.')
        review.append('Check the applicable written terms before confirming any assessed late charge.')
    if 'validity' in topics:
        paragraphs.append('Our estimates are valid for 30 days unless the estimate states otherwise.')
    if 'warranty' in topics:
        paragraphs.append('Which opening or component is giving you trouble, and what is happening now? A photo or short video will help us compare the issue with the original work.')
        review.append('Verify warranty terms before offering coverage or a return visit.')
    attachment=None
    if 'copy' in topics:
        if allow_copy and _copy_requested(doc,text,topics):
            attachment=sources.copy_pdf(req,doc)
        if attachment:
            paragraphs.append('I’ve attached a copy of the '+doc['type']+' for your records.')
        else:
            review.append('No copy attached. Confirm the recipient and resend the requested version through the document email action.')
            if doc:
                paragraphs.append('Should the copy go to this email address or to a different billing contact?')
    if 'adjust' in topics:
        review.append('Review the disputed item. No credit, waiver or revision has been issued.')
        if not topics.intersection({'trip','fuel'}):
            paragraphs.append('Please identify the line and the amount you expected so we can compare it with the original order.')
    if topics.intersection({'methods','payment','balance'}):
        _payment(req,doc,topics,paragraphs,review)
    if 'paperwork' in topics:
        if re.search(r'\b(?:photos?|pictures?)\b',text,re.I):
            paragraphs.append('Do you need before-and-after photos of a particular opening or the full set of available job photos?')
        else:
            paragraphs.append('We can match the signed service paperwork to the visit. Does your billing team need a particular sign-off form or a portal upload?')
        review.append('Check the job attachments and share only the requested customer-facing paperwork.')
    if 'return' in topics and 'warranty' not in topics:
        paragraphs.append('I’m sorry the door is still giving you trouble. Is it the same opening, and can it be secured? Please send a photo or short video if you can do so safely, along with the best number for site access.')
        review.append('Check the original repair and urgency before scheduling or confirming coverage.')
    if 'schedule' in topics and 'return' not in topics:
        paragraphs.append('What time window works for site access, and who should the technician meet there? We’ll confirm availability with you before anyone heads out.')
        review.append('Confirm availability with dispatch. No visit has been booked.')
    if 'callback' in topics:
        paragraphs.append('What’s the best number and time to reach you?')
        review.append('Route the callback to the appropriate office team.')
    if 'minimum' in topics:
        paragraphs.append('The trip charge covers our technicians’ paid travel time. Labor is listed separately. What kind of door needs service, and where is it located?')
        review.append('Confirm any applicable labor minimum before quoting it.')
    if not doc:
        review.append('No unique verified delivery to this correspondent. Do not quote account details.')
        if ('terms' in topics and not paragraphs):
            paragraphs.append('Our payment terms can vary by account. The applicable terms are listed on the issued document.')
        general=not _DOCUMENT.search(row.get('subject','')) and row.get('kind')=='Question'
        if (not general and topics-{'trip','fuel','late','validity','warranty','methods','minimum','return','schedule','callback'}) or not paragraphs:
            provided=bool(re.search(r'\b(?:(?:JS|RE)\s*\d{2,}|(?:invoice|estimate)\s*(?:no\.?|number|#)?\s*\d{2,})\b',text+' '+row.get('subject',''),re.I))
            paragraphs.append('Could you confirm the service address and the billing contact on the original document?' if provided else
                              'Could you send the invoice or estimate number and the service address so we can identify the right document?')
    if not paragraphs or 'clarify' in topics and doc:
        paragraphs.append('Which charge or part of the work would you like explained? If you can point me to the line or the amount, I can address it directly.')
        review.append('Clarify the question before making a commitment.')
    number=(doc.get('issued_number') or doc['number']) if doc else ''
    label=(doc['type'].title()+' '+number) if doc else ''
    if label:
        if paragraphs[0].startswith('The '):
            paragraphs[0]='On '+doc['type']+' '+number+', the '+paragraphs[0][4:]
        else:
            paragraphs[0]=label+'\n\n'+paragraphs[0]
    body='\n\n'.join([_greeting(row),*dict.fromkeys(paragraphs),'Moses\nPriority Door Systems'])
    info={'document':label,'filename':doc['filename'] if doc else '', 'review':list(dict.fromkeys(review))}
    if attachment:
        info['copy']=dict(filename=attachment[0],sha256=hashlib.sha256(attachment[1]).hexdigest())
    info['revision']=hashlib.sha256(json.dumps([body,info,doc],sort_keys=True,default=str).encode()).hexdigest()
    return dict(body=body,info=info,doc=doc,attachment=attachment)


def verify(req,row,info,recipients):
    current=prepare(req,row)
    if not current or current['info']['revision']!=info['revision']:
        raise HTTPException(409,'The source or billing details changed. Use Rewrite with Moses and review the current answer.')
    if current['doc'] and not sources.reply_recipients_ok(req,row,current['doc'],recipients):
        raise HTTPException(409,'Use the verified invoice or estimate recipients. Review any new billing contact separately.')
    return current
