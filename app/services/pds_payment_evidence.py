"""Read payment evidence and link only to an existing, unambiguous PDS payment."""
import re

from fastapi import HTTPException

from app.services import pds_bill_reading as bills, pds_inquiry_reading as reading, sdc_paid_receipts, statement_review

MARKER = re.compile(r'\[(?:example|training|reply example)\]|\b(?:(?:reply|response|training) example|example (?:reply|response)|for training)\b', re.I)
CONFIRMATION = re.compile(
    r'\b(?:remittance advice|payment (?:confirmation|advice|received|successful|processed|failed|declined)|'
    r'(?:proof|confirmation) of payment|we (?:have )?paid|received (?:your |a )?payment|'
    r'(?:your )?payment (?:has been|was|is) (?:processed|received|successful|complete[d]?)|'
    r'(?:invoice|bill)(?: #?\S*\d+)? (?:was |is |has been |marked (?:as )?)?paid|paid in full)\b', re.I)
UNSAFE = re.compile(
    r'\?|[€£¥]|\b(?:CAD|AUD|EUR|GBP|MXN|NZD|JPY|failed|revers\w*|not paid|pending|partial\w*|'
    r'unsuccessful|chargeback|returned|reject\w*|refund\w*|disput\w*|scheduled|declin\w*|not|never|awaiting|processing|cancel\w*|unpaid|'
    r'hold|do not|don.t|wrong|duplicate|incorrect|please check)\b', re.I)


def example(subject, body, sender):
    """Only explicit markers in the outer message can label a forwarded example."""
    _, _, cover = reading.forward(subject, body, sender)
    return bool(MARKER.search(subject) or MARKER.search(cover) or MARKER.match(body.lstrip()))


def one(values):
    distinct = {str(v).strip().casefold(): str(v).strip() for v in values if v}
    return next(iter(distinct.values())) if len(distinct) == 1 else ''


def payment(text, card):
    parties = re.findall(r'^[ \t]*(vendor|supplier|payee|customer|payer)[ \t]*:[ \t]*([^\r\n|]{2,100})', text, re.I | re.M)
    direction = one('Customer payment' if k.lower() in ('customer', 'payer') else 'Supplier payment' for k, _ in parties)
    kind = 'Card balance payment' if card else direction or 'Payment notice'
    amounts = re.findall(r'\b(?:payment amount|amount paid|total paid|payment of|amount received|amount)\s*[:|]?\s*(?:USD\s*)?\$?\s*([\d,]+(?:\.\d{2})?)(?![\d.])', text, re.I)
    amounts = {statement_review.cents(x) for x in amounts}
    dates = re.findall(r'^[ \t]*(?:(?:payment|transaction|posted) )?date\s*:\s*' + bills.DATE + r'\b', text, re.I | re.M)
    refs = re.findall(r'\b(?:confirmation|payment|transaction|receipt)\s*(?:id|number|no\.?|#|reference)\s*[:#]?\s*(' + bills.TOKEN + r')', text, re.I)
    labels, conflicts = bills.fields(text)
    invoices = [labels.get('bill_number'), *re.findall(r'\bJS\d{5,}\b', text, re.I)]
    cents = next(iter(amounts)) if len(amounts) == 1 else None
    facts = dict(kind=kind, party=one(v for _, v in parties) or card.get('vendor', ''),
                 amount=f'{cents // 100}.{cents % 100:02}' if cents and cents > 0 else card.get('amount', ''),
                 date=one(bills.date_value(d) for d in dates) or card.get('date', ''),
                 reference=one(refs), invoice_number=one(invoices))
    return facts, bool(conflicts or UNSAFE.search(text) or len(set(dates)) > 1 or
                       len({x.casefold() for x in refs}) > 1 or len(amounts) > 1)


def route(row, attachment):
    kind = row['kind']
    if kind not in ('Question', 'Payment inquiry', 'Supplier bill', 'Expense receipt', 'Invoice correspondence', 'Financial statement'):
        return
    subject, body, sender = row['subject'], row['body'], row['sender']
    _, original, cover = reading.forward(subject, body, sender)
    text = '\n'.join((subject, reading.email_request_text(original or body), attachment))
    card = sdc_paid_receipts.card_payment_notice(subject, body, sender)
    if not card and re.search(r'\b(?:credit card|card balance) payment (?:confirmation|received|processed)\b', text, re.I):
        card = {'vendor': ''}
    # A merchant's receipt may also say "payment successful".
    purchase = kind == 'Expense receipt' and not CONFIRMATION.search(subject) and not re.search(r'\b(?:invoice|bill|remittance|JS\d{5,})\b', text, re.I)
    if kind != 'Financial statement' and (card or (not purchase and CONFIRMATION.search(text))):
        facts, unsafe = payment(text, card)
        row.update(kind='Payment inquiry', lane='Accounting', payment_confirmation=facts,
                   routing_pending=bool(kind == 'Payment inquiry' and row.get('routing_pending')),
                   evidence_only=True, suggested_work='')
        row.pop('auto_intake', None)
        if card:
            row['auto_reason'] = 'Check the card balance payment against the statement. No new expense was recorded.'
        elif unsafe or row.get('warnings') or len(row.get('files', [])) > 1 or UNSAFE.search(cover):
            row['auto_reason'] = 'Check the payment details and the original message. No payment was recorded.'
        elif row.get('mail_trust') == 'office' and not row.get('moses_cc'):
            row['auto_intake'] = 'pending'
        else:
            row['auto_reason'] = 'Verify the payment notice and sender before linking it.'
    elif kind in ('Supplier bill', 'Expense receipt', 'Financial statement') and not row.get('auto_intake'):
        row.setdefault('auto_reason', 'Verify the sender and original document before filing.')


def link(req, row):
    from app.routers import accounting_ledger as ledger
    facts = row['payment_confirmation']
    direction = {'Supplier payment': 'sent', 'Customer payment': 'received'}.get(facts['kind'])
    if (not direction or not all(facts[k] for k in ('party', 'amount', 'invoice_number', 'date'))
            or row.get('mail_trust') != 'office' or row.get('moses_cc') or row.get('warnings') or row.get('auto_reason')):
        raise HTTPException(409, 'Confirm the payment direction, party, invoice, date and amount. No payment was recorded.')
    with ledger.LOCK:
        matches = [p for p in ledger.load(ledger.path(req, 'pds', 'payments'))
                   if p.get('direction') == direction and p.get('date') == facts['date']
                   and str(p.get('party')).strip().casefold() == facts['party'].casefold()
                   and str(p.get('reference_id')).strip().casefold() == facts['invoice_number'].casefold()
                   and statement_review.cents(p.get('amount')) == statement_review.cents(facts['amount'])
                   and (not p.get('payment_reference') or not facts['reference']
                        or str(p['payment_reference']).casefold() == facts['reference'].casefold())]
    if len(matches) != 1:
        raise HTTPException(409, 'No unique matching payment on file. Check the ledger before recording one.')
    return dict(record=matches[0]['id'], collection='payments', created=False, fields=facts)
