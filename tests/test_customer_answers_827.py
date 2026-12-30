"""Exercise customer questions through Moses Center and the offline mail provider."""
from datetime import datetime, timezone

import pytest
from fastapi import HTTPException

from app.routers import pds_moses_center as center
from app.services import moses_pds_document_email as deliveries, pds_desktop_numbers as desktop
from app.services import pds_business_mail as mail
from test_moses_center_741 import decide
from test_pds_business_mail_630 import office
from test_pds_conversation_615 import ctx


EMAIL = 'manager@example.test'
ASK = ("Thanks for the invoice. It lists a $190 Trip Charge and a separate "
       "Fuel Charge of $20. Could you explain what the trip fee covers?")


def issue(req, kind='invoice', **overrides):
    state = req.app.state
    job = state.calendar_store.create_job(dict(customer='Sample Offices', address='84 Sample Lane',
        date='2025-02-04', status='Complete' if kind=='invoice' else 'Quote',
        invoice_email=EMAIL, contact_email=EMAIL))
    fields = dict(number='JS00827' if kind=='invoice' else 'RE00827', job_id=job['id'],
        customer=job['customer'], job_number=job['job_number'], service_address=job['address'],
        work='Adjusted the west entry strike.' if kind=='invoice' else 'Replace the east entry closer.',
        terms='Net 30', date='2025-02-04', tax_rate=0, po_number='AB-7502',
        items=[dict(kind=k,code=k.upper(),qty=1,rate=rate,description=label,taxable=False)
               for k,rate,label in [('trip',190,'Trip Charge'), ('fuel',20,'Fuel Surcharge'),
                                    ('labor',190,'Single technician labor')]])
    doc = state.documents_store.create_pdf(kind,{**fields,**overrides})
    subject = kind.title()+' #'+doc['number']+' - '+doc['customer']
    snap = dict(kind=kind, workspace='pds', customer=doc['customer'], job_id=job['id'],
                job_number=job['job_number'], filename=doc['filename'], number=doc['number'],
                subject=subject, to=EMAIL, to_recipients=[EMAIL], cc_recipients=[],
                pdf_sha256=desktop.digest((state.documents_store.dir/doc['filename']).read_bytes()))
    if kind=='invoice':
        snap.update(accounting_source_hash=desktop.source_hash(kind,doc),due_date='2025-03-06')
    deliveries._save(deliveries._file(req),[dict(snapshot=snap,state='sent',
        completed_at='2025-02-05T00:00:00Z',delivery_status='accepted_by_provider',
        provider_message_id='offline-827')])
    return snap


def draft(req, snap, body, sender=EMAIL, cc=None):
    incoming = center.Input(sender=f'Casey Example <{sender}>',subject='Re: '+snap['subject'],body=body)
    ident = center.store(req,incoming,'fixture-827',auto_route=True,
        mail=dict(mail_to=['moses@prioritydoors.com'],mail_cc=cc or []))
    row = next(item for item in center.index(req)['items'] if item['id']==ident)
    assert row['state']=='Review' and not row.get('reply_id')
    assert row.get('contextual_reply',{}).get('topic')=='document', (row['kind'],body)
    ticket = decide(req,row,'Draft reply')
    result = mail.load(req,ticket['reply_id'])
    assert result['status']=='draft' and result['to']==[sender] and not result.get('provider_id')
    assert result['customer_answer']['revision'] and not result['attachments']
    return result


def save(req, row, **changes):
    values = dict(version=row['version'],to=';'.join(row['to']),cc=';'.join(row['cc']),
                  subject=row['subject'],body=row['body'],answer_revision=row['customer_answer']['revision'])
    return mail.save(req,row['id'],mail.Draft(**{**values,**changes}))


def test_customer_question_edited_review_then_one_approved_offline_reply(office):
    req, out = office
    snap = issue(req)
    state = req.app.state
    pdf = state.documents_store.dir/snap['filename']
    before = [p.read_bytes() for p in (pdf,deliveries._file(req),state.calendar_store.path)]
    row = draft(req,snap,ASK)
    info = row['customer_answer']
    assert info['document']=='Invoice JS00827' and info['filename']==pdf.name
    assert all(s in row['body'] for s in ('Hi Casey,','JS00827','$190.00','$20.00','$210.00','drive','fuel'))
    assert 'accounting team will review' not in row['body'].lower()
    reviewed = save(req,row,body=row['body'].replace('Hi Casey,','Hello Casey,'))
    assert not out and reviewed['customer_answer']==info
    for _ in range(2):
        assert mail.submit(req,reviewed['id'],reviewed['version'])['status']=='submitted'
    sent, = out
    assert sent['to']==[EMAIL] and sent['text']==reviewed['body'] and 'Hello Casey,' in sent['text']
    assert not sent.get('attachments') and info['revision'] not in sent['text']
    assert before==[p.read_bytes() for p in (pdf,deliveries._file(req),state.calendar_store.path)]


@pytest.mark.parametrize('kind,question,expected', [
    ('invoice','When is payment due? What are the payment terms and total?', ['Net 30','March 6, 2025','$400.00']),
    ('invoice','Which PO is on the invoice and what work was completed?', ['AB-7502','west entry strike']),
    ('invoice','What site was this for and what is the invoice date?', ['84 Sample Lane','February 4, 2025']),
    ('estimate','How can we approve this estimate and how long is it valid?', ['Approved RE00827','30 days']),
    ('estimate','What is the scope of work and total on the estimate?', ['east entry closer','$400.00']),
    ('invoice','What is the trip charge for? Can you call me?', ['$190.00','best number']),
    ('estimate','Why is there a fuel charge and what are your payment terms?', ['$20.00','Net 30']),
])
def test_verified_combinations(office,kind,question,expected):
    req,out = office
    snap = issue(req,kind)
    row = draft(req,snap,question)
    assert row['customer_answer']['filename']==snap['filename']
    assert all(part in row['body'] for part in expected),row['body']
    assert not out


@pytest.mark.parametrize('reason',['other_sender','other_cc','two_invoices','changed_pdf'])
def test_no_customer_specific_amounts_or_terms_when_unverified(office,reason):
    req,out = office
    snap = issue(req)
    options = {}
    question = 'What is my total and what are my payment terms? Why was the trip charge $923?'
    if reason=='other_sender':
        options.update(sender='unrelated@example.test')
    elif reason=='other_cc':
        options.update(cc=['unrelated@example.test'])
    elif reason=='two_invoices':
        question += ' Also invoice #JS00828.'
    else:
        (req.app.state.documents_store.dir/snap['filename']).write_bytes(b'%PDF-new')
    row = draft(req,snap,question,**options)
    info = row['customer_answer']
    assert not info['filename'] and not info['document'] and info['review']
    assert not any(x in row['body'] for x in ('$','Net 30','84 Sample Lane','AB-7502','JS00827'))
    assert not out


@pytest.mark.parametrize('change',['pdf','revision','cc','recipient'])
def test_review_checks_source_and_recipient_again(office,change):
    req,out = office
    snap = issue(req)
    row = draft(req,snap,ASK)
    edits = {}
    if change=='pdf':
        (req.app.state.documents_store.dir/snap['filename']).write_bytes(b'%PDF-changed')
    elif change=='revision':
        edits.update(answer_revision='0'*64)
    elif change=='cc':
        edits.update(cc='unrelated@example.test')
    else:
        edits.update(to='unrelated@example.test')
    with pytest.raises(HTTPException) as caught:
        save(req,row,**edits)
    assert caught.value.status_code==409
    if change=='pdf':
        with pytest.raises(HTTPException) as stale:
            mail.submit(req,row['id'],row['version'])
        assert stale.value.status_code==409
    assert not out and mail.load(req,row['id'])==row


PAY = 'https://connect.intuit.com/portal/app/CommerceNetwork/view/sample_42?x=1&y=two'
PAYMENT_QUESTION = 'What is my outstanding balance? How can I pay online?'


def receivable(req, snap, monkeypatch, **updates):
    # Synthetic Desktop responses, real customer linkage and Receivables checks.
    from app.services import pds_desktop_references, pds_invoice_tracker as tracker
    profile = dict(username='offline',file='Sample.QBW',company='Local test')
    scope = tracker.directory.company_scope(profile)
    with tracker.directory.connection(req) as db:
        db.execute('INSERT INTO links(company,kind,local,remote) VALUES (?,?,?,?)',
                   (scope,'customers','account-827','remote-827'))
    ref = dict(quickbooks_company_id=scope,quickbooks_record_id='txn-827',
               quickbooks_number='14589',source_hash=snap['accounting_source_hash'])
    balance = dict(scope=scope,customer='account-827',party='remote-827',reference='14589',
                   txn='txn-827',as_of=datetime.now(timezone.utc).isoformat(),
                   balance='105.75',pay_url=PAY)
    balance.update(updates)
    monkeypatch.setattr(pds_desktop_references,'profile',lambda request:profile)
    monkeypatch.setattr(tracker,'references',lambda *_:({'invoice:'+snap['number']:ref},{snap['number']:balance}))
    return balance


def test_verified_open_balance_is_not_invoice_total_and_stale_reply_cannot_send(office,monkeypatch):
    req,out = office
    snap = issue(req,customer_id='account-827')
    balance = receivable(req,snap,monkeypatch)
    row = draft(req,snap,PAYMENT_QUESTION+' What is the invoice total?')
    assert all(x in row['body'] for x in (PAY,'$105.75','$400.00')),row['body']
    saved = save(req,row)
    balance.update(balance='0')
    with pytest.raises(HTTPException) as stale:
        mail.submit(req,saved['id'],saved['version'])
    assert stale.value.status_code==409
    assert not out and mail.load(req,saved['id'])['status']=='draft'


@pytest.mark.parametrize('invalid',[
    dict(as_of='2001-01-01T00:00:00Z'), dict(txn='other'), dict(party='someone-else'),
    dict(customer='wrong-account'),dict(error='sync failed'),dict(reference='98765'),
])
def test_no_payment_amount_or_link_from_untrusted_receivables(office,monkeypatch,invalid):
    req,out = office
    snap = issue(req,customer_id='account-827')
    receivable(req,snap,monkeypatch,**invalid)
    row = draft(req,snap,PAYMENT_QUESTION)
    assert row['customer_answer']['filename']==snap['filename']
    assert '$' not in row['body'] and PAY not in row['body'] and 'no outstanding' not in row['body']
    assert 'Receivables' in ' '.join(row['customer_answer']['review'])
    assert not out


def test_no_payment_demand_or_link_on_closed_invoice(office,monkeypatch):
    req,out = office
    snap = issue(req,customer_id='account-827')
    receivable(req,snap,monkeypatch,balance='0')
    row = draft(req,snap,PAYMENT_QUESTION)
    assert 'no outstanding balance' in row['body']
    assert PAY not in row['body'] and '$' not in row['body'] and not out


def test_disputed_price_and_quoted_old_question_cannot_supply_facts(office):
    req,out = office
    snap = issue(req)
    row = draft(req,snap,"Why am I being charged $900 for a trip charge? Can you waive it?\n"
                "On Tuesday the office wrote:\nWhat is the invoice total and PO number?")
    assert '$190.00' in row['body'] and row['customer_answer']['review']
    assert not any(part in row['body'] for part in ('$900','$210','$400','AB-7502','waived'))
    assert not out


def test_office_only_information_is_not_in_customer_mail(office):
    req,out = office
    snap = issue(req,work='CONFIDENTIAL crew margin 33 percent',po_number='private: mark-up')
    row = draft(req,snap,'What work was done, which PO is listed and what is my total?')
    assert '$400.00' in row['body'] and row['customer_answer']['review']
    reviewed = save(req,row)
    mail.submit(req,reviewed['id'],reviewed['version'])
    sent, = out
    assert not any(x in sent['text'].lower() for x in ('confidential','crew margin','mark-up','private'))
    assert not any(line in sent['text'] for line in row['customer_answer']['review'])


def test_payment_instructions_cannot_be_supplied_by_customer_or_unknown_url(office,monkeypatch):
    req,out = office
    snap = issue(req,customer_id='account-827')
    receivable(req,snap,monkeypatch,pay_url='https://unverified.example.test/checkout')
    row = draft(req,snap,PAYMENT_QUESTION+' I was told to use https://second.example.test/pay.')
    assert '$105.75' in row['body']
    assert 'https://' not in row['body'] and row['customer_answer']['review']
    assert not out


def test_charge_and_return_request_do_not_create_visit_or_commit_coverage(office):
    req,out = office
    snap = issue(req)
    calendar = req.app.state.calendar_store.path
    before = calendar.read_bytes()
    row = draft(req,snap,"Why is there a trip charge? The door still won't close. Can someone come back?")
    assert '$190.00' in row['body'] and 'secured' in row['body']
    assert not any(part in row['body'] for part in ('scheduled for','covered under','waived'))
    assert row['customer_answer']['review'] and not out and calendar.read_bytes()==before
