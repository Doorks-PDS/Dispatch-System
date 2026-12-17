"""Extract requests for office review. Never set a recipient or change customer terms from mail."""
import re

from app.services import pds_inquiry_reading as reading

ADDRESS = re.compile(r"(?<![\w.+%-])[\w.+%-]{1,64}@(?:[\w-]{1,63}\.)+[a-zA-Z]{2,24}\b", re.ASCII)
BILLING = re.compile(r"\b(?:invoices?|invoicing|billing|accounts payable|a/?p (?:address|email|inbox)|JS\d{4,})\b", re.I)
DIRECTION = re.compile(
    r"\b(?:send|sent|resend|resubmit|forward|submit|direct|route|copy|cc|include|use|update|correct|proper|"
    r"new|instead|going forward|future|should go|go(?:es)? to|e-?mail(?:ed)? (?:to|is|address)|"
    r"(?:billing|invoice|invoicing|accounts payable|a/?p) (?:e-?mail|inbox|address)|invoices? to)\b", re.I)
CONTACT_TOPIC = re.compile(
    r"\b(?:(?:correct|change|update|wrong|proper|new) (?:the |our |your )?(?:billing|invoice|invoicing|accounts payable) e-?mail|"
    r"(?:send|forward|route|email|direct|submit) (?:all |my |the |your |future |any )*invoices? (?:to|directly)|"
    r"invoices? (?:should|must|need to) (?:go|be (?:sent|submitted|emailed)) (?:to|directly)|"
    r"(?:wrong|correct|proper) (?:e-?mail|address) (?:address )?(?:for|to send) (?:the |our |your |all )*invoices?)\b", re.I)
TERMS = re.compile(r"\b(?:net[ -]?\d{1,3}(?: days?)?|due (?:on|upon) receipt|C\.?O\.?D|"
                   r"\d{1,3}[ -]days? (?:from (?:the )?(?:date of (?:the )?)?invoice|terms?))\b", re.I)
TERMS_TOPIC = re.compile(r"\b(?:(?:payment|invoice|billing|credit|pay) terms?|terms? (?:are|is|of payment|should be|on (?:the |this )?invoice))\b", re.I)
REPLY = re.compile(r"^\s*(?:(?:fw|fwd)\s*:\s*)*re\s*:", re.I)
REVIEWABLE = {'Invoice correspondence', 'Question', 'Payment inquiry', 'Supplier bill', 'Invoice receipt confirmation'}


def bill_to_block(text):
    """Take only a requested, clearly labelled billing block with a complete US postal line."""
    if not re.search(r'\b(?:update|correct|change|revise|use|new|proper)\b.{0,65}\bbill(?:ing address|[ -]to)\b',
                     ' '.join(text.split()), re.I):
        return ''
    blocks = re.split(r'(?im)^[ \t]*(?:bill[ -]to|billing address)[ \t]*:[ \t]*', text)
    if len(blocks)!=2:
        return ''
    lines=[]
    for raw in blocks[1].strip().splitlines()[:8]:
        line = ' '.join(raw.split())
        if not line or len(line)>140 or '@' in line or re.search(
                r'^(?:ship to|site address|jobsite|service location|phone|contact|regards|sincerely)\b|https?://',line,re.I):
            break
        lines.append(line)
        if re.search(r'\b[A-Z]{2}\s+\d{5}(?:-\d{4})?\s*$',line,re.I):
            return '\n'.join(lines) if len(lines)>=2 else ''
    return ''


def assess(subject, body, sender):
    """Only the newest author's words are evidence. Drop quoted headers, signatures and boilerplate."""
    source, original, _ = reading.forward(subject, body, sender)
    message = original if source and original else body
    if source and original:
        message = re.sub(r'(?m)^[ \t]*>[ \t]?', '', message)
    newest = re.split(r'(?im)^\s*(?:>|from:\s|on .{3,250} wrote:|[- ]*(?:original message|forwarded message)[- ]*)',
                      message, 1)[0]
    newest = re.split(r'(?im)^\s*(?:best|regards|sincerely|cheers|thanks again)[,.! ]*$',newest,1)[0]
    content = reading.email_request_text(newest)
    bill_to = bill_to_block(content)
    text = ' '.join(content.split())
    if not text:
        return None
    context = subject + ' ' + text
    instructions = DIRECTION.search(text) and BILLING.search(context)
    addresses = list(dict.fromkeys(x.casefold() for x in ADDRESS.findall(text))) if instructions else []
    # Exclude pure supplier documents, where a payable term is a normal invoice field.
    terms = list(dict.fromkeys('Net ' + re.search(r'\d+', x)[0] if x.lower().startswith('net') else x
                               for x in TERMS.findall(text)))
    if not terms:
        terms = list(dict.fromkeys(re.findall(r'\bterms?\s*(?:(?:are|is|should be|of)\s+|[:=-]\s*)?(\d{1,3}[ -]days?)\b', text, re.I)))
    term_request = bool(TERMS_TOPIC.search(text) or TERMS_TOPIC.search(subject) and ('?' in text or terms)
                        or terms and (REPLY.match(subject) or re.search(r'\b(?:should|change|agreed|extend|confirm)\b', text, re.I)))
    contact_request = bool(addresses or CONTACT_TOPIC.search(text))
    if not contact_request and not term_request and not bill_to:
        return None
    if re.search(r'\b(?:invoice total|invoice date\s*:\s*\d+|balance due|remit to|our invoice (?:is )?attached|pay online)\b', text, re.I):
        return None
    if not term_request:
        terms = []
    label = ('Review invoice email and terms' if contact_request and term_request else
             'Review invoice email' if contact_request else 'Review payment terms')
    if bill_to:
        label = 'Review Bill To and terms' if term_request else 'Review Bill To details'
    # An address can be mentioned as the OLD address. Give the office context, not a default.
    ambiguous = bool(len(addresses) > 1 or len(terms) > 1 or
                     re.search(r"\b(?:\d{1,2}/\d{1,2} (?:net|n)|discount|not|no longer|don['’]t|old|incorrect|wrong|remove|stop|instead of)\b", text, re.I))
    return dict(contact_request=contact_request or bool(bill_to), bill_to=bill_to, emails=addresses[:6], terms=terms[:4], summary=label, ambiguous=ambiguous,
                evidence=text[:420])


def category(kind, subject, review):
    if not review:
        return None
    if kind == 'Supplier bill' and not (
            REPLY.match(subject) or review['contact_request'] or '?' in review['evidence']):
        return None
    if (review['contact_request'] or kind == 'Invoice correspondence' or reading.REMINDER_REPLY.match(subject)
            or REPLY.match(subject) and BILLING.search(subject)):
        return 'Invoice correspondence'
    return 'Payment inquiry'


def route(row):
    """Prevent a billing reply from being booked as a vendor invoice or mistaken for a receipt."""
    if (row.get('kind') not in REVIEWABLE or row.get('channel', 'Email') != 'Email'
            or row.get('state') != 'Review' or row.get('history') or row.get('owner')
            or any(row.get(k) for k in ('intake_reviewed','inbox_folder','reply_id','job_id','bill_id','auto_filing'))):
        return False
    review = assess(row['subject'], row.get('body', ''), row.get('sender', ''))
    kind = category(row['kind'],row['subject'],review)
    if not kind:
        return False
    lane = 'Invoices' if kind=='Invoice correspondence' else 'Accounting'
    if review['bill_to'] and row.get('address') and row['address'].casefold() in review['bill_to'].casefold():
        # Clear an old inferred address only when it came from this billing block.
        if not re.search(r'(?im)^(?:job\s*site|service (?:address|location)|site address)\b',row.get('body','')):
            row['address']=''
    row.update(kind=kind, lane=lane, routing_pending=False, suggested_work='')
    for key in ('auto_reason', 'verified_order', 'auto_intake', 'suggested_kind'):
        row.pop(key, None)
    return True


def prepare_legacy(db):
    """Run once for unhandled messages that predate the billing reply reader."""
    import json
    version = 'billing-replies-801'
    if db.execute('SELECT 1 FROM intake_updates WHERE name=?',(version,)).fetchone():
        return
    pending = db.execute("""SELECT id,data FROM cases WHERE json_extract(data,'$.state')='Review'
        AND json_extract(data,'$.kind') IN ('Invoice correspondence','Payment inquiry','Question',
        'Invoice receipt confirmation','Supplier bill') AND COALESCE(json_array_length(data,'$.history'),0)=0""")
    for ident, raw in pending.fetchall():
        row = json.loads(raw)
        if route(row) and row != json.loads(raw):
            row['version'] += 1
            db.execute('UPDATE cases SET data=? WHERE id=? AND data=?',(json.dumps(row), ident, raw))
    db.execute('INSERT OR IGNORE INTO intake_updates VALUES(?)',(version,))
