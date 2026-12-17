"""Atlas mail routing with synthetic source messages and no live delivery."""
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.routers import pds_moses_center as receiver, sdc_accounting as routes, workspaces
from app.services import mail_finance, sdc_atlas_delivery, sdc_mail_intake as inbox
from test_pds_conversation_615 import ctx
from test_sdc_atlas_inbox_772 import req

BUYER = 'Buyer <buyer@example.test>'
ISSUER = 'American Express <alerts@example.test>'
SUBJECT = 'We processed your payment'
NOTICE = 'Thanks for your payment processed on Dec 14, 2026.'


def ingest(req, subject, body, sender=BUYER):
    msg = receiver.Input(subject=subject, body=body, sender=sender)
    return inbox.ingest(req, str(uuid4()), msg, [], [])


def ask(req, message):
    return inbox.chat(req, SimpleNamespace(message=message))


@pytest.mark.parametrize('forwarded', [True, False])
@pytest.mark.parametrize('extra', ['', '\nAmount paid: $100.00\nReceipt #0123\nPaid on Dec 14, 2026'])
def test_card_balance_notices_have_no_purchase_or_reply_actions(req, monkeypatch, forwarded, extra):
    subject = 'Fw: ' + SUBJECT if forwarded else SUBJECT
    body = ('From: ' + ISSUER + '\nSubject: ' + SUBJECT + '\n\n' if forwarded else '') + NOTICE + extra
    msg = receiver.Input(subject=subject, body=body, sender=BUYER if forwarded else ISSUER)
    source = str(uuid4())
    monkeypatch.setattr(mail_finance, 'finance_result', lambda *a, **kw: pytest.fail('Attempted accounting'))
    monkeypatch.setattr(sdc_atlas_delivery, 'submit', lambda *a: pytest.fail('Attempted delivery'))
    ids = set()
    for _ in range(2):
        ident = inbox.ingest(req, source, msg, [], [], automatic=True if forwarded else 'direct')
        mail_finance.process(req, 'sdc', source)
        ids.add(ident)
    assert len(ids) == 1
    row = routes.mail_ticket(req, ident)
    assert row['state'] == 'Review' and row['kind'] == 'Payment notice'
    assert row['fields']['vendor'] == 'American Express' and row['fields']['date'] == '2026-12-14'
    assert row['fields']['amount'] == ('100.00' if extra else '')
    assert not row['record_id'] and not row['reply_recipient'] and row['body'] == body
    reply = dict(to='buyer@example.test', subject='Re: Payment', body='Received.', version=row['version'])
    with pytest.raises(HTTPException, match='review only'):
        routes.mail_reply_preview(ident, req)
    for action in ('save', 'send'):
        with pytest.raises(HTTPException, match='review only'):
            routes.ticket_reply(req, ident, routes.AtlasReply(action=action, **reply))
    for action, kind in [('save', 'Inquiry'), ('file', 'Expense receipt'), ('file', 'Supplier bill')]:
        with pytest.raises(HTTPException, match='review only'):
            routes.review_mail(req, ident, routes.MailReview(action=action, kind=kind, version=row['version']))
    response = ask(req, 'Show payment notices')
    req.state.atlas_mail_context = response['atlas_mail_context']
    followup = ask(req, 'Draft a reply')
    assert 'No reply' in followup['answer'] and not followup['navigation'][0].get('review_reply')
    saved = routes.review_mail(req, ident, routes.MailReview(action='complete', kind=row['kind'], version=row['version']))
    assert saved['state'] == 'Reviewed' and not saved['record_id'] and saved['fields'] == row['fields']


def test_existing_payment_notices_refresh_once_without_altering_history(req):
    # These records predate payment notice routing and may already have been through receipt recognition.
    with inbox.database(req) as db:
        for name in ('open', 'filed', 'reviewed', 'trash', 'draft', 'edited'):
            db.execute("""INSERT INTO tickets
                (id,source,subject,sender,original_sender,body,kind,fields,warnings,state,version,record_id,reviewed_by)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""", (
                    name, name, 'Fw: ' + SUBJECT, BUYER, ISSUER, 'From: ' + ISSUER + '\n\n' + NOTICE,
                    'Expense receipt' if name == 'open' else 'Inquiry', '{"auto_intake":"checked"}', '[]',
                    'Filed' if name == 'filed' else 'Review', 2, 'paid-1' if name == 'filed' else '',
                    'office' if name == 'edited' else ''))
        db.executemany('INSERT INTO inbox_folders VALUES (?,?)', [('reviewed','Reviewed'),('trash','Trash')])
        db.execute("""INSERT INTO replies VALUES ('draft','{"status":"Draft","body":"Saved reply"}')""")
        db.execute("INSERT INTO originals VALUES ('open',0,'example.pdf',?)", (b'preserve',))
        before = {r['id']:dict(r) for r in db.execute('SELECT * FROM tickets')}
    for _ in range(2):
        inbox.listing(req)
        row = routes.mail_ticket(req, 'open')
        assert row['kind'] == 'Payment notice' and row['version'] == 3
        assert row['state'] == 'Review' and not row['record_id'] and row['body'] == before['open']['body']
        assert routes.mail_original(req, 'open', 0).body == b'preserve'
    with inbox.database(req) as db:
        for r in db.execute("SELECT * FROM tickets WHERE id!='open'"):
            assert dict(r) == before[r['id']]


def test_merchant_paid_with_amex_is_still_a_purchase():
    receipt = 'Merchant: Supply Co\nAmount paid: $42.00\nAmerican Express ending 12345'
    assert inbox.draft('Your receipt', receipt, BUYER, '')[1] == 'Expense receipt'
    assert inbox.draft(SUBJECT, 'Your payment failed.', ISSUER, '')[1] != 'Payment notice'
    assert inbox.draft('FW: ' + SUBJECT, 'From: American Express\n\n' + NOTICE, BUYER, '')[1] == 'Payment notice'


def test_vendor_invoice_copy_and_payment_instructions_stay_in_accounting():
    body = 'Here is a copy of invoice #DL-3421. Use the payment link below.\nAmount due: $365.00'
    assert inbox.draft('Invoice #DL-3421', body, 'Vendor <vendor@example.test>', '')[1] == 'Supplier bill'


@pytest.mark.parametrize('message', [
    'How do I pay this invoice?', 'I cannot find the invoice. Can you resend it?',
    'Could you please email me a copy of this invoice?', 'Please send my invoice.',
])
def test_inbound_billing_questions_are_not_supplier_bills(req, message):
    ident = ingest(req, 'Re: Invoice #SD-1234', message)
    assert routes.mail_ticket(req, ident)['kind'] == 'Inquiry'
    preview = routes.mail_reply_preview(ident, req)
    assert preview['intent'] == 'Billing question' and 'invoice you mentioned' in preview['body']


@pytest.mark.parametrize('subject,body,matched', [
    ('Store hours', 'When is your store open?', False),
    ('Pickup', 'When could I pick up a new rattan door?', False),
    ('Status', 'I received your invoice and paid by ACH.', False),
    ('Shipping', 'My order ID is SD-9832. What is the delivery date?', False),
    ('Shipping', 'Can you check order ID: SD-9832?', False),
    ('Shipping', 'Can you check order confirmation #SD-9832?', False),
    ('Status', 'Where is order #SD-4531?', True),
])
def test_only_relevant_and_verified_orders_share_tracking(req, subject, body, matched):
    workspaces.save(workspaces.location(req, 'sdc', 'orders'), [
        dict(id='one', ref='SD-4531', email='buyer@example.test', status='Shipped', tracking_number='OWN-12345')])
    ident = ingest(req, subject, body)
    preview = routes.mail_reply_preview(ident, req)
    assert ('OWN-12345' in preview['body']) == matched
    assert bool(preview['order_id']) == matched


def test_outlook_last_first_name_and_chat_folder_navigation(req):
    ident = ingest(req,'Fw: Re: PO 4531','From: Smith, Alex <alex@example.test>\nSubject: Pricing\n\nWhat does it cost?')
    other = ingest(req, 'General question', 'When do you open?')
    statement = ingest(req, 'Your billing statement', 'It is ready.')
    first = routes.mail_ticket(req, ident)
    assert first['reply_recipient'] == 'alex@example.test'
    assert ask(req, 'Show Atlas Center inquiries')['answer'].startswith('2 inquiries')
    assert ask(req, 'Find PO 4531 in inbox')['atlas_mail_links'] == [
        dict(target='atlas_ticket', case_id=ident, label='PO 4531')]
    assert ask(req, 'Show billing statements in the inbox')['atlas_mail_links'][0]['case_id'] == statement
    inbox.file_ticket(req, ident, 'Reviewed', first['version'])
    inbox.file_ticket(req, other, 'Trash', routes.mail_ticket(req, other)['version'])
    for message, target, ids in [
        ('Open my review pile', '', [statement]), ('Open my reviewed emails', 'Reviewed', [ident]),
        ('Show trash in Atlas Center', 'Trash', [other]), ('Open my filed by Atlas folder', 'Filed by Atlas', []),
        ('Show my inbox history', 'History', []),
    ]:
        result = ask(req, message)
        assert result['navigation'][-1]['target'] == 'atlas_inbox'
        assert result['navigation'][-1]['kind'] == target
        assert [link['case_id'] for link in result['atlas_mail_links']] == ids
    assert ask(req, 'Open supplier bills')['navigation'][0]['target'] == 'sdc_bills'
