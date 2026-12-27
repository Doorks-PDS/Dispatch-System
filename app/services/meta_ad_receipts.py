"""Extract paid advertising receipts. A campaign budget or billing threshold is never a charge."""
from contextlib import closing
from email.utils import parseaddr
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


def read(subject, body, sender, attachment=''):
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
    amounts = _amounts(CHARGE.findall(labeled))
    totals = _amounts(TOTAL.findall(content))
    if re.search(r'(?im)^(?:(?:payment |transaction )?status:?\s*)?'
                 r'(?:paid|payment successful|paid in full|payment completed|payment received|successful payment)$', content):
        amounts |= _amounts(re.findall(r'^(?:payment |transaction )?amount' + SEP + MONEY, content, re.I | re.M))
        amounts = amounts or totals
    amount = next(iter(amounts)) if len(amounts) == 1 else None
    dates = {sdc_paid_receipts.iso_date(value) for value in DATE.findall(content)}
    date = next(iter(dates)) if len(dates) == 1 else ''
    ids = {}
    for label, value in REF.findall(text):
        ids.setdefault(label.casefold(), {})[value.casefold()] = value
    numbers = ids.get('transaction') or ids.get('payment') or ids.get('receipt') or {}
    reference = next(iter(numbers.values())) if len(numbers) == 1 else ''
    fields = dict(vendor=VENDOR, category='Advertising', date=date,
                  amount=str(amount) if amount and amount > 0 else '', reference=reference,
                  payment_method=' '.join(filter(None, [brand, '••'+ending if ending else ''])),
                  meta_ad_receipt=True, meta_transaction=bool(ids.get('transaction')))
    labels = re.findall(r'(?im)^(?:merchant|vendor|supplier|sold by)\s*:\s*([^\n|]+)', content)
    balances = re.findall(r'\b(?:balance due|remaining balance|amount due|total due)\b' + SEP +
                          r'(?:USD\s*)?\$?\s*([\d,.]+)', content, re.I)
    accounts = set(re.findall(r'\bad account(?: id)?' + SEP + r'(\d{4,})', text, re.I))
    bill, conflicts = pds_bill_reading.fields(text)
    reason = ''
    if not is_sender(origin) and not (not forwarded.get('original_sender') and SELLER.search(content)):
        reason = 'Verify the original Meta sender before filing this ad receipt.'
    elif (ISSUES.search(text + '\n' + cover) or needs_review(text) or needs_review(cover)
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
_SELECT = f"""SELECT t.id, t.kind, t.state, t.sender, t.reviewed_by, t.record_id, t.fields, t.warnings,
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


def _preview(row, prior, db=None):
    """Suggestions never authorize payment or change a ticket. Only detail views inspect a single file."""
    from app.services.sdc_inquiry_review import billing_question
    if _protected(row, prior) or billing_question(row['subject']+'\n'+row['body']):
        return None
    if prior.get('direct_delivery') and not is_sender(row['sender']):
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


def _review_check(row, prior):
    """Keep a possible match visible without changing the type or proposing financial data."""
    from app.services.sdc_inquiry_review import billing_question
    text = row['subject']+'\n'+row['body']
    if prior.get('direct_delivery') and not is_sender(row['sender']):
        return 'sender_check'
    if billing_question(text) or re.search(r'\b(?:please (?:send|provide)|can you (?:send|resend))\b',text,re.I):
        return 'question_check'
    if _EXCLUSION.search(text):
        return 'statement_check'
    return 'evidence_check'


def suggestions(db, ident=None, *, checks=None):
    """Offer untouched historical tickets for explicit review only."""
    query = _SELECT + """t.state='Review' AND t.reviewed_by='' AND t.record_id='' AND """ + _CANDIDATE
    if ident is not None:
        query += ' AND t.id=?'
    results = {}
    for row in db.execute(query, (ident,) if ident is not None else ()):
        prior = json.loads(row['fields'])
        if prior.get('meta_ad_receipt') and not missing_fields(prior):
            continue
        preview = _preview(row,prior,db if ident is not None else None)
        if preview:
            results[row['id']] = preview
        elif checks is not None and not _protected(row,prior) and not prior.get('meta_ad_receipt'):
            checks[row['id']] = _MANUAL_HINTS[_review_check(row,prior)]
    return results


def diagnostics(data_dir):
    """Bounded read-only audit of email text. Return counters only. Never open attachments or write data."""
    path = Path(data_dir) / 'business_workspaces/sdc/atlas_inbox.sqlite'
    if not path.is_file():
        return {'available': 0}
    counts = dict.fromkeys(('candidates expenses review review_unverified review_not_queued review_flagged '
        'review_checked review_incomplete recognized ready_for_review missing_amount missing_date missing_reference '
        'has_attachment multiple_attachments warnings protected unrecognized direct truncated '
        'sender_check question_check statement_check evidence_check paid_label date_label transaction_label subject_receipt').split(), 0)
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
                if row['kind']=='Expense receipt' and row['state'] in ('Filed','Linked expense'):
                    counts['expenses'] += 1
                if row['state']!='Review' or row['folder']=='Reviewed':
                    continue
                counts['review'] += 1
                prior = json.loads(row['fields'])
                reason = str(prior.get('auto_reason') or '').casefold()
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
                counts['paid_label'] += bool(CHARGE.search(content))
                counts['date_label'] += bool(DATE.search(content))
                counts['transaction_label'] += bool(REF.search(content))
                counts['subject_receipt'] += bool(re.search(r'\breceipts?\b',row['subject'],re.I))
                facts = _preview(row,prior)
                if not facts:
                    counts['unrecognized'] += 1
                    counts[_review_check(row,prior)] += 1
                    continue
                counts['recognized'] += 1
                counts['ready_for_review'] += facts['meta_review_ready']
                for key in facts['meta_missing']:
                    counts['missing_'+key] += 1
        return dict(counts,available=1)
    except (OSError,sqlite3.Error,ValueError,TypeError):
        return {'available': 0}
