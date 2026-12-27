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
    r'date (?:paid|of payment|(?:and|&) time)|paid on)' + SEP + '(' + STAMP + r')\b', re.I)
CHARGE = re.compile(
    r'\b(?:amount paid|total paid|you paid|paid amount|amount charged|total charged|charged today|'
    r'we charged you|you were charged|^paid)' + SEP + MONEY, re.I | re.M)
TOTAL = re.compile(r'^[ \t]*(?:invoice total|grand total|total(?: amount)?|amount billed)' + SEP + MONEY, re.I | re.M)
REF = re.compile(
    r'\b(transaction|payment|receipt)\s*(?:number|no\.?|id|#)\s*[:#|]?\s*'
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


def read(subject, body, sender, attachment=''):
    """Return only labeled facts, with a blocking reason where evidence is incomplete."""
    if not re.search(r'\b(?:meta|facebook|instagram|ad account)\b', ' '.join((subject, sender, body, attachment)), re.I):
        return None
    forwarded, original, cover = mail.forward(subject, body, sender)
    origin = forwarded.get('original_sender') if forwarded else sender
    content = _clean('\n'.join((original or body, attachment)))
    text = _clean(subject) + '\n' + content
    if not (BRAND.search(text) or (is_sender(origin) or SELLER.search(text)) and
            re.search(r'\b(?:ad account|ads|advertising|ad spend)\b', text, re.I)):
        return None
    if not re.search(r'\breceipt\b', text, re.I) and not (REF.search(content) and CHARGE.search(content)):
        return None
    if re.search(r'\b(?:please (?:send|provide)|can you (?:send|resend)|receipt of|card statement|bank statement)\b', text, re.I):
        return None

    from app.services.mail_finance import instrument
    from app.services.sdc_purchase_mail import needs_review
    card_text = re.sub(r'(?im)\b(american express|amex|master ?card|visa|discover|card)\n(?=[*x•·\- ]*\d{4,5}\b)',
                       r'\1 ', _clean(cover) + '\n' + text)
    brand, ending, conflict = instrument(card_text)
    amounts = _amounts(CHARGE.findall(content))
    totals = _amounts(TOTAL.findall(content))
    if not amounts and re.search(r'(?im)^(?:(?:payment )?status:?\s*)?(?:paid|payment successful|paid in full)$', content):
        amounts = totals or _amounts(re.findall(r'^amount' + SEP + MONEY, content, re.I | re.M))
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
          or re.search(r'\b(?:amount|total) paid\s*[:|]?\s*[-(]', content, re.I)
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
_CANDIDATE = """(subject LIKE '%receipt%' OR body LIKE '%receipt%' OR body LIKE '%transaction id%')
    AND (subject LIKE '%meta ad%' OR subject LIKE '%facebook ad%' OR subject LIKE '%instagram ad%'
        OR body LIKE '%meta ad%' OR body LIKE '%facebook ad%' OR body LIKE '%instagram ad%'
        OR (body LIKE '%ad account%' AND (body LIKE '%meta platforms%' OR original_sender LIKE '%@facebookmail.com%')))"""


def diagnostics(data_dir):
    """Count only. Never create a database, load originals, change a ticket or return message text."""
    path = Path(data_dir) / 'business_workspaces/sdc/atlas_inbox.sqlite'
    if not path.is_file():
        return {'available': 0}
    try:
        with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro', uri=True, timeout=1)) as db:
            db.row_factory = sqlite3.Row
            row = db.execute("""WITH ads AS (
                SELECT CASE WHEN state='Review' AND EXISTS (
                        SELECT 1 FROM inbox_folders WHERE ticket=tickets.id AND folder='Reviewed'
                    ) THEN 'Reviewed' ELSE state END AS state, kind,
                    json_extract(fields,'$.auto_intake') AS intake,
                    json_extract(fields,'$.auto_reason') AS reason,
                    json_extract(fields,'$.amount') AS amount, json_extract(fields,'$.date') AS day,
                    json_extract(fields,'$.reference') AS ref
                FROM tickets WHERE """ + _CANDIDATE + """
                AND NOT EXISTS (SELECT 1 FROM inbox_folders WHERE ticket=tickets.id AND folder='Trash'))
                SELECT count(*) candidates,
                    count(*) FILTER (WHERE state IN ('Filed','Linked expense') AND kind='Expense receipt') expenses,
                    count(*) FILTER (WHERE state='Review') review,
                    count(*) FILTER (WHERE state='Review' AND intake IS NULL AND reason LIKE '%verify%sender%') review_unverified,
                    count(*) FILTER (WHERE state='Review' AND intake IS NULL AND coalesce(reason,'')='') review_not_queued,
                    count(*) FILTER (WHERE state='Review' AND coalesce(reason,'')!='') review_flagged,
                    count(*) FILTER (WHERE state='Review' AND intake='checked') review_checked,
                    count(*) FILTER (WHERE state='Review' AND
                        (coalesce(amount,'')='' OR coalesce(ref,'')='' OR coalesce(day,'')='')) review_incomplete
                FROM ads""").fetchone()
            return dict(row, available=1)
    except (OSError, sqlite3.Error):
        return {'available': 0}


def description(reference):
    return 'Meta ads · Transaction ' + reference


def separate_transactions(rows, reference):
    """Only a prior Atlas transaction ID can rule out an otherwise identical charge."""
    return {'workspace:' + str(row['id']) for row in rows
            if row.get('id') and row.get('atlas_ticket_id') and row.get('created_by_id') == 'atlas'
            and row.get('vendor') == VENDOR and row.get('reference')
            and str(row['reference']).casefold() != reference.casefold()
            and row.get('description') == description(str(row['reference']))}


def suggestions(db, ident=None):
    """Historical tickets get a read-only preview. Keep their original state and all office decisions."""
    rows = db.execute("""SELECT id, subject, body, sender, fields FROM tickets t
        WHERE state='Review' AND kind IN ('Inquiry','Expense receipt','Supplier bill') AND reviewed_by=''
        AND record_id='' AND warnings='[]'
        AND json_extract(fields,'$.meta_ad_receipt') IS NULL
        AND coalesce(json_extract(fields,'$.auto_intake'),'') NOT IN ('pending','waiting')
        AND NOT EXISTS (SELECT 1 FROM replies WHERE ticket=t.id)
        AND NOT EXISTS (SELECT 1 FROM originals WHERE ticket=t.id)
        AND NOT EXISTS (SELECT 1 FROM inbox_folders WHERE ticket=t.id) AND """ + _CANDIDATE
        + (' AND t.id=?' if ident is not None else ''), (ident,) if ident is not None else ())
    results = {}
    for row in rows:
        prior = json.loads(row['fields'])
        if any(prior.get(key) for key in ('reply_example', 'purchase_notice', 'mail_signal', 'notes',
                'auto_filing', 'related_ticket', 'customer_request', 'purchase_link', 'po_number', 'due_date')):
            continue
        if prior.get('direct_delivery') and not is_sender(row['sender']):
            continue
        facts = read(row['subject'], row['body'], row['sender'])
        if facts and not facts.get('auto_reason'):
            facts['auto_reason'] = ('Earlier Meta receipt. Compare these suggested details with the original '
                                    'and confirm payment before filing.')
            results[row['id']] = facts
    return results
