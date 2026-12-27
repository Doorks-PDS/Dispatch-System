"""Synthetic incoming mail. Every ledger, inbox and provider is local to the fixture."""
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from reportlab.pdfgen.canvas import Canvas
from app.routers import pds_moses_center as center, sdc_accounting as routes
from app.services import mail_finance, meta_ad_receipts as ads, sdc_mail_intake as atlas, sdc_spending, statement_review
from test_pds_conversation_615 import ctx
from test_sdc_atlas_inbox_772 import req
from test_statement_review_774 import upload

SUBJECT = 'Your Meta ads receipt (Ad account ID: 87654321)'
SENDER = 'Meta for Business <ads-noreply@support.facebookmail.com>'
BODY = """Receipt for Example Advertising
Ad account ID: 87654321
Invoice/Payment Date
Dec 24, 2026, 5:30 PM
Transaction ID
54321-12345
Payment Method
American Express · 12345
Reference Number: FQ4325
Paid
$25.00 USD
You're being billed because you reached your $50.00 payment threshold.
Campaign one
$20.00
Campaign two
$5.00
Meta Platforms, Inc."""
FORWARD = '---------- Forwarded message ----------\nFrom: '+SENDER+'\nDate: Dec 25, 2026\nSubject: '+SUBJECT+'\n\n'
ADMIN = 'Owner <owner@example.test>'


def store(req, body=BODY, *, subject=SUBJECT, sender=SENDER, files=(), automatic='direct', warnings=None):
    source = str(uuid4())
    email = center.Input(subject=subject, body=body, sender=sender)
    ticket = atlas.ingest(req, source, email, files, warnings or [], automatic=automatic)
    mail_finance.process(req, 'sdc', source)
    with atlas.database(req) as db:
        return atlas.ticket(db, ticket)


def records(req):
    path = sdc_spending.paths(req)[0]
    return json.loads(path.read_text()) if path.exists() else []


def test_signed_provider_html_filing_and_retry(req, monkeypatch):
    source = str(uuid4())
    event = dict(type='email.received', data=dict(email_id=source, to=['atlas@team.resend.app']))
    html = '<div style="display:none">Paid $2.00</div><table>' + ''.join(
        '<tr><td>' + line + '</td></tr>' for line in BODY.splitlines()) + '</table>'
    email = {'subject': SUBJECT, 'html': html, 'from': SENDER, 'authentication': {'dmarc':'pass'}}
    monkeypatch.setattr(center, 'provider', lambda _: email)
    with ThreadPoolExecutor(4) as workers:
        events = list(workers.map(lambda _: center.receive(req, event), range(4)))
    assert len({result['id'] for result in events}) == 1
    row = routes.mail_ticket(req, events[0]['id'])
    assert row['kind'] == 'Expense receipt' and row['state'] == 'Filed'
    assert row['fields']['auto_filing']['created']
    [entry] = records(req)
    assert entry['id'] == row['record_id']
    assert entry['category'] == 'Advertising' and entry['vendor'] == ads.VENDOR
    assert entry['amount'] == '25.00' and entry['date'] == '2026-12-24'
    assert entry['reference'] == '54321-12345'
    assert entry['payment_method'] == 'American Express ••12345'
    assert entry['authorization_status'] == 'Pending Authorization'
    assert not (req.app.state.data_dir/'moses_center.sqlite').exists()
    assert atlas.listing(req)['items'][0]['filed_in'] == 'expenses'


@pytest.mark.parametrize('sender,auth,expected', [
    (SENDER, 'pass', 'Filed'), (SENDER, 'fail', 'Review'), (SENDER, None, 'Review'),
    ('Billing <ads@facebookmail.com.example.test>', 'pass', 'Review'),
    ('Billing <ads@indexfacebookmail.com>', 'pass', 'Review'),
    ('Forwarder <unknown@example.test>', 'pass', 'Review'),
    (ADMIN, 'pass', 'Filed'), (ADMIN, 'fail', 'Review'),
])
def test_direct_and_forward_sender_gates(req, monkeypatch, sender, auth, expected):
    req.app.state.users_store = SimpleNamespace(list_users=lambda: [
        dict(role='office_admin', email='owner@example.test', active=True)])
    forwarded = sender == ADMIN or sender.startswith('Forwarder')
    email = dict(subject='Fwd: '+SUBJECT if forwarded else SUBJECT,
                 text=FORWARD+BODY if forwarded else BODY,
                 authentication=dict(dmarc=auth), **{'from':sender})
    monkeypatch.setattr(center, 'provider', lambda _: email)
    event = dict(type='email.received', data=dict(email_id=str(uuid4()), to=['atlas@team.resend.app']))
    ticket = routes.mail_ticket(req, center.receive(req, event)['id'])
    assert ticket['state'] == expected
    assert len(records(req)) == (expected == 'Filed')
    if expected == 'Review':
        assert ticket['fields'].get('auto_reason')


@pytest.mark.parametrize('brand', ['Meta', 'Facebook', 'Instagram'])
@pytest.mark.parametrize('date', ['Dec 24, 2026', 'December 24, 2026', '24 Dec 2026', '2026-12-24', '12/24/2026'])
@pytest.mark.parametrize('charge', ['Paid\n$25.00 USD', 'Amount paid: USD 25.00', 'You paid $25', 'Total charged\n25.00 USD'])
def test_ads_layouts(brand, date, charge):
    body = BODY.replace('Dec 24, 2026', date).replace('Paid\n$25.00 USD', charge)
    result = ads.read(SUBJECT.replace('Meta',brand), body, SENDER)
    assert 'auto_reason' not in result and result['amount'] == '25.00'
    assert result['date'] == '2026-12-24' and result['reference'] == '54321-12345'


@pytest.mark.parametrize('change', [
    'Payment failed', 'Amount due: $23', 'Refund issued', 'Payment pending', 'Transaction ID: 4444-3333',
    'Ad account ID: 999999', 'Total charged: $30.00 USD', 'Payment Date: 12/25/2026',
    'Merchant: A different company', 'Amount paid: $30.00 CAD', 'Total: $35.00', 'Card ending 4545',
    'Visa · 12345', 'Do not file', 'Personal expense', 'Is this charge right?', 'Rejected payment',
    'I do not recognize this charge', 'PO # 123456', 'This payment is scheduled', 'Amount paid: USD 0',
    'Invoice # 4233', 'Please check this', 'Invoice number: 91234', 'Disputed', 'Chargeback',
    'We did not approve this payment.', 'I didn’t authorize this charge.', 'Please hold',
    'Pending charge', 'Currency code: THB', 'This is not ours', 'Possible fraud', 'Unauthorized'
])
def test_conflicts_no_posting(req, change):
    row = store(req, BODY+'\n'+change)
    assert row['state'] == 'Review' and row['fields'].get('auto_reason')
    assert not records(req)


@pytest.mark.parametrize('change', [
    ('Paid\n$25.00 USD', 'Budget: $25.00 USD'), ('Paid\n$25.00 USD', 'Payment threshold: $25.00'),
    ('Paid\n$25.00 USD', 'Paid\n$25.00 AUD'), ('Paid\n$25.00 USD', 'Paid\n0.00 USD'),
    ('Paid\n$25.00 USD', 'Paid\n$25.00 THB'), ('54321-12345', '87654321'),
    ('Paid\n$25.00 USD', 'Paid\n$25.123 USD'), ('Paid\n$25.00 USD', 'Paid\n-$25.00 USD'),
    ('Transaction ID', 'Ad set ID'), ('Invoice/Payment Date', 'Campaign date'),
    ('Invoice/Payment Date', 'Billed period'), ('Dec 24, 2026', '2026-02-30'),
])
def test_no_substituting_campaign_data_for_payment(req, change):
    row = store(req, BODY.replace(*change))
    assert row['state'] == 'Review' and row['fields'].get('auto_reason')
    assert not records(req)


def test_multiple_thresholds_and_duplicates(req):
    first = store(req)
    other = store(req, BODY.replace('54321-12345','65432-12345'))
    again = store(req, FORWARD+BODY, subject='FW: '+SUBJECT, sender=ADMIN, automatic=True)
    assert [first['state'],other['state'],again['state']] == ['Filed','Filed','Linked expense']
    assert again['record_id'] == first['record_id'] != other['record_id']
    assert len(records(req)) == 2
    changed = store(req, BODY.replace('$25.00', '$23.00'))
    assert changed['state'] == 'Review' and len(records(req)) == 2


def test_manual_entry_alias_held_until_confirmed(req):
    sdc_spending.save_expense(req, dict(vendor='Facebook Ads', amount='25.00', date='2026-12-24',
                                        category='Advertising', expense_scope='business'))
    row = store(req)
    assert row['state'] == 'Review' and len(records(req)) == 1
    assert len(routes.mail_ticket(req,row['id'])['expense_matches']) == 1


def test_pdf_and_covering_note(req):
    data = BytesIO()
    pdf = Canvas(data)
    canvas = pdf.beginText(40, 750)
    for line in BODY.splitlines():
        canvas.textLine(line)
    pdf.drawText(canvas)
    pdf.save()
    attachment = [('receipt.pdf',data.getvalue())]
    row = store(req, 'See attached', files=attachment)
    assert row['state'] == 'Filed' and row['fields']['amount'] == '25.00'
    assert routes.mail_original(req,row['id'],0).body == data.getvalue()
    for cover in ('Do not file this.', 'Was this the right amount?', 'Paid $45.00'):
        row = store(req, cover+'\n'+FORWARD+BODY, subject='FW: '+SUBJECT, sender=ADMIN, automatic=True)
        assert row['state'] == 'Review'
    assert len(records(req)) == 1


@pytest.mark.parametrize('receipt_first', [True, False])
def test_card_descriptor_does_not_double_spending(req, receipt_first):
    statement = (b'Date,Description,Card Member,Account #,Amount,Appears On Your Statement As,Category\n'
                 b'12/25/2026,FACEBK *QZ73425,Example,-12345,25.00,FACEBK *QZ73425,Business Services-Advertising Services\n')
    if receipt_first:
        store(req)
    doc = upload(req,'statement','activity.csv',statement)
    if not receipt_first:
        store(req)
    assert statement_review.sdc_report(req,doc['id'])['items'][0]['status'] == 'Receipt matched'
    overview = sdc_spending.overview(req,period='all')
    assert len(overview['items']) == 1 and overview['summary']['net'] == '25.00'


def test_historical_review_preview_and_aggregate_are_read_only(req):
    root = req.app.state.data_dir
    assert ads.diagnostics(root) == {'available':0}
    with atlas.database(req) as db:
        for key in ('missed','edited','moved','replied'):
            db.execute("""INSERT INTO tickets (id,source,received,subject,sender,original_sender,body,
                kind,fields,warnings,reviewed_by,version) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (key,key,'2026-12-25',SUBJECT,SENDER,SENDER,BODY,'Inquiry','{"auto_intake":"checked"}',
                 '[]','Office' if key=='edited' else '',2))
        db.execute("INSERT INTO inbox_folders VALUES ('moved','Reviewed')")
        db.execute("INSERT INTO replies VALUES ('replied','{}')")
    stats = ads.diagnostics(root)
    assert stats['candidates'] == 4
    assert stats['review'] == stats['review_checked'] == stats['review_incomplete'] == 3
    assert all(type(value) is int for value in stats.values())
    for _ in range(2):
        rows = {r['id']: r for r in atlas.listing(req)['items']}
        assert rows['missed']['kind'] == 'Expense receipt' and rows['missed']['reference'] == '54321-12345'
        assert all(rows[k]['kind']=='Inquiry' for k in ('edited','moved','replied'))
        ticket = routes.mail_ticket(req, 'missed')
        assert ticket['fields']['amount'] == '25.00' and 'Earlier Meta receipt' in ticket['fields']['auto_reason']
    with atlas.database(req) as db:
        assert db.execute("SELECT count(*) FROM tickets WHERE kind='Inquiry' AND version=2").fetchone()[0] == 4
    repeat = store(req)
    assert repeat['state'] == 'Review' and repeat['fields']['related_ticket'] == 'missed'
    assert not records(req)


def test_office_forward_to_moses_isolated(req,monkeypatch):
    req.session['active_platform'] = 'pds'
    req.app.state.users_store = SimpleNamespace(list_users=lambda: [
        dict(id='qa',role='office_admin', email='owner@example.test', active=True)])
    email = dict(subject='FW: '+SUBJECT,text=FORWARD+BODY,authentication=dict(dmarc='pass'), **{'from':ADMIN})
    monkeypatch.setattr(center, 'provider', lambda _: email)
    event = dict(type='email.received',data=dict(email_id=str(uuid4()),to=['moses@team.resend.app']))
    received = center.receive(req,event)
    with center.database(req) as db:
        row = json.loads(db.execute('SELECT data FROM cases WHERE id=?',(received['id'],)).fetchone()[0])
    assert row['kind']=='Expense receipt' and row['auto_filing']['collection']=='expenses'
    assert row['expense_review']['amount']=='25.00' and row['expense_review']['card_last4']=='2345'
    assert not records(req)


@pytest.mark.parametrize('status',['Payment status: Paid', 'Paid in full', 'Payment successful'])
def test_labeled_status_with_amount_and_split_card(req,status):
    body = BODY.replace('Paid\n$25.00 USD',status+'\nAmount: $25.00 USD').replace(' · 12345','\n•••12345')
    row = store(req,body)
    assert row['state'] == 'Filed'
    assert row['fields']['payment_method'] == 'American Express ••12345'


@pytest.mark.parametrize('note',['I do not recognize the charge', 'This transaction is disputed', 'Already filed',
                                  'Sample receipt', 'We didn’t authorize this.', 'Please do not upload'])
def test_forward_cover_overrides_proof(req,note):
    row = store(req,note+'\n'+FORWARD+BODY,subject='FW: '+SUBJECT,sender=ADMIN,automatic=True)
    assert row['state'] == 'Review' and not records(req)


def test_warning_or_mixed_invoices_keeps_ticket_for_review(req):
    first = store(req, warnings=['See original email for a missing attachment'])
    assert first['state'] == 'Review' and 'original' in first['fields']['auto_reason']
    changed = BODY.replace('54321-12345','222222-3333').replace('$25.00','$42.00')
    second = store(req, changed+'\nOrder summary\nInvoice # AB-7141\nInvoice total: $42.00')
    assert second['state'] == 'Review' and not records(req)


def test_retained_read_only_historical_preview_can_file_only_after_review(req):
    from fastapi import HTTPException
    with atlas.database(req) as db:
        db.execute("""INSERT INTO tickets (id,source,received,subject,sender,original_sender,body,
            kind,fields,warnings,version) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            ('old','source','2026-12-25',SUBJECT,SENDER,SENDER,BODY,'Inquiry','{"auto_intake":"checked"}','[]',2))
    row = routes.mail_ticket(req, 'old')
    payload = {key:row['fields'].get(key,'') for key in atlas.FIELDS}
    review = dict(version=row['version'], action='file', kind='Expense receipt', **payload)
    with pytest.raises(HTTPException,match='Confirm this expense was paid'):
        atlas.review(req, 'old', routes.MailReview(**review))
    assert not records(req)
    filed = atlas.review(req, 'old', routes.MailReview(**review,paid=True))
    assert filed['state']=='Filed' and len(records(req))==1
    assert store(req)['state']=='Linked expense' and len(records(req))==1
    counts=ads.diagnostics(req.app.state.data_dir)
    assert counts['expenses']==2 and counts['review']==0
