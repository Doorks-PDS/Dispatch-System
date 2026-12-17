"""Read the envelope separately from the request that an office member forwarded."""
import re
from email.utils import getaddresses, parseaddr

FROM = re.compile(r'(?im)^[ \t>]*from:[ \t]*([^\r\n]+)')
FORWARD = re.compile(r'^\s*(?:re\s*:\s*)*(?:fw|fwd)\s*:', re.I)
DIVIDER = re.compile(r'(?im)^[ \t>]*(?:-+[ \t]*(?:forwarded message|original message)[ \t]*-*|begin forwarded message:)[ \t]*$')
PO = r'(?:purchase\s+order|P\.?O\.?)(?!\w)'
JOB = re.compile(r'\b(?:PDS\s+)?(?:job|ticket|dispatch)\s*(?:number|no\.?|#|:)?\s*#?\s*(\d{4}-\d{1,5}|\d{6})\b',re.I)
ESTIMATE = re.compile(r'\bRE\d{4,}\b',re.I)
QUOTE_FOLLOWUP = re.compile(
    r"\b(?:update on|status of|following up on|checking on|when (?:will|can|should) (?:we|i) (?:get|receive|expect))"
    r"\s+(?:(?:the|our|my|that|a|an) )?(?:quote|estimate|proposal|pricing)\b", re.I)
PO_FILE = re.compile(r'^(?:(?:customer|approved|signed)[ _-]+)?(?:purchase[ _-]*order|PO)(?=[ _#.\d-]|$)',re.I)
PO_HEADING = re.compile(r'(?im)^\s*(?:customer\s+)?purchase order\b(?:\s*(?:#|no\.?|number|:|\d)|\s*$)')
FULFILLMENT = re.compile(r'\b(?:shipping confirmation|shipment confirmation|shipment notification|packing (?:list|slip)|(?:order|goods|items|parts|package|shipment) (?:has |have |was |were )?(?:been )?(?:shipped|dispatched|delivered)|tracking\s*(?:number|no\.?|#|:)\s*[:#]?\s*[a-z0-9-]*\d[a-z0-9-]{5,})\b',re.I)


def requested_documents(subject, message):
    """Return documents the sender asks PDS to provide in the current message."""
    documents=[]
    for name,pattern in [('certificate of insurance',r'(?:certificates? of insurance|COIs?|insurance certificates?)'),
                         ('W-9',r'W[ -]?9s?')]:
        doc=r'\b'+pattern+r'\b'
        for line in re.split(r'[.!?;\n]',subject+'\n'+message):
            if re.search(r"\b(?:no longer|no need|do not|don['’]t|not required|already (?:received|have)|please (?:find|see) (?:our |the )?attached)\b",line,re.I):
                continue
            request=r"\b(?:request(?:ing)?|need|looking for|please (?:send|provide|forward|share|update|renew|upload|email)|(?:could|can|would) (?:you (?:send|share|provide|forward|update|email|mind (?:sending|emailing))|we get)|send (?:us|me)|provide (?:us|an?|your))\b"
            if re.search(request+r'.{0,90}?'+doc,line,re.I) or re.search(doc+r'.{0,28}\b(?:request(?:ed)?|needed|required|expired)\b',line,re.I):
                documents.append(name)
                break
    return documents


def email_request_text(body):
    """Use the newest substantive message, including the first forwarded customer block."""
    blocks=re.split(r'(?im)^\s*(?:>\s*)?(?:from:\s+[^\n]+|on [^\n]{3,200} wrote:|[- ]*(?:original message|forwarded message)[- ]*)\s*$',body)
    for block in blocks:
        lines=[]
        for raw in block.splitlines():
            line=raw.strip().lstrip('>').strip()
            if re.match(r'^(?:sent|to|cc|bcc|subject|date|reply-to):',line,re.I):continue
            if re.match(r'^(?:--$|thanks[,.!]*$|thank you[,.!]*$|best regards|kind regards|sent from my |get outlook for|confidentiality notice|this (?:e-?mail|message) (?:is intended|and any attachments))',line,re.I):break
            if re.fullmatch(r'(?:please )?(?:see|refer to) (?:the |attached )?(?:pictures|photos|images)(?: attached| for reference)?[.! ]*',line,re.I):continue
            if not line or re.fullmatch(r'(?:hi|hello|hey|good (?:morning|afternoon))(?: [\w -]{1,40})?[,!.]?',line,re.I):continue
            if re.fullmatch(r'(?:fyi|please see (?:below|attached)|see (?:below|attached)|forwarding (?:this|for review))[.! ]*',line,re.I):continue
            lines.append(line)
        if lines:return '\n'.join(lines)[:4000]
    return ''


def reply_request(subject, body, sender):
    """Return only the newest author block, even when it's just an acknowledgment."""
    source, original, _ = forward(subject, body, sender)
    if source and (header := FROM.search(body)) and header[0].lstrip().startswith(">"):
        original = re.sub(r"(?m)^[ \t]*> ?", "", original)
    head = re.split(r"(?im)^\s*(?:>|from:|on .{3,250} wrote:|begin forwarded message:|"
                    r"[- ]*(?:original message|forwarded message)[- ]*)", original, maxsplit=1)[0]
    text = email_request_text(head)
    if re.fullmatch(r"(?:(?:got it|thanks|thank you|received|understood|sounds good|ok(?:ay)?)[,!. \n]*)+", text, re.I):
        return ""
    return text


def addresses(values):
    if isinstance(values,str):
        values=[values]
    return {addr.casefold() for _,addr in getaddresses([v for v in (values or []) if isinstance(v,str)]) if '@' in addr}


def mailbox(line):
    line=re.sub(r'\s*\[mailto:([^]]+)\]',r' <\1>',line).strip()
    # Outlook emits unquoted "Last, First" names and sometimes repeats
    # the email as its display name. Accept one unambiguous angle address.
    single=re.fullmatch(r'([^<>]*)<([^<>\s@]+@[^<>\s@]+)>',line)
    if single:
        name,addr=single[1].strip().strip('"'),single[2]
        if '@' not in name or name.casefold()==addr.casefold():
            return (name if name.casefold()!=addr.casefold() else ''),addr
    name,addr=parseaddr(line)
    return (name.strip(),addr) if re.fullmatch(r'[^<>\s@]+@[^<>\s@]+',addr) else ('','')


def forward(subject,body,sender):
    marker=DIVIDER.search(body)
    if not FORWARD.match(subject) and (not marker or re.match(r'^\s*re\s*:',subject,re.I)):
        return {},body,''
    header=FROM.search(body)
    cover=body[:header.start()] if header else body
    original=body[header.end():] if header else ''
    name,addr=mailbox(header[1]) if header else ('','')
    # Follow another explicit office forward. A customer's older quoted replies
    # cannot establish the sender of the current request.
    while addr.casefold().endswith('@prioritydoors.com'):
        nested=FROM.search(original)
        if not nested:
            break
        before=original[:nested.start()]
        title=re.search(r'(?im)^[ \t>]*subject:[ \t]*([^\r\n]+)',before)
        if not (title and FORWARD.match(title[1]) or DIVIDER.search(before)):
            break
        cover+='\n'+email_request_text(before)
        name,addr=mailbox(nested[1])
        original=original[nested.end():]
    by=mailbox(sender)[1].casefold()
    return {'forwarded_by':sender,'pds_forward':by.endswith('@prioritydoors.com'),
            'original_sender':f'{name} <{addr}>' if name and addr else addr},original,cover


# Match replies to the two PDS subjects issued by pds_invoice_tracker.reminder_copy.
# An invoice number in our own reminder identifies a receivable, never a vendor bill.
REMINDER_REPLY = re.compile(
    r'^\s*(?:(?:fw|fwd)\s*:\s*)*(?:re\s*:\s*)+(?:payment reminder|past due|due today)'
    r'\s*[·–—-]\s*(?:[\w.-]+\s*[·–—-]\s*)?quickbooks\s+(?:invoice\s*)?#\s*([\w.-]*\d[\w.-]*)\s*$',
    re.I,
)


def reminder_case(row):
    """Correct unreviewed legacy reminders in memory, preserving human choices and booked entries."""
    if (row.get('state')!='Review' or row.get('kind') not in ('Supplier bill','Invoice correspondence')
        or row.get('history') or row.get('intake_reviewed') or row.get('bill_id') or row.get('auto_filing')):
        return row
    match=REMINDER_REPLY.match(row.get('subject',''))
    if not match:
        return row
    updated=dict(row,kind='Invoice correspondence',lane='Invoices',routing_pending=False,
                 bill_number=match[1],suggested_work='')
    for key in ('auto_reason','verified_order','suggested_kind','auto_intake'):
        updated.pop(key,None)
    return updated


def invoice_confirmation(subject, body, sender, files=()):
    """Identify a customer's acknowledgment in the newest message, before quoted invoice text."""
    source, original, _ = forward(subject,body,sender)
    message = original if source else body
    message = re.split(r'(?im)^\s*(?:>|from:|on .{3,250} wrote:|[- ]*(?:original message|forwarded message)[- ]*)',message,1)[0]
    text = email_request_text(message)
    # AP ticketing systems often put the invoice number below the help-desk signature.
    reference = re.search(r'(?im)^[ \t]*(?:email|message|original) (?:reference|subject)[ \t]*:[ \t]*([^\r\n]+)',message)
    evidence = '\n'.join((subject,text,reference[1] if reference else ''))
    if not re.search(r'\binvoices?\b|\bJS\d{5,}\b', evidence, re.I):
        return False
    if re.search(r'\b(?:not received|not been received|unable to|could not|cannot|failed|rejected|undeliverable|delivery failure|correction required|action required|disput(?:e|ed)|past due|amount due|balance due|remittance advice|out of office)\b|\bplease\s+(?:pay|remit|resubmit|resend|correct|provide|revise|attach)\b|\b(?:our|attached) (?:bill|invoice)\b|\?', evidence, re.I):
        return False
    # A bill/statement attachment may require AP action even if the email also contains an acknowledgment.
    if any(re.search(r'\.(?:pdf|xlsx?|docx?|csv|zip)$',str(name),re.I) for name in files):
        return False
    explicit = r"\b(?:we(?:'ve| have)?\s+(?:successfully\s+)?received\s+(?:your|the)\s+(?:submitted\s+)?invoice|(?:your|the) invoice(?:\s+#?\w*\d+)?\s+(?:(?:has|had) been|was|is)\s+(?:successfully\s+)?received|(?:acknowledg(?:e|ing)|confirm(?:ing)?|confirmation of)\s+(?:the\s+)?receipt of (?:your|the) (?:batch of )?invoices?|invoice (?:receipt confirmation|received|acknowledg(?:e)?ment))\b"
    if re.search(explicit,evidence,re.I):
        return True
    auto = re.search(r'\b(?:automated|automatic|auto[ -]?reply|accounts payable|do[ -]?not[ -]?reply|no[ -]?reply)\b',evidence+' '+(source.get('original_sender','') if source else sender),re.I)
    received = re.search(r"\b(?:we(?:'ve| have)? (?:successfully )?received (?:your|the) (?:e-?mail|message|submission|document)|(?:your|the) (?:e-?mail|message|submission|documents?) (?:has been|was|have been) received|thank you for (?:submitting|sending) your invoices?)\b",text,re.I)
    ticket = (re.search(r'\baccounts payable\b',text,re.I)
              and re.search(r'\b(?:service (?:ticket )?cent(?:er|re)|ticket (?:has been |was )?(?:opened|created))\b',evidence,re.I)
              and re.search(r'\byour (?:request|ticket) (?:has been|was) received (?:and (?:successfully )?logged|for processing)\b',text,re.I))
    return bool(ticket or (auto and received))


def job_reference(text):
    jobs=set(JOB.findall(text))
    if jobs:
        return next(iter(jobs)) if len(jobs)==1 else ''
    estimates={n.upper() for n in ESTIMATE.findall(text)}
    return next(iter(estimates)) if len(estimates)==1 else ''


def portal_po(subject,request):
    if re.search(r'\bsent (?:you )?a new purchase order\s+#?\s*(?:PO[- ]?)?\d[\w-]*[.]?\s*$',subject,re.I):
        return True
    issued=re.search(r'\bpurchase order\b.{0,180}\b(?:has been |was |is )?(?:submitted|issued) to you\b',subject,re.I)
    return bool(issued and (re.search(r'\bprocess this order\b',subject,re.I) or
                            re.search(r'\bbuyer PO (?:number|no\.|#)',request,re.I)))


def purchasing_contact(request):
    # Procurement portals identify the buyer separately from the mail robot.
    label=re.search(r'(?im)^\s*(?:buyer (?:e-?mail|contact)|sent by)\s*:\s*',request)
    if not label:
        return ''
    block=re.split(r'(?im)^\s*(?:click|to edit|vendor|supplier|ship to|from:|to:|cc:)',request[label.end():],maxsplit=1)[0][:450]
    found={s.casefold() for s in re.findall(r'[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}',block)}
    return next(iter(found)) if len(found)==1 else ''


def customer_po(subject,request,cover,attachment,files=()):
    """Distinguish a customer's authorization from a supplier's fulfillment notice."""
    words=' '.join((subject,cover,request))
    if not re.search(PO,words+' '+attachment,re.I) and not any(PO_FILE.match(f) for f in files):
        return False
    instruction=cover+'\n'+request
    job=r'\b(?:existing (?:job|ticket|estimate)|(?:job|ticket|estimate)\s*#?\s*(?:\d{4}-\d+|RE\d+))\b'
    verb=r'\b(?:add|apply|attach|link|tie|assign|use)\s+(?:(?:this|that|their|the|our|customer[’\']?s?|attached|approved|signed|new)\s+)*'
    if re.search(verb+PO+r'[^\n.!?]{0,80}'+job,instruction,re.I):
        return True
    if portal_po(subject,request) and not FULFILLMENT.search(subject):
        return True
    if FULFILLMENT.search(words+' '+attachment) or re.search(r'\b(?:shipment|shipped|order confirmation|order acknowledgment)\b',subject,re.I):
        return False
    if re.search(r'\border (?:confirmation|acknowledg(?:e)?ment)\b|\b(?:supplier |vendor )?(?:invoice|bill)\s*(?:no\.|number|#|total|:)',words+' '+attachment,re.I):
        return False
    if re.search(r'\bRe\s*:',subject,re.I) and '?' in request and not re.search(verb+PO,instruction,re.I):
        return False
    supplied=re.search(r'\b(?:our|attached|enclosed|customer(?:[’\']s)?)\s+(?:(?:is|the|your|our|signed|approved)\s+)*'+PO,words,re.I)
    return bool(supplied or PO_HEADING.search(attachment) or any(PO_FILE.match(f) for f in files)
                or re.search(r'\bcustomer\s+'+PO,subject,re.I))


def signature_image_names(body):
    """Identify linked signature artwork. A generic camera filename alone is ambiguous."""
    found=set()
    for block in re.split(r'(?im)^\s*(?:>\s*)?(?:from:|on [^\n]+ wrote:|--+original message--+)', body or ''):
        footer=False
        for line in block.splitlines():
            if re.fullmatch(r'\s*>?\s*(?:regards|best regards|kind regards|thanks|thank you|sincerely|best)[,!. ]*',line,re.I):
                footer=True
            for match in re.finditer(r'\[cid:([^\s@\]]+)(?:@[^\]]+)?\]\s*<?https?://([\w.-]+)',line,re.I):
                host=match[2].casefold()
                if footer or re.search(r'(?:^|\.)(?:linkedin|facebook|instagram|youtube|twitter)\.com$',host):
                    found.add(match[1].casefold())
    return found


def case_view(row):
    """Enrich old pending mail for review without writing a routing or job decision."""
    row=reminder_case(row)
    source,original,cover=forward(row.get('subject',''),row.get('body',''),row.get('sender',''))
    result={**row,**source}
    logos=signature_image_names(row.get('body',''))
    names=[f['name'].casefold() for f in row.get('files',[])]
    logos={name for name in logos if names.count(name)==1}
    if logos:
        result['files']=[{**f,'signature_image':True} if f['name'].casefold() in logos else f for f in row.get('files',[])]
        logo_warnings={prefix+f['name']+suffix for f in result['files'] if f.get('signature_image') for prefix,suffix in
                      [('Photo attached. Open the image to review its details: ',''),('Verify the scanned text against ','.')]}
        result['warnings']=[w for w in row.get('warnings',[]) if w not in logo_warnings]
    excerpt=row.get('scope') or email_request_text(original)
    if row.get('kind') in ('Shipment','Order confirmation','Will-call pickup') and (row.get('po_number') or row.get('tracking') or row.get('vendor_order_number')):
        references=[]
        for key,label in [('po_number','PO'),('vendor_order_number','Supplier order'),('tracking','Tracking')]:
            value=str(row.get(key) or '').strip()
            if value:
                references.append(value if key=='po_number' and re.match(r'^PO(?=[ #\d-])',value,re.I) else label+' '+value)
        excerpt=' · '.join([row['kind'],*references])
    excerpt=' '.join(re.sub(r'https?://\S+|\[cid:[^\]]+\]','',excerpt,flags=re.I).split())
    result['request_excerpt']=excerpt if len(excerpt)<=170 else excerpt[:167].rsplit(' ',1)[0]+'…'

    if source and row.get('original_sender'):
        result['original_sender']=row['original_sender']
    if (source and row.get('state')=='Review' and not row.get('history') and not row.get('contact')
        and result.get('original_sender')):
        result['contact']=(purchasing_contact(original) if portal_po(row.get('subject',''),original)
                           else mailbox(result['original_sender'])[1])
    evidence=' '.join((row.get('subject',''),cover,email_request_text(original)))
    names=[f['name'] for f in row.get('files',[])]
    result['job_reference']=row.get('job_reference') or job_reference(evidence+' '+' '.join(names))
    if row.get('routing_pending') and row.get('state')=='Review' and not row.get('history') and row.get('kind')=='Shipment':
        if customer_po(row.get('subject',''),email_request_text(original),email_request_text(cover),row.get('scope',''),
                       names):
            result['suggested_kind']='Customer purchase order'
            if portal_po(row.get('subject',''),original):
                property_name=re.search(r'(?im)^property\s*:\s*([^\r\n]+)',original)
                if property_name:
                    result['customer']=property_name[1].strip()
                # Older intake used the first street in the PO, often the vendor's.
                site=re.search(r'(?im)^(?:jobsite(?: address)?|service address|site address)\s*:\s*([^\r\n]+)',original)
                result['address']=site[1].strip() if site else ''
    return result
