"""Source-backed expense, service-priority and bid review for Moses intake."""
import re
from datetime import datetime
from email.utils import parseaddr

MONEY = r'([\d,]+\.\d{2})(?!\d)'
CATEGORIES = (
    ('Vehicle Maintenance', r'\b(?:auto(?:motive)? (?:repair|parts|service|care)|fleet (?:maintenance|service)|oil change|tires?|wheel alignment|pep boys)\b'),
    ('Business & Licensing Fees', r'\b(?:certification|recertification|training course|exam fee|license renewal|continuing education|course registration)\b'),
    ('Fuel', r'\b(?:gasoline|diesel fuel|unleaded|fuel (?:purchase|station|receipt)|gas (?:station|receipt)|diesel #?2)\b'),
    ('Office Supplies', r'\boffice supplies|stationery|printer toner\b'),
    ('Travel', r'\b(?:hotel folio|airfare|lodging|parking (?:fee|receipt)|toll (?:road|charge|receipt))\b'),
    ('Tools & Equipment', r'\b(?:hand tools|power tools|tool purchase)\b'),
)
PAID = r'\b(?:amount paid|paid in full|payment received|payment successful|charged to|total paid|cash tendered|paid (?:by|with))\b'
RECEIPT = (r'\b(?:sales receipt|transaction receipt|purchase receipt|your (?:digital |payment )?receipt|'
           r'receipt (?:no\.?|number)|itemized receipt)\b|\breceipt[ \t]*#[ \t]*[A-Z0-9-]*\d')


def capture(pattern, text):
    found = re.search(pattern, text, re.I | re.M)
    return found[1].strip() if found else ''


def expense(subject, body, attachment, sender):
    from app.services.meta_ad_receipts import read
    ad = read(subject, body, sender, attachment)
    if ad:
        return dict(vendor=ad['vendor'], category=ad['category'], amount=ad['amount'], date=ad['date'],
                    card_last4=ad['payment_method'][-4:], employee='', receipt_number=ad['reference'],
                    lines=[], payment_evidence='Confirm payment' if ad.get('auto_reason') else 'Payment shown')
    text = '\n'.join((subject, body, attachment))
    category = next((category for category, pattern in CATEGORIES if re.search(pattern, text, re.I)), '')
    card = capture(r'\b(?:visa|mastercard|amex|discover|card)(?:\s+(?:ending(?: in)?|last (?:four|4)|no\.?))?[\s:*x•-]{1,18}(\d{4})\b(?![\s-]*\d)', text)
    paid = bool(re.search(PAID, text, re.I))
    receipt = bool(re.search(RECEIPT, text, re.I) or re.search(r'(?im)^\s*(?:receipt|cash sale)\s*$', text))
    notice = re.search(r'\b(?:invoice|your order|order (?:(?:has been |was )?received|confirmation)|registration confirmation)\b', text, re.I)
    if re.search(r'\b(?:monthly (?:bank |card |credit card )?statement|bank statement|card statement is (?:ready|available)|you (?:have )?received a payment|payment deposited (?:in|into) your)\b', subject,re.I):
        return {}
    if not (receipt or (category and notice) or (paid and (category or card))):
        return {}
    if re.search(r'\b(?:acknowledge receipt|acknowledg(?:e|ing) (?:the )?receipt|receipt of (?:your|the|this) invoice|remittance advice|refund issued|credit memo|please (?:send|provide) (?:me |us )?(?:a |the |my |your )?receipt)\b', text, re.I):
        return {}
    merchant = capture(r'^\s*(?:merchant|vendor|retailer|sold by)\s*:\s*([^\n|]{2,100})', text)
    merchant = merchant or capture(r'\b(?:your (?:invoice|receipt) from|receipt from|invoices? (?:are|is) (?:now )?available from)\s+(.{2,90}?)(?:\s+is (?:now )?(?:available|ready)|[!|\n]|$)', text)
    merchant = merchant or parseaddr(sender)[0]
    if not merchant and '@' not in sender:
        merchant = sender
    amount = capture(r'(?:^|\b)(?:amount paid|total paid|grand total|invoice total|total charged|(?<!sub )(?<!sub)total)\s*[:|]?\s*\$?'+MONEY, text)
    labeled_totals=set(re.findall(r'(?im)^(?:grand total|total paid|total)\s*[:|]?\s*\$?'+MONEY,text))
    if not amount:
        amounts = set(re.findall(r'\$\s*'+MONEY, text))
        amount = amounts.pop() if len(amounts)==1 else ''
    paid_amount=capture(r'\b(?:amount paid|total paid)\s*[:|]?\s*\$?'+MONEY,text)
    if paid_amount:
        amount=paid_amount
        if not int(paid_amount.replace(',','').replace('.','')):paid=False
    if len(labeled_totals)>1 and not paid_amount:amount=''
    day = capture(r'^\s*(?:(?:purchase|receipt|transaction|order|invoice) )?date\s*:\s*(\d{4}-\d\d-\d\d|\d{1,2}/\d{1,2}/\d{4})', text)
    for fmt in ('%Y-%m-%d','%m/%d/%Y'):
        try:
            day = datetime.strptime(day,fmt).date().isoformat()
            break
        except ValueError:
            continue
    else:
        day = ''
    employee = capture(r'^\s*(?:purchaser|employee|cardholder|purchased by)\s*:\s*([^\r\n|]{2,100})', text)
    reference = capture(r'\b(?:receipt|invoice|order|transaction)\s*(?:no\.?|number|#|id)\s*[:#]?\s*([\w-]*\d[\w-]*)', text)
    if re.search(r'\binvoice\s+(?:number|no\.?|#)\s*\|?\s*(?:invoice\s+)?amount\b',text,re.I):
        from app.services.pds_bill_reading import fields
        billing,conflicts=fields(text)
        amount='' if 'amount' in conflicts else billing.get('amount') or amount
        reference='' if 'bill_number' in conflicts else billing.get('bill_number') or reference
    if not reference:
        reference=capture(r'^\s*([\w-]*\d[\w-]{3,})\s*(?:\||\s)\s*\$\s*[\d,]+\.\d\d',text)
    lines=[]
    for line in (attachment or body).splitlines():
        match=re.fullmatch(r'\s*([^$|\n]{2,100}?)\s*(?:\||\s)\s*\$([\d,]+\.\d{2})\s*',line)
        if match and not re.search(r'\b(?:total|tax|paid|balance|subtotal|change|payment|invoice|card|due|cash|tendered)\b|^\s*[\d-]+\s*$',match[1],re.I):
            lines.append({'description':match[1].strip(),'amount':match[2].replace(',','')})
    return dict(vendor=merchant.strip(' .|'),category=category or 'Other',amount=amount.replace(',',''),date=day,
                card_last4=card,employee=employee,receipt_number=reference,lines=lines[:40],
                payment_evidence='Payment shown' if paid and not re.search(r'\b(?:not paid|unpaid|payment (?:failed|declined))\b',text,re.I) else 'Confirm payment')


def triage(text):
    """Identify reported conditions for office review. Keep the source sentence visible."""
    patterns = (
        ('Immediate review', r'\b(?:someone|person|people|occupants?) (?:is |are )?(?:trapped|locked inside)|\b(?:only|sole|fire|emergency) (?:exit|egress)(?: door)? (?:is |was )?(?:blocked|jammed|stuck shut|won.t open)|\bdoor (?:has fallen|is hanging off|fell off)\b'),
        ('Priority callback', r'\b(?:cannot|can.t|unable to) (?:secure|lock) (?:the |our )?(?:building|store|entrance)|\b(?:business|store) (?:cannot|can.t) open\b'),
        ('Clarify urgency', r'\b(?:urgent(?:ly)?|emergency|asap|immediately)\b'),
    )
    sentences = re.split(r'[.!?;\n]+|\bbut\b',text,flags=re.I)
    for level,pattern in patterns:
        for sentence in sentences:
            if re.search(pattern,sentence,re.I) and not re.search(r'\b(?:no (?:one|longer)|nobody|not (?:an? )?(?:urgent|emergency|trapped|blocked)|(?:exit|door) (?:is )?(?:clear|unblocked))\b',sentence,re.I):
                return {'level':level,'reason':sentence.strip()[:240]}
    return {}


def bid_facts(text):
    patterns={'Due date':r'(?:bid(?:s|ding)? (?:due|deadline)|proposals? due|pricing (?:is )?due)',
              'Door and hardware scope':r'(?:division 0?8|door schedule|door hardware|hollow metal|storefront|automatic doors?)',
              'Addenda and alternates':r'(?:addend(?:um|a)|alternates?|allowances?)',
              'Openings and hardware sets':r'(?:opening (?:no\.?|number|mark)|hardware (?:set|group)s?\s*[#:\d]|door (?:mark|number|tag))',
              'Specification sections':r'(?:08[ -](?:11|14|33|41|42|71)[ -]\d{2}|division (?:eight|0?8))',
              'Pricing exclusions':r'(?:by others|owner[- ]furnished|exclude(?:d)? from (?:scope|bid))',
              'Site walk':r'(?:site walk|pre[- ]bid (?:meeting|walk))'}
    result={}
    for label,pattern in patterns.items():
        lines=[line.strip()[:260] for line in text.splitlines() if re.search(r'\b'+pattern+r'\b',line,re.I) and not re.search(r'https?://',line,re.I)]
        if lines:result[label]=' · '.join(dict.fromkeys(lines))[:600]
    return result


def directory_index(request):
    crm=getattr(request.app.state,'crm_store',None)
    if not crm or not hasattr(crm,'list_contacts') or not hasattr(crm,'list_customers'):
        return {},{},{}
    from collections import defaultdict
    emails,phones,names=defaultdict(set),defaultdict(set),defaultdict(set)
    for contact in crm.list_contacts():
        key=(contact.get('customer_id') or '',contact.get('id') or '')
        if not key[1]:continue
        email=(contact.get('email') or '').strip().casefold()
        if '@' in email:emails[email].add(key)
        for field in ('cell_phone','phone_number'):
            phone=number_key(contact.get(field))
            if phone:phones[phone].add(key)
    for customer in crm.list_customers():
        name=' '.join((customer.get('company_name') or '').casefold().split())
        if name and customer.get('id'):names[name].add(customer['id'])
    return emails,phones,names


def number_key(value):
    digits=re.sub(r'\D','',value or '')
    if len(digits)==11 and digits.startswith('1'):digits=digits[1:]
    return digits if len(digits)>=10 else ''


def directory_links(index,row):
    emails,phones,names=index
    company=' '.join((row.get('customer') or '').casefold().split())
    companies=names.get(company,set())
    if row.get('channel')=='Phone':
        matches=phones.get(number_key(row.get('phone')),set())
    else:
        address=parseaddr(row.get('original_sender') or row.get('sender') or '')[1].casefold()
        matches=emails.get(address,set()) if not address.endswith('@prioritydoors.com') else set()
    if (row.get("vendor_onboarding") or {}).get("account") and len(companies)!=1:
        # A registration authority can represent an unrelated customer.
        return {}
    if len(companies)==1 and matches:
        matches={m for m in matches if m[0] in companies}
    if len(matches)==1:
        customer,contact=next(iter(matches))
        return {'customer_id':customer,'contact_id':contact}
    return {'customer_id':next(iter(companies))} if len(companies)==1 else {}
