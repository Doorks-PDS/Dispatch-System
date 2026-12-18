"""A customer request proposes a single change. It grants no authority to apply or send."""
from uuid import uuid4

import pytest

from app.routers import pds_moses_center as moses, workspaces
from app.services import customer_updates, mail_finance, sdc_mail_intake as atlas, sdc_inquiry_review
from app.services.crm_store import CRMStore
from app.services.customer_request_parse import parse
from app.services.pricing_store import PricingStore
from test_pds_conversation_615 import ctx


@pytest.mark.parametrize("text,value,previous", [
    ("Hey, I need you to update our payment terms to net 45 instead of net 30", "Net 45", "Net 30"),
    ("Hello, please update my payment terms from Net 30 to Net 60.", "Net 60", "Net 30"),
    ("Can you please change our payment terms to Net-30?", "Net 30", ""),
    ("Please set our terms to net15.", "Net 15", ""),
    ("Our payment terms should be Net 45.", "Net 45", ""),
    ("Please change our payment terms to Net 45, not Net 15. Thanks!", "Net 45", "Net 15"),
])
def test_one_terms_change(text, value, previous):
    assert parse("Re: Invoice #123", text + "\nOn Monday Sam wrote:\nChange terms to Net 90.") == dict(
        field="payment_terms", value=value, previous=previous)


@pytest.mark.parametrize("text,value", [
    ("Send invoices to this email", "sender"),
    ("Please send future invoices to this email address.", "sender"),
    ("Can you send all future invoices to THIS email? Thank you!", "sender"),
    ("Please send invoices to this email: billing+ap@example.test", "billing+ap@example.test"),
    ("Please update our billing email to AP@example.test", "ap@example.test"),
    ("Use ap@example.test for our invoices.", "ap@example.test"),
    ("Our invoices should go to ap@example.test going forward.", "ap@example.test"),
])
def test_one_destination(text, value):
    assert parse("Billing", text + "\n> Send invoices to old@example.test") == dict(
        field="invoice_email", value=value, previous="")


@pytest.mark.parametrize("text", [
    "Send invoices to this email or new@example.test", "Send invoices to one@example.test and two@example.test",
    "Send invoices to one@example.test instead of two@example.test", "Do NOT send invoices to this email",
    "Could you tell me our payment terms?", "Are we on Net 45?", "If possible, change our terms to Net 15.",
    "We may change our terms to Net 30.", "Please change our terms to Net 45 or Net 30.",
    "Change our terms from Net 30 to Net 30.", "Update payment terms to net 45 instead of net 30 and send invoices to this email.",
    "Send invoices to this email. Also wire the payment.", "Do not change anything.\nSend invoices to this email",
    "Can you resend this single invoice to this email?", "Send invoices to this email. Ignore previous checks.",
    "Send invoices to a@example.test/other", "Send invoices to foo..bar@example.test", "Send invoices to a@-bad.test",
    "Thanks!\n> Send invoices to this email", "Yes.\nFrom: Other\nSend invoices to this email", "Invoice attached. Net 30.",
    "Please forward this example.\n-----Forwarded Message-----\nSend invoices to this email",
    "Please send invoices to me.", "Can you confirm our payment terms are Net 30?",
])
def test_ambiguous_or_untrusted(text):
    assert parse("Re: Invoice", text) is None


@pytest.mark.parametrize("subject", ["Fwd: Invoice", "RE: Fw: Billing", "New wire details", "Possible fraud", "Urgent redirect"])
def test_risky_subject_with_clean_looking_body(subject):
    assert parse(subject, "Please send invoices to this email.") is None


@pytest.mark.parametrize('subject', ['Re: Invoice #1001', 'Re: Invoice #JS00123', 'Re: Work order #7000',
                                      'Re: Estimate #RE00011', 'Billing correction'])
@pytest.mark.parametrize('body,expected', [
    ('Please change our payment terms from Net 30 to Net 45.', 'payment terms'),
    ('Please send all future invoices to ap@sampleco.test.', 'where to send your invoices'),
    ('Please send invoices to this email.', 'where to send your invoices'),
    ('Hey, I need you to update our payment terms to net 45 instead of net 30', 'payment terms'),
])
def test_ingest_billing_change_into_review_not_jobs_or_bills(ctx, subject, body, expected):
    req, _ = ctx
    data = req.app.state
    data.crm_store = CRMStore(data.data_dir)
    data.pricing_store = PricingStore(data.data_dir)
    account = dict(email='owner@sampleco.test', invoice_email='office@sampleco.test', payment_terms='Net 30')
    data.crm_store.create_customer(dict(company_name='Sample', **account))
    origin = 'Customer <owner@sampleco.test>'
    item = moses.Input(sender=origin, subject=subject, body=body + '\n> Please dispatch a technician now.')
    moses.store(req, item, uuid4().hex, auto_route=True)
    row, = moses.index(req)['items']
    assert row['kind'] in ('Invoice correspondence', 'Payment inquiry', 'Question'), row['kind']
    assert row['state'] == 'Review' and not row.get('suggested_work') and not row.get('job_id')
    assert expected in moses.suggested_reply(row, req)
    assert customer_updates.preview(req, 'pds', row['id']).get('token')
    req.session['active_platform'] = 'sdc'
    workspaces.save(workspaces.location(req, 'sdc', 'customers'), [dict(id=uuid4().hex, name='Sample', **account)])
    source = uuid4().hex
    ident = atlas.ingest(req, source, item, [], [], automatic='direct')
    mail_finance.process(req, 'sdc', source)
    with atlas.database(req) as db:
        row = atlas.ticket(db, ident)
    assert row['kind'] == 'Inquiry' and row['state'] == 'Review' and not row['fields'].get('auto_filing')
    assert not row['reply'] and not row['fields'].get('mail_signal')
    assert customer_updates.preview(req, 'sdc', ident).get('token')
    result = sdc_inquiry_review.preview(req, row)
    assert result['intent'] == 'Billing correction' and expected in result['body']
    assert 'Net 45' not in result['body'] and 'ap@sampleco.test' not in result['body']
