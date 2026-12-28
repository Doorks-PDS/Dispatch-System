"""Extract paid advertising receipts. A campaign budget or billing threshold is never a charge."""
from contextlib import closing
from datetime import datetime
from email.utils import parseaddr, parsedate_to_datetime
from zoneinfo import ZoneInfo
import json
from pathlib import Path
import re
import sqlite3

from app.services import pds_bill_reading, pds_inquiry_reading as mail, sdc_paid_receipts, sdc_spending

VENDOR = 'Meta Platforms, Inc.'
BRAND = re.compile(r'\b(?:meta|facebook|instagram) (?:ads?|advertising)\b', re.I)
SELLER = re.compile(r'\b(?:Meta Platforms|Facebook),? Inc\.?', re.I)
DOMAINS = ('facebookmail.com', 'facebook.com', 'meta.com', 'instagram.com')
SEP = r'[ \t]*[:|#]?[ \t]*(?:\n[ \t]*)?'
STAMP = sdc_paid_receipts.STAMP
NUMBER = r'(?:\d{1,3}(?:,\d{3})+|\d{1,10})(?:\.\d{2})?'
MONEY = r'(?:(USD)\s*)?(\$)?\s*(' + NUMBER + r')(?![\d.,])(?:\s*(USD)\b)?'
DATE = re.compile(
    r'\b(?:(?:invoice\s*/\s*)?(?:payment|transaction|receipt) date(?: and time)?|'
    r'date (?:paid|charged|of (?:payment|transaction)|(?:and|&) time)|'
    r'(?:payment (?:received|processed|made)|charged|paid) on)' + SEP + '(' + STAMP + r')\b', re.I)
CHARGE = re.compile(
    r'\b(?:amount paid|total paid|you paid|paid amount|amount charged|total charged|charged today|'
    r'we charged you|you were charged|you(?: have|[’\x27]ve) been charged|amount you paid|'
    r'payment received(?: for)?|^paid)' + SEP + MONEY, re.I | re.M)
TOTAL = re.compile(r'^[ \t]*(?:invoice total|grand total|total(?: amount)?|amount billed)' + SEP + MONEY, re.I | re.M)
REF = re.compile(
    r'\b(transaction|payment|receipt)\s*(?:reference(?: number| id)?|number|no\.?|id|#)\s*[:#|]?\s*'
    r'((?=[A-Za-z0-9-]{4,100}(?![\w./-]))(?=[A-Za-z0-9-]*\d)[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*)(?![\w./-])', re.I)
ISSUES = re.compile(
    r'[€£¥₹]|\b(?:CAD|AUD|NZD|EUR|GBP|MXN|JPY|SGD|HKD|INR|BRL|CHF|CNY|ZAR|'
    r'failed|declined|unpaid|not paid|reversed|disputed|chargeback|refund\w*|reversal|fraud\w*|'
    r'unauthori[sz]ed|unrecogni[sz]ed|not (?:ours|mine|authori[sz]ed)|'
    r"(?:not|don['’]t|didn['’]t) (?:recogni[sz]e|authori[sz]e|approve|make|pay|charge)|"
    r'(?:payment|charge|transaction) (?:is |was )?(?:scheduled|pending|unsuccessful)|'
    r'(?:scheduled|pending|partial) (?:payment|charge|transaction)|'
    r'preauthoriz\w*|past due|trial credit|promotional credit|payment required|'
    r'payment (?:has )?not|incorrect|manual adjustment|test receipt|sample receipt|'
    r'purchase order|currency(?: code)?\s*[:=]\s*(?!USD\b)[A-Z]{3})\b|'
    r'\$\s*[\d,.]+\s+(?-i:(?!USD\b)[A-Z]{3})\b', re.I)


def is_sender(sender):
    address = parseaddr(sender or '')[1].casefold()
    local, _, host = address.partition('@')
    return bool(local and any(host == d or host.endswith('.' + d) for d in DOMAINS))


def _clean(text):
    text = re.sub(r'https?://\S+', '', text, flags=re.I)
    text = re.sub('[\u200b-\u200f\ufeff\u00ad]', '', text)
    text = re.sub(r'[^\S\n]+', ' ', text.replace('\r', '\n'))
    return '\n'.join(line.strip().lstrip('>').strip() for line in text.splitlines() if line.strip())


def _amounts(matches):
    return {sdc_spending.money(number.replace(',', '')) if prefix or dollar or suffix else None
            for prefix, dollar, number, suffix in matches}


# A payment descriptor explains how a vendor appears on a card. The actual
# statement, an unrelated descriptor or any conflicting text still requires review.
_DESCRIPTOR = re.compile(
    r"(?im)^(?:(?:this|the|your) (?:payment|transaction|charge)|it) (?:will |may )?appear(?:s)? on your "
    r"(?:(?:credit|debit) )?(?:card|bank) statement as[: ]+[ \"'“”]*"
    r"(?:facebk|facebook ads|meta ads) *\* *[a-z0-9]{4,30}[ \"'“”.]*$")
_EXCLUSION = re.compile(r'\b(?:please (?:send|provide)|can you (?:send|resend)|receipt of|card statement|bank statement)\b',re.I)



# Meta's ad receipt is distinct from its invoice. This disclaimer is printed
# on the receipt itself. Never remove an instruction in the forwarding note.
_DISCLAIMER = re.compile(r"(?im)^[ \t]*(?:this is not an invoice|this (?:receipt|email) is not an invoice)\.?[ \t]*$")
_HELP = re.compile(
    r"(?im)^[ \t]*(?:why (?:am i|was i|were you|you['’]re) (?:being )?(?:billed|charged)|"
    r"questions about (?:your |this )?(?:bill|payment|receipt)|need (?:more )?help|"
    r"was this email helpful|have (?:any )?questions|what is a (?:payment|billing) threshold)\?[ \t]*$")
_BILLED = re.compile(r"(?im)^[ \t]*amount billed" + SEP + MONEY)
_PAID_SENTENCE = re.compile(r"(?i)\b(?:your )?payment of " + MONEY + r" (?:has been |was |is )?(?:successful|received|processed)\b")
_SENT = re.compile(r"(?im)^[ \t>]*(?:sent|date):[ \t]*([^\r\n]+)")
_SUMMARY = re.compile(r"(?i)\bpayment summary\b")
_AD_RECEIPT = re.compile(r"(?i)\b(?:ads?|advertising) receipt\b")
_RECEIPT_FOR_ADS = re.compile(r"(?i)\breceipt for (?:your )?(?:(?:meta|facebook|instagram) )?(?:ads?|advertising)\b")
_SOURCE = re.compile(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', re.I)


def review_text(text):
    return _HELP.sub('',_DISCLAIMER.sub('',text))


def sent_day(stamp):
    """Read the calendar date printed in a single original Date/Sent header."""
    if not isinstance(stamp,str) or not stamp.strip():
        return ''
    try:
        value=parsedate_to_datetime(stamp)
        return value.date().isoformat()
    except (TypeError,ValueError,OverflowError):
        # Outlook: Tue, December 1, 2026 at 3:00 PM. No date-range fallback.
        m=re.match(r'(?i)^(?:[a-z]+,?\s+)?('+STAMP+r')(?=\s|,|$)',stamp.strip())
        return sdc_paid_receipts.iso_date(m[1]) if m else ''


def provider_day(email):
    """Only direct authenticated Meta mail may use its original provider issue date."""
    if not is_sender(email.get('from') or '') or mail.FORWARD.match(email.get('subject') or ''):
        return ''
    headers=email.get('headers') or {}
    if isinstance(headers,dict) and headers.get('date'):
        return sent_day(headers['date'])
    try:
        stamp=datetime.fromisoformat(email.get('created_at') or '')
        return stamp.astimezone(ZoneInfo('America/Los_Angeles')).date().isoformat() if stamp.tzinfo else ''
    except (TypeError,ValueError,OverflowError):
        return ''


def _account_ids(text):
    return set(re.findall(r'\b(?:ads? account(?: id)?|account id)' + SEP + r'(\d{4,})', text, re.I))


def read(subject, body, sender, attachment='', *, issued_on=''):
    """Return only labeled facts, with a blocking reason where evidence is incomplete."""
    if not is_sender(sender) and not re.search(r'\b(?:meta|facebook|instagram|ad account)\b', ' '.join((subject, sender, body, attachment)), re.I):
        return None
    forwarded, original, cover = mail.forward(subject, body, sender)
    origin = forwarded.get('original_sender') if forwarded else sender
    content = _clean('\n'.join((original or body, attachment)))
    text = _clean(subject) + '\n' + content
    if not (BRAND.search(text) or (is_sender(origin) or SELLER.search(text)) and
            re.search(r'\b(?:ad account|ads|advertising|ad spend)\b', text, re.I)):
        return None
    if not re.search(r'\breceipts?\b', text, re.I) and not (REF.search(content) and CHARGE.search(content)):
        return None
    # Keep the entire text for the conflict and payment checks below.
    if _EXCLUSION.search(_DESCRIPTOR.sub('',text) if is_sender(origin) else text):
        return None

    from app.services.mail_finance import instrument
    from app.services.sdc_purchase_mail import needs_review
    card_text = re.sub(r'(?im)\b(american express|amex|master ?card|visa|discover|card)\n(?=[*x•·\- ]*\d{4,5}\b)',
                       r'\1 ', _clean(cover) + '\n' + text)
    brand, ending, conflict = instrument(card_text)
    # A currency header can appear over the amount in an emailed table.
    labeled = re.sub(r'(?im)^((?:amount |total )?(?:paid|charged)) (?:in USD|\(USD\))' + SEP,
                     r'\1 USD ', content)
    amounts = _amounts(CHARGE.findall(labeled)) | _amounts(_PAID_SENTENCE.findall(labeled))
    totals = _amounts(TOTAL.findall(content))
    if re.search(r'(?im)^(?:(?:payment |transaction )?status:?\s*)?'
                 r'(?:paid|payment successful|paid in full|payment completed|payment received|successful payment)$', content):
        amounts |= _amounts(re.findall(r'^(?:payment |transaction )?amount' + SEP + MONEY, content, re.I | re.M))
        amounts = amounts or totals
    # "Amount billed" by itself can be an outstanding bill. Require a
    # complete, source-identified transaction receipt with its card details.
    billed = _amounts(_BILLED.findall(content))
    receipt = bool(is_sender(origin) and (_AD_RECEIPT.search(text) or _RECEIPT_FOR_ADS.search(text))
                   and _SUMMARY.search(content) and re.search(r'\bpayment method\b',content,re.I)
                   and re.search(r'\btransaction\s*(?:number|id|#)',content,re.I)
                   and re.search(r'\b(?:billing reason|reference number|transaction for)\b',content,re.I)
                   and ending and billed)
    if receipt:
        amounts |= billed
    amount = next(iter(amounts)) if len(amounts) == 1 else None
    dates = {sdc_paid_receipts.iso_date(value) for value in DATE.findall(content)}
    date = next(iter(dates)) if len(dates) == 1 else ''
    date_source=''
    if not dates and receipt and not re.search(
            r'(?im)^(?:(?:invoice\s*/\s*)?(?:payment|transaction|receipt) date|date (?:paid|charged))\b', content):
        if forwarded:
            # A forward may be days later. Use only its original sent header.
            header = re.split(r'(?im)^[ \t>]*subject:', original[:1600], maxsplit=1)[0]
            stamps = _SENT.findall(header)
            date = sent_day(stamps[0]) if len(stamps)==1 else ''
        else:
            date = sdc_spending.expense_date(issued_on)
        if date:
            date_source='Original Meta receipt date'

    ids = {}
    for label, value in REF.findall(text):
        ids.setdefault(label.casefold(), {})[value.casefold()] = value
    numbers = ids.get('transaction') or ids.get('payment') or ids.get('receipt') or {}
    reference = next(iter(numbers.values())) if len(numbers) == 1 else ''
    fields = dict(vendor=VENDOR, category='Advertising', date=date,
                  amount=str(amount) if amount and amount > 0 else '', reference=reference,
                  payment_method=' '.join(filter(None, [brand, '••'+ending if ending else ''])),
                  meta_ad_receipt=True, meta_transaction=bool(ids.get('transaction')))
    if date_source:
        fields.update(meta_date_source=date_source, meta_issued_on=date)
    labels = re.findall(r'(?im)^(?:merchant|vendor|supplier|sold by)\s*:\s*([^\n|]+)', content)
    balances = re.findall(r'\b(?:balance due|remaining balance|amount due|total due)\b' + SEP +
                          r'(?:USD\s*)?\$?\s*([\d,.]+)', content, re.I)
    accounts = _account_ids(text)
    bill, conflicts = pds_bill_reading.fields(text)
    reason = ''
    if not is_sender(origin) and not (not forwarded.get('original_sender') and SELLER.search(content)):
        reason = 'Verify the original Meta sender before filing this ad receipt.'
    elif (ISSUES.search(text + '\n' + cover) or needs_review(review_text(text) if is_sender(origin) else text) or needs_review(cover)
          or conflicts or bill.get('bill_number') or bill.get('po_number') or bill.get('due_date')
          or any(sdc_spending.money(b.replace(',', '')) != 0 for b in balances)
          or re.search(r'\b(?:balance due|remaining balance|amount due|total due)\b', content, re.I) and not balances
          or re.search(r'\b(?:amount|date|paid|charged|transaction|receipt|invoice)\s*[:#]|\$', cover, re.I)
          or re.search(r'\b(?:amount|total) paid\s*[:|]?\s*(?:USD\s*)?[-(]', labeled, re.I)
          or re.search(r'(?im)^(?:re:|on .+ wrote:|from:)', text)):
        reason = 'Review the Meta email for a question, adjustment, unpaid balance or different currency.'
    elif any(not ad_merchant(name) for name in labels) or len(accounts) > 1 or conflict:
        reason = 'Compare the merchant, ad account and card on the original receipt.'
    elif not fields['amount'] or totals and totals != amounts:
        reason = 'Check the paid USD amount on the Meta receipt. A budget or billing threshold is insufficient.'
    elif not date:
        reason = 'Check the payment date on the Meta receipt.'
    elif not reference or reference in accounts or any(len(group) != 1 for group in ids.values()):
        reason = 'Check the transaction ID on the Meta receipt. The ad account ID identifies the account only.'
    if reference in accounts:
        fields['reference'] = ''
    if reason:
        fields['auto_reason'] = reason
    return fields


def ad_merchant(name):
    """Explicit ad merchants and card descriptors only, excluding Marketplace and unrelated merchants."""
    key = sdc_paid_receipts.merchant_key(name)
    return key in {'meta platforms', 'meta ads', 'facebook ads', 'instagram ads', 'meta advertising',
                   'facebook advertising', 'instagram advertising'} or bool(
        re.match(r'^\s*(?:facebk|facebook ads|meta ads)\s*\*\s*[a-z0-9]{4,}\b', str(name or ''), re.I))


def expense_key(name):
    return 'meta platforms' if ad_merchant(name) else sdc_paid_receipts.merchant_key(name)


# Use the same prefilter for aggregate diagnostics and historical review suggestions.
_CANDIDATE = """(subject LIKE '%receipt%' OR body LIKE '%receipt%' OR body LIKE '%transaction id%'
    OR body LIKE '%transaction number%' OR body LIKE '%payment id%')
    AND (subject LIKE '%meta ad%' OR subject LIKE '%facebook ad%' OR subject LIKE '%instagram ad%'
        OR body LIKE '%meta ad%' OR body LIKE '%facebook ad%' OR body LIKE '%instagram ad%'
        OR ((body LIKE '%ad account%' OR subject LIKE '%ad account%' OR subject LIKE '%for your ads%')
            AND (body LIKE '%meta platforms%' OR sender LIKE '%facebookmail.com%'
                OR original_sender LIKE '%facebookmail.com%' OR sender LIKE '%facebook.com%'
                OR sender LIKE '%meta.com%' OR sender LIKE '%instagram.com%')))"""


def description(reference):
    return 'Meta ads · Transaction ' + reference


def separate_transactions(rows, reference):
    """Only a prior Atlas transaction ID can rule out an otherwise identical charge."""
    return {'workspace:' + str(row['id']) for row in rows
            if row.get('id') and row.get('atlas_ticket_id') and row.get('created_by_id') == 'atlas'
            and row.get('vendor') == VENDOR and row.get('reference')
            and str(row['reference']).casefold() != reference.casefold()
            and row.get('description') == description(str(row['reference']))}


# Limit startup work to recent mail and a small number of bounded text previews.
_AUDIT_LIMIT = 100
_TEXT_LIMIT = 32000
_SELECT = f"""SELECT t.id, t.source, t.version, t.kind, t.state, t.sender, t.reviewed_by, t.record_id, t.fields, t.warnings,
        t.subject, substr(t.body,1,{_TEXT_LIMIT}) AS body, length(t.body)>{_TEXT_LIMIT} AS clipped,
        (SELECT folder FROM inbox_folders WHERE ticket=t.id) AS folder,
        EXISTS (SELECT 1 FROM replies WHERE ticket=t.id) AS replied,
        (SELECT count(*) FROM originals WHERE ticket=t.id) AS attachments
    FROM tickets t WHERE """


def missing_fields(fields):
    return [key for key in ('amount','date','reference') if not fields.get(key)]


def _protected(row, prior):
    return (row['state']!='Review' or row['reviewed_by'] or row['record_id'] or row['folder'] or row['replied']
            or row['kind'] not in ('Inquiry','Expense receipt','Supplier bill')
            or prior.get('auto_intake') in ('pending','waiting')
            or any(prior.get(k) for k in ('reply_example','purchase_notice','mail_signal','notes','auto_filing',
                    'related_ticket','customer_request','purchase_link','po_number','due_date')))


def _preview(row, prior, db=None, *, app=None):
    """Suggestions never authorize payment or change a ticket. Only detail views inspect a single file."""
    from app.services.sdc_inquiry_review import billing_question
    if _protected(row, prior) or billing_question(row['subject']+'\n'+row['body']):
        return None
    if _sender_check(row, prior, app):
        return None
    warnings = []
    attached = ''
    if row['attachments']==1 and db is not None:
        file = db.execute("""SELECT name,content FROM originals WHERE ticket=?
                             AND length(content) BETWEEN 1 AND 1048576""",(row['id'],)).fetchone()
        if file and (file['content'].startswith(b'%PDF-') or Path(file['name']).suffix.lower()=='.txt'):
            from app.routers.pds_moses_center import read_attachment
            attached = read_attachment(file['name'], file['content'], warnings)[0][:_TEXT_LIMIT]
    facts = read(row['subject'],row['body'],row['sender'],attached)
    if not facts:
        return None
    # Never replace an existing hold or previously captured receipt with weaker evidence.
    if prior.get('meta_ad_receipt'):
        for key in ('amount','date','reference','payment_method'):
            if prior.get(key):
                facts[key] = prior[key]
    missing = missing_fields(facts)
    reason = prior.get('auto_reason') or facts.get('auto_reason')
    hints = []
    if reason:
        hints.append(reason)
    if row['attachments']>1:
        hints.append('Compare all attachments. Check whether they represent separate charges.')
    elif row['attachments'] and not attached:
        hints.append('Open the attached original to check the transaction details.')
    if row['clipped'] or row['warnings']!='[]' or warnings:
        hints.append('Check the complete original before filing.')
    if missing:
        labels={'amount':'paid USD amount', 'date':'payment date', 'reference':'transaction ID'}
        hints.append('Verify and enter the '+', '.join(labels[k] for k in missing)+'.')
    facts.update(meta_review_ready=not hints, meta_missing=missing)
    hints.append('Confirm payment and check for a matching expense before filing.')
    prefix = 'Meta receipt. ' if prior.get('meta_ad_receipt') else 'Earlier Meta receipt. '
    facts['auto_reason'] = prefix + ' '.join(hints)
    return facts


_MANUAL_HINTS = {
    'sender_check': 'Verify the original sender. Atlas could not confirm a direct Meta address.',
    'question_check': 'This may be a request for a receipt. Check the original message before replying.',
    'statement_check': 'Check whether this is a paid receipt or a statement notice.',
    'evidence_check': 'Check the original for a Meta ads payment, transaction ID and payment date.',
}


def _review_check(row, prior, *, app=None):
    """Keep a possible match visible without changing the type or proposing financial data."""
    from app.services.sdc_inquiry_review import billing_question
    text = row['subject']+'\n'+row['body']
    if _sender_check(row, prior, app):
        return 'sender_check'
    if billing_question(text) or re.search(r'\b(?:please (?:send|provide)|can you (?:send|resend))\b',text,re.I):
        return 'question_check'
    if _EXCLUSION.search(text):
        return 'statement_check'
    return 'evidence_check'


def suggestions(db, ident=None, *, checks=None, app=None):
    """Offer untouched historical tickets for explicit review only."""
    query = _SELECT + """t.state='Review' AND t.reviewed_by='' AND t.record_id='' AND """ + _CANDIDATE
    if ident is not None:
        query += ' AND t.id=?'
    results = {}
    for row in db.execute(query, (ident,) if ident is not None else ()):
        prior = json.loads(row['fields'])
        if prior.get('meta_ad_receipt') and not missing_fields(prior):
            continue
        preview = _preview(row,prior,db if ident is not None else None, app=app)
        if preview:
            results[row['id']] = preview
        elif checks is not None and not _protected(row,prior) and not prior.get('meta_ad_receipt'):
            checks[row['id']] = _MANUAL_HINTS[_review_check(row,prior,app=app)]
    return results


def _forward_identity(app):
    from app.services.sdc_atlas_delivery import sender as configured_sender
    configured = configured_sender()
    users = getattr(getattr(app, 'state', None), 'users_store', None)
    try:
        admins = {str(u.get('email') or '').strip().casefold() for u in users.list_users()
                  if u.get('active', True) and u.get('role') == 'office_admin'} if users else set()
    except (AttributeError, ValueError, TypeError, OSError):
        admins = set()
    return configured, admins


FORWARD_REASON = 'Verify the original Meta sender and payment before filing this receipt.'
RETRY_REASONS = frozenset({
    FORWARD_REASON,
    'Verify the original Meta sender before filing this ad receipt.',
    'Check the paid USD amount on the Meta receipt. A budget or billing threshold is insufficient.',
})


def _verified(prior):
    return any(prior.get(key) is True for key in ('direct_delivery', 'atlas_forward', 'meta_forward_verified'))


def _trusted(app, sender):
    from app.services.atlas_forwarders import trusted
    return app is not None and bool(trusted(app, sender))


def _sender_check(row, prior, app):
    if not _verified(prior) or is_sender(row['sender']):
        return False
    if not _trusted(app, row['sender']):
        return True
    forward, original, _ = mail.forward(row['subject'], row['body'], row['sender'])
    return not original or not is_sender(forward.get('original_sender'))


def _matches_draft(row, prior, facts, origin):
    """The old Inquiry parser used the sender label as vendor. Accept only labels present in this message."""
    if any(prior.get(k) and prior[k] != facts.get(k) for k in ('reference', 'date', 'payment_method')):
        return False
    if prior.get('amount') and sdc_spending.money(prior['amount']) != sdc_spending.money(facts['amount']):
        return False
    vendor = str(prior.get('vendor') or '').strip().casefold()
    if not vendor or ad_merchant(vendor):
        return True
    header = mail.FROM.search(row['body'])
    for address in (origin, row['sender'], header[1] if header else ''):
        name, mailbox = mail.mailbox(address)
        if vendor in {v.strip().casefold() for v in (address, name, mailbox, 'From: '+address)}:
            return True
    return False


def retry_sources(db, app):
    """Retry untouched DMARC-verified copies only after approval of the exact outer sender."""
    query = _SELECT + """t.rowid IN (SELECT rowid FROM tickets ORDER BY rowid DESC LIMIT 1000)
        AND t.state='Review' AND t.reviewed_by='' AND t.record_id='' AND t.warnings='[]'
        AND ((t.version=2 AND t.kind='Inquiry' AND json_extract(t.fields,'$.direct_delivery')=1
                AND json_extract(t.fields,'$.auto_intake')='checked')
          OR (t.version=1 AND t.kind='Expense receipt' AND json_extract(t.fields,'$.meta_forward_verified')=1))
        AND """ + _CANDIDATE + ' ORDER BY t.rowid DESC LIMIT ?'
    for row in db.execute(query, (_AUDIT_LIMIT,)):
        prior = json.loads(row['fields'])
        if (_protected(row, prior) or row['clipped'] or row['attachments'] or prior.get('meta_retry')
                or not _SOURCE.fullmatch(row['source'] or '') or not _verified(prior)):
            continue
        if row['kind'] == 'Inquiry':
            if prior.get('direct_delivery') is not True or prior.get('amount') or prior.get('auto_reason'):
                continue
        elif (prior.get('meta_forward_verified') is not True or prior.get('meta_ad_receipt') is not True
              or prior.get('auto_intake') or prior.get('auto_reason') not in RETRY_REASONS):
            continue
        if not _trusted(app, row['sender']):
            continue
        forward, original, _ = mail.forward(row['subject'], row['body'], row['sender'])
        origin = forward.get('original_sender')
        if not original or not is_sender(origin):
            continue
        facts = read(row['subject'], row['body'], row['sender'])
        if not facts or facts.get('auto_reason') or not facts['meta_transaction'] or missing_fields(facts):
            continue
        if _matches_draft(row, prior, facts, origin):
            yield row, prior, facts


def transaction_conflict(db, row):
    """One transaction cannot be attributed to two accounts or two contradictory charges."""
    fields = row['fields']
    if not fields.get('meta_transaction') or not fields.get('reference'):
        return ''
    accounts = _account_ids(row['subject']+'\n'+row['body'])
    rows = db.execute("""SELECT subject, body, fields FROM tickets
        WHERE id<>? AND kind='Expense receipt' AND state IN ('Review','Filed','Linked expense')
          AND json_extract(fields,'$.meta_transaction')=1
          AND json_extract(fields,'$.reference')=? COLLATE NOCASE""", (row['id'], fields['reference']))
    for saved in rows:
        earlier = json.loads(saved['fields'])
        previous = _account_ids(saved['subject']+'\n'+saved['body'])
        if previous and accounts and accounts != previous:
            return 'Compare the ad accounts. This transaction ID appears under different accounts.'
        if any(earlier.get(k) and fields.get(k) and earlier[k] != fields[k] for k in ('date', 'payment_method')) or (
                earlier.get('amount') and fields.get('amount') and
                sdc_spending.money(earlier['amount']) != sdc_spending.money(fields['amount'])):
            return 'Compare the receipt copies. The amount, date or card differs for this transaction ID.'
    return ''


def diagnostics(data_dir, app=None):
    """Bounded read-only audit of email text. Return counters only. Never open attachments or write data."""
    path = Path(data_dir) / 'business_workspaces/sdc/atlas_inbox.sqlite'
    if not path.is_file():
        return {'available': 0}
    counts = dict.fromkeys(('candidates expenses review review_unverified review_not_queued review_flagged '
        'review_checked review_incomplete recognized ready_for_review missing_amount missing_date missing_reference '
        'has_attachment multiple_attachments warnings protected unrecognized direct truncated '
        'sender_check question_check statement_check evidence_check paid_label date_label transaction_label subject_receipt').split(), 0)
    configured, admins = _forward_identity(app)
    indicators={
        'raw_sent':r'(?im)^sent\s*:',
        'raw_date':r'(?im)^date\s*:',
        'raw_from':r'(?im)^from\s*:',
        'raw_subject':r'(?im)^subject\s*:',
        'raw_meta_domain':r'(?i)@(?:[a-z0-9.-]+\.)?(?:meta\.com|facebook(?:mail)?\.com|instagram\.com)\b',
        'raw_dollar_amount':r'\$\s*[\d,.]+',
        'date_plain':r'(?im)^date\s*[:|]?\s*\d',
        'payment_method_label':r'(?i)\bpayment method\b',
        'amount_billed':r'(?i)\bamount billed\b',
        'payment_summary':r'(?i)\bpayment summary\b',
        'date_range':r'(?i)\bdate range\b',
        'reference_number':r'(?i)\breference number\b',
        'currency_usd':r'(?i)\bUSD\b',
        'amount_label':r'(?im)^amount\s*[:|]?\s*(?:USD|\$|\d)',
        'card_descriptor':r'(?i)\b(?:FACEBK|META ADS)\s*\*',
        'paid_status':r'(?im)^(?:(?:payment )?status[: ]+)?paid\b',
        'receipt_disclaimer':_DISCLAIMER,
        'text_questions':r'\?',
        'card_digits':r'(?i)\b(?:master ?card|amex|american express|visa|discover|card)\b[\s*•·:x-]*\d{4,5}\b',
        'forwarded_sent':_SENT,
        'successful_payment':_PAID_SENTENCE,
        'payment_heading':r'(?im)^payment(?: amount)?[: ]*$',
        'statement_descriptor':_DESCRIPTOR,
    }
    counts.update(dict.fromkeys((*indicators,'forwarded','forwarded_meta_origin','sender_is_meta',
        'sender_is_configured','sender_is_admin','sender_sdc_domain','summary_amount_read','has_card',
        'recognized_summary','sender_is_sdc_configured_forward','has_date_header','header_date_only',
        'authenticated_delivery','source_uuid','inquiry_v2','inquiry_v2_provider_id','receipt_after_brand',
        'receipt_before_brand','forward_label','forward_separator','from_line','original_with_text',
        'usd_no_paid_label','unlabeled_dollars','inquiry_vendor','inquiry_reference','inquiry_payment_method',
        'inquiry_date','reader_sender','reader_hold','reader_conflict','reader_amount','reader_date',
        'reader_reference','reader_other','reader_complete','reader_none','date_from_forward','date_from_payment'),0))
    # Only cardinalities are returned. Never include an address, ad account,
    # receipt, amount, expense identifier or any fragment of an email in logs.
    counts.update(dict.fromkeys((
        'created_expenses', 'linked_expenses', 'retry_created', 'retry_linked', 'retry_held',
        'duplicate_flags', 'conflict_flags', 'untrusted_forwards', 'verified_forwards',
        'verified_awaiting_approval', 'approval_eligible', 'sender_trusted', 'v1_receipt', 'v1_verified',
        'historical_field_conflict', 'different_account_flags', 'same_transaction_conflict',
    ), 0))
    distinct_expenses = set()
    transaction_accounts = {}
    transaction_counts = {}
    authenticated_forwarders = set()
    untrusted_forwarders = set()
    authenticated_in_review = set()
    try:
        with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro', uri=True, timeout=1)) as db:
            db.row_factory = sqlite3.Row
            query = _SELECT + """t.rowid IN (SELECT rowid FROM tickets ORDER BY rowid DESC LIMIT 1000)
                AND NOT EXISTS (SELECT 1 FROM inbox_folders WHERE ticket=t.id AND folder='Trash')
                AND """ + _CANDIDATE + ' ORDER BY t.rowid DESC LIMIT ?'
            counts['truncated'] = int(bool(db.execute('SELECT 1 FROM tickets LIMIT 1 OFFSET 1000').fetchone()))
            for row in db.execute(query,(_AUDIT_LIMIT+1,)):
                if counts['candidates'] == _AUDIT_LIMIT:
                    counts['truncated'] = 1
                    break
                counts['candidates'] += 1
                prior = json.loads(row['fields'])
                reason = str(prior.get('auto_reason') or '').casefold()
                is_review = row['state']=='Review' and row['folder']!='Reviewed'
                by = mail.mailbox(row['sender'] or '')[1].casefold()
                forwarded,original,_=mail.forward(row['subject'],row['body'],row['sender'])
                origin=forwarded.get('original_sender') or ''
                check=read(row['subject'],row['body'],row['sender']) or {}
                ref = (check.get('reference') if check.get('meta_transaction') else
                       prior.get('reference') if prior.get('meta_transaction') else '')
                if ref:
                    key = str(ref).strip().casefold()
                    transaction_counts[key] = transaction_counts.get(key, 0) + 1
                    transaction_accounts.setdefault(key, set()).update(_account_ids(row['subject']+'\n'+row['body']))
                if by and is_sender(origin) and _verified(prior):
                    counts['verified_forwards'] += 1
                    authenticated_forwarders.add(by)
                    if is_review:
                        authenticated_in_review.add(by)
                        if _trusted(app, row['sender']):
                            counts['sender_trusted'] += 1
                        else:
                            untrusted_forwarders.add(by)
                            counts['untrusted_forwards'] += 1
                            counts['verified_awaiting_approval'] += bool(check and not check.get('auto_reason'))
                if row['kind']=='Expense receipt' and row['state'] in ('Filed','Linked expense'):
                    counts['expenses'] += 1
                    if row['record_id']:
                        distinct_expenses.add(row['record_id'])
                    result = prior.get('auto_filing') or {}
                    if result.get('collection') == 'expenses':
                        created = bool(result.get('created'))
                        counts['created_expenses' if created else 'linked_expenses'] += 1
                        if prior.get('meta_retry'):
                            counts['retry_created' if created else 'retry_linked'] += 1
                if not is_review:
                    continue
                counts['review'] += 1
                counts['retry_held'] += bool(prior.get('meta_retry'))
                counts['duplicate_flags'] += bool(prior.get('related_ticket') or
                    any(v in reason for v in ('possible existing expense','receipt copies','duplicate','different accounts')))
                counts['conflict_flags'] += bool('compare' in reason or 'conflict' in reason)
                counts['different_account_flags'] += 'different accounts' in reason
                counts['same_transaction_conflict'] += 'receipt copies' in reason
                counts['v1_receipt'] += row['version']==1 and row['kind']=='Expense receipt'
                counts['v1_verified'] += row['version']==1 and prior.get('meta_forward_verified') is True
                if origin and check and not check.get('auto_reason'):
                    counts['historical_field_conflict'] += not _matches_draft(row, prior, check, origin)
                intake = prior.get('auto_intake')
                counts['review_unverified'] += intake is None and 'verify' in reason and 'sender' in reason
                counts['review_not_queued'] += intake is None and not reason
                counts['review_flagged'] += bool(reason)
                counts['review_checked'] += intake == 'checked'
                counts['review_incomplete'] += not all(prior.get(k) for k in ('amount','date','reference'))
                counts['has_attachment'] += bool(row['attachments'])
                counts['multiple_attachments'] += row['attachments']>1
                counts['warnings'] += row['warnings']!='[]'
                counts['direct'] += bool(prior.get('direct_delivery'))
                if _protected(row,prior):
                    counts['protected'] += 1
                    continue
                content = _clean(row['body'])
                counts['forwarded'] += bool(forwarded)
                counts['forwarded_meta_origin'] += bool(is_sender(origin))
                counts['sender_is_meta'] += bool(is_sender(row['sender']))
                counts['sender_is_configured'] += bool(by and by==configured)
                counts['sender_is_admin'] += bool(by and by in admins)
                counts['sender_sdc_domain'] += bool(by and configured and by.partition('@')[2]==configured.partition('@')[2])
                counts['sender_is_sdc_configured_forward'] += bool(forwarded and by and by==configured)
                counts['authenticated_delivery'] += _verified(prior)
                counts['source_uuid'] += bool(_SOURCE.fullmatch(row['source'] or ''))
                counts['inquiry_v2'] += row['kind']=='Inquiry' and row['version']==2
                counts['inquiry_v2_provider_id'] += row['kind']=='Inquiry' and row['version']==2 and bool(_SOURCE.fullmatch(row['source'] or ''))
                counts['receipt_after_brand'] += bool(_AD_RECEIPT.search(row['subject']))
                counts['receipt_before_brand'] += bool(_RECEIPT_FOR_ADS.search(row['subject']))
                counts['forward_label'] += bool(mail.FORWARD.match(row['subject']))
                counts['forward_separator'] += bool(mail.DIVIDER.search(row['body']))
                counts['from_line'] += bool(mail.FROM.search(row['body']))
                counts['original_with_text'] += bool(origin and original)
                counts['usd_no_paid_label'] += bool(re.search(r'\$\s*[\d,.]+',content) and not CHARGE.search(content))
                counts['unlabeled_dollars'] += bool(re.search(r'\$\s*[\d,.]+',content)
                                                     and not (TOTAL.search(content) or CHARGE.search(content)))
                counts['inquiry_vendor'] += bool(prior.get('vendor'))
                counts['inquiry_reference'] += bool(prior.get('reference'))
                counts['inquiry_payment_method'] += bool(prior.get('payment_method'))
                counts['inquiry_date'] += bool(prior.get('date'))
                dates=_SENT.findall(original)
                counts['has_date_header'] += bool(len(dates)==1 and sent_day(dates[0]))
                counts['header_date_only'] += bool(dates and not DATE.search(content))
                for label,pattern in indicators.items():
                    counts[label] += bool(re.search(pattern,content))
                counts['summary_amount_read'] += bool(_BILLED.search(content))
                if check:
                    issue = check.get('auto_reason','')
                    category = next((name for name, wording in (
                        ('sender','Verify the original Meta sender'), ('hold','Review the Meta email'),
                        ('conflict','Compare the merchant'), ('amount','Check the paid USD amount'),
                        ('date','Check the payment date'), ('reference','Check the transaction ID'))
                        if issue.startswith(wording)), 'other' if issue else 'complete')
                    counts['reader_'+category] += 1
                    counts['date_from_forward'] += bool(forwarded and check.get('meta_date_source'))
                    counts['date_from_payment'] += bool(check.get('date') and not check.get('meta_date_source'))
                else:
                    counts['reader_none'] += 1
                counts['has_card'] += bool(check.get('payment_method'))
                counts['recognized_summary'] += bool(check.get('meta_date_source'))
                counts['paid_label'] += bool(CHARGE.search(content))
                counts['date_label'] += bool(DATE.search(content))
                counts['transaction_label'] += bool(REF.search(content))
                counts['subject_receipt'] += bool(re.search(r'\breceipts?\b',row['subject'],re.I))
                facts = _preview(row,prior,app=app)
                if not facts:
                    counts['unrecognized'] += 1
                    counts[_review_check(row,prior,app=app)] += 1
                    continue
                counts['recognized'] += 1
                counts['ready_for_review'] += facts['meta_review_ready']
                for key in facts['meta_missing']:
                    counts['missing_'+key] += 1
            counts['approval_eligible'] = sum(1 for _ in retry_sources(db, app)) if app is not None else 0
        counts.update(
            distinct_expenses=len(distinct_expenses),
            unique_transactions=len(transaction_counts),
            duplicate_transactions=sum(n-1 for n in transaction_counts.values()),
            conflicting_accounts=sum(len(accounts)>1 for accounts in transaction_accounts.values()),
            unique_authenticated_forwarders=len(authenticated_forwarders),
            unique_review_forwarders=len(authenticated_in_review),
            unique_untrusted_forwarders=len(untrusted_forwarders),
        )
        return dict(counts,available=1)
    except (OSError,sqlite3.Error,ValueError,TypeError):
        return {'available': 0}
