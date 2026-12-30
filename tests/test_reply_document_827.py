"""Match replies against the actual PDS issuing pipeline with an offline provider."""
from contextlib import closing
from copy import deepcopy
import base64
import json
import sqlite3

import pytest

from app.services import moses_pds_document_email as mail, pds_desktop_numbers as desktop
from app.services.pds_reply_document import copy_pdf, resolve, reply_recipients_ok
from test_moses_document_email_format_608 import make_context as make_context


CUSTOMER = 'customer@example.test'


def issued(make_context, kind='invoice', **fields):
    c = make_context(kind)
    c.doc.update(items=[dict(kind='trip', code='TRIP', qty=1, rate=225, taxable=False)], terms='Net 30')
    c.request.app.state.documents_store.list_indexed_documents = lambda: [c.doc]
    c.request.app.state.documents_store.get_document = lambda filename: c.doc if filename == c.pdf.name else None
    proposed = mail.propose(c.request, kind, c.number, **fields)['proposal']
    assert mail.decide(c.request, proposed['id'], True)['sent']
    subject = json.loads(c.calls[0].data)['subject']
    c.row = dict(kind=kind.title()+' correspondence', subject='Re: '+subject,
                 body="Thanks for the billing details. Could you explain what the trip fee covers?",
                 sender='Customer <CUSTOMER@example.test>', contact=CUSTOMER,
                 mail_to=['moses@prioritydoors.com'], mail_cc=['reception@prioritydoors.com'])
    c.ledger = mail._file(c.request)
    return c


@pytest.mark.parametrize("kind", ["invoice", "estimate"])
def test_verified_original_audience_and_content_no_side_effects(make_context, kind):
    c = issued(make_context, kind)
    before = deepcopy((c.row, c.doc, c.job, c.pdf.read_bytes(), c.ledger.read_bytes()))
    doc = resolve(c.request, c.row)
    assert doc['items'][0]['rate'] == 225
    assert doc['number'] == c.number and doc['type'] == kind
    assert reply_recipients_ok(c.request, c.row, doc, [CUSTOMER, 'reception@prioritydoors.com'])
    assert not reply_recipients_ok(c.request, c.row, doc, ['billing@example.test'])
    assert not reply_recipients_ok(c.request, c.row, doc, [CUSTOMER, 'unexpected@example.test'])
    assert before == (c.row, c.doc, c.job, c.pdf.read_bytes(), c.ledger.read_bytes())
    assert len(c.calls) == 1


def test_previous_recipients_may_be_copied_and_replied_to(make_context):
    c = issued(make_context, recipients=dict(to=CUSTOMER, cc=['manager@example.test']))
    c.row.update(mail_cc=[CUSTOMER], sender='Manager <manager@example.test>', contact='manager@example.test')
    doc = resolve(c.request, c.row)
    assert doc and reply_recipients_ok(c.request, c.row, doc, ['manager@example.test', CUSTOMER])


@pytest.mark.parametrize("fields", [
    dict(sender='not-on-delivery@example.test', contact='not-on-delivery@example.test'),
    dict(sender='Customer <customer@example.test>, Additional <another@example.test>'),
    dict(contact='hidden@example.test'),
    dict(mail_cc=['added-person@example.test']),
    dict(mail_to=['customer@example.test','added-person@example.test']),
    dict(body='And what about JS00012?'),
    dict(body='Can you quote RE99999 too?'),
    dict(body='This is actually about invoice #314159.'),
    dict(subject='Re: General question', body="Can you explain?\n\n> Invoice #JS00001"),
    dict(subject='Re: Invoice #JS00001-2'), dict(subject='Re: Invoice #JS00002'),
    dict(received_at='2002-01-01T00:00:00Z'),
    dict(job_id='other'), dict(reply_job_id='other'), dict(job_number='1226-42'),
    dict(body='Was this the charge for job #1226-42?'),
    dict(directory_links={'customer_id':'wrong'}), dict(entered_by='user'),
    dict(moses_cc=True), dict(inbox_folder='Trash'), dict(channel='Phone'),
])
def test_no_match_for_conflicts_or_unverified_recipients(make_context, fields):
    c = issued(make_context)
    assert resolve(c.request, dict(c.row, **fields)) is None


@pytest.mark.parametrize('change', ['pdf', 'metadata', 'duplicate', 'job', 'voided', 'bounced',
                                   'pending', 'unconfirmed', 'corrupt', 'no-provider', 'revision'])
def test_changed_or_unconfirmed_delivery_invalidates_review(make_context, change):
    c = issued(make_context)
    doc = resolve(c.request, c.row)
    assert doc
    sent = mail._load(c.ledger)
    if change == 'pdf':
        c.pdf.write_bytes(b'%PDF-New version')
    elif change == 'metadata':
        c.doc['items'][0]['rate'] = 75
    elif change == 'duplicate':
        c.request.app.state.documents_store.list_indexed_documents = lambda: [c.doc, c.doc]
    elif change == 'job':
        c.job['customer']='Changed customer'
    elif change == 'voided':
        c.doc['status'] = 'Void'
    elif change == 'bounced':
        (c.ledger.parent/'moses_resend_delivery_events.json').write_text(json.dumps([dict(
            event_id='test', provider_message_id=sent[0]['provider_message_id'],
            delivery_status='bounced', occurred_at='2030-12-05T00:00:00Z')]))
    elif change == 'corrupt':
        c.ledger.write_text('unreadable')
    else:
        if change == 'no-provider':
            del sent[0]['provider_message_id']
        elif change == 'revision':
            previous = deepcopy(sent[0])
            previous['snapshot']['pdf_sha256']='a'*64
            sent.insert(0, previous)
        else:
            sent[0]['state'] = change
        mail._save(c.ledger, sent)
    assert resolve(c.request,c.row) is None
    assert not reply_recipients_ok(c.request,c.row,doc,[CUSTOMER])


@pytest.mark.parametrize('role', ['tech','lead','hybrid'])
def test_no_priced_field_access_even_with_office_session(make_context, role):
    c = issued(make_context)
    c.request.state.auth_user['role'] = role
    assert resolve(c.request,c.row) is None
    c.request.state.auth_user['role']='office_admin'
    c.request.session['active_platform']='sdc'
    assert resolve(c.request,c.row) is None


def test_reference_on_an_earlier_message_requires_same_author_and_a_direct_thread_link(make_context):
    c=issued(make_context)
    db_file=c.ledger.parent/'moses_intake.sqlite3'
    peer = dict(c.row, thread_key='linked', mail_id='<first@example.test>')
    with closing(sqlite3.connect(db_file)) as db, db:
        db.execute("CREATE TABLE cases(data TEXT)")
        db.execute("INSERT INTO cases VALUES (?)", (json.dumps(peer),))
    followup = dict(c.row,subject='Re: Charges',thread_key='linked')
    assert resolve(c.request,followup) is None
    followup['mail_refs']=['<first@example.test>']
    assert resolve(c.request,followup)['number']==c.number
    with closing(sqlite3.connect(db_file)) as db, db:
        db.execute("UPDATE cases SET data=?", (json.dumps(dict(peer,sender='unrelated@example.test')),))
    assert resolve(c.request,followup) is None


def test_trusted_office_forward_requires_an_original_recipient(make_context):
    c=issued(make_context)
    forwarded=dict(c.row, subject='FW: Charges', sender='reception@prioritydoors.com',
                   body=f"From: Customer <{CUSTOMER}>\nSubject: {c.row['subject']}\n\nWhy a trip fee?")
    assert resolve(c.request,forwarded) is None
    forwarded['mail_trust']='office'
    assert resolve(c.request,forwarded)['number']==c.number
    forwarded['body']=forwarded['body'].replace(CUSTOMER,'other@example.test')
    assert resolve(c.request,forwarded) is None


def test_desktop_number_must_still_match_the_issued_attachment(make_context, tmp_path, monkeypatch):
    numbered = tmp_path/'numbered.pdf'
    numbered.write_bytes(b'%PDF-QuickBooks numbered copy')
    monkeypatch.setattr(desktop, 'invoice_attachment', lambda *_: (numbered, 'QB-408'))
    c=issued(make_context)
    assert 'QB-408' in c.row['subject'] and c.number not in c.row['subject']
    doc=resolve(c.request,c.row)
    assert doc['number']==c.number and doc['issued_number']=='QB-408'
    assert resolve(c.request,dict(c.row,subject='Re: Payment reminder · QuickBooks #QB-408')) == doc
    numbered.write_bytes(b'%PDF-Different numbered copy')
    assert resolve(c.request,c.row) is None


@pytest.mark.parametrize('desktop_only, due_in', [(True, -14), (False, -14), (False, 0), (False, 5)])
def test_payment_reminder_after_desktop_confirmation_requires_current_verified_link(
        make_context, monkeypatch, desktop_only, due_in):
    from app.services import pds_reminder_email, pds_mail_routing
    c = issued(make_context)
    issued_pdf = c.ledger.parent / 'pds_desktop_pdfs'
    issued_pdf.mkdir()
    raw = b'%PDF-Numbered attachment'
    (issued_pdf / (desktop.digest(raw) + '.pdf')).write_bytes(raw)
    reference = dict(source_hash=desktop.source_hash('invoice', c.doc),
                     pdf_hash=desktop.digest(c.pdf.read_bytes()), quickbooks_number='220111',
                     numbered_pdf_sha256=desktop.digest(raw))
    refs = {'invoice:' + c.number: reference}
    monkeypatch.setattr(desktop, 'scoped_refs', lambda req: refs)
    title, _ = pds_reminder_email.reminder_copy(dict(number=c.number, qb_number='220111', due_in=due_in,
        status='Past due', due='2026-11-05', balance='225', desktop=desktop_only))
    row = dict(c.row, subject='Re: ' + title, mail_cc=pds_mail_routing.reminder_copies([CUSTOMER]))
    doc = resolve(c.request, row)
    assert doc['issued_number'] == '220111' and doc['number'] == c.number
    assert reply_recipients_ok(c.request, row, doc, [CUSTOMER, *row['mail_cc']])
    refs['invoice:JS00002'] = reference
    assert not resolve(c.request, row)
    del refs['invoice:JS00002']
    reference['source_hash'] = 'stale'
    assert not resolve(c.request, row)
    refs.clear()
    assert not resolve(c.request, row)


def test_latest_revision_must_have_been_sent_to_this_sender_before_their_question(make_context):
    c = issued(make_context)
    current, = mail._load(c.ledger)
    current['completed_at'] = '2026-12-12T14:00:00Z'
    earlier = deepcopy(current)
    earlier['completed_at'] = '2026-12-11T14:00:00Z'
    earlier['snapshot']['pdf_sha256'] = 'a' * 64
    earlier['snapshot']['cc_recipients'].append('old@example.test')
    earlier['provider_message_id'] = 'offline-earlier'
    mail._save(c.ledger, [current, earlier])
    row = dict(c.row, received_at='2026-12-12T08:00:00-08:00')
    doc = resolve(c.request, row)
    assert doc and doc['issued_at'] == current['completed_at']
    assert not reply_recipients_ok(c.request, row, doc, [CUSTOMER, 'old@example.test'])
    assert not resolve(c.request, dict(row, received_at='2026-12-12T10:00:00Z'))
    earlier['completed_at'] = current['completed_at']
    mail._save(c.ledger, [earlier, current])
    assert not resolve(c.request, row)


def test_unambiguous_invoice_reply_without_customer_name_in_subject(make_context):
    c = issued(make_context)
    c.request.state.auth_user['email'] = 'staff@example.test'
    row = dict(c.row, subject='RE: Invoice #'+c.number,
               mail_cc=['Invoice <invoice@prioritydoors.com>', 'Office <office@prioritydoors.com>'])
    assert resolve(c.request, row)['number'] == c.number
    assert not resolve(c.request, dict(row, subject='Re: '+c.number+'-replacement'))


def test_direct_standalone_record_retains_issued_terms_without_a_job(make_context):
    c = issued(make_context)
    event, = mail._load(c.ledger)
    c.doc.update(job_number='',job_id='')
    event['snapshot'].update(standalone=True,job_number='',job_id='',
                             accounting_source_hash=desktop.source_hash('invoice',c.doc))
    mail._save(c.ledger,[event])
    assert resolve(c.request,c.row)['issued_due_date']==event['snapshot']['due_date']
    assert not resolve(c.request,dict(c.row,job_id='other'))


@pytest.mark.parametrize('kind', ['invoice','estimate'])
def test_copy_is_exact_mailed_pdf_with_no_side_effects(make_context, kind):
    c = issued(make_context, kind)
    doc = resolve(c.request, c.row)
    original, = json.loads(c.calls[0].data)['attachments']
    before = deepcopy((doc, c.doc, c.job, c.pdf.read_bytes(), c.ledger.read_bytes()))
    assert copy_pdf(c.request, doc) == (original['filename'], base64.b64decode(original['content']))
    assert before == (doc, c.doc, c.job, c.pdf.read_bytes(), c.ledger.read_bytes())
    assert len(c.calls)==1


@pytest.mark.parametrize('change', ['missing','changed','symlink','traversal','unsigned','sdc','tech'])
def test_copy_refuses_changed_or_unverified_document(make_context, change):
    c = issued(make_context)
    doc = resolve(c.request, c.row)
    if change=='missing':
        c.pdf.unlink()
    elif change=='changed':
        c.pdf.write_bytes(b'%PDF-Replaced')
    elif change=='symlink':
        outside = c.pdf.parent.parent/'other.pdf'
        c.pdf.rename(outside)
        c.pdf.symlink_to(outside)
    elif change=='traversal':
        doc['filename']='../documents/'+c.pdf.name
    elif change=='unsigned':
        doc = c.doc
    elif change=='sdc':
        c.request.session['active_platform']='sdc'
    else:
        c.request.state.auth_user['role']='tech'
    assert copy_pdf(c.request, doc) is None


@pytest.mark.parametrize('extra', [0,1])
def test_copy_limit_is_four_mib(make_context, extra):
    def sized(kind):
        c = make_context(kind)
        c.pdf.write_bytes(b'%PDF'+b' '*(4*1024*1024-4+extra))
        return c
    c = issued(sized)
    doc = resolve(c.request, c.row)
    assert doc
    assert bool(copy_pdf(c.request,doc)) == (extra==0)


@pytest.mark.parametrize('after_issue', [False,True])
def test_copy_selects_only_issued_quickbooks_pdf(make_context, monkeypatch, after_issue):
    raw = b'%PDF-Desktop numbered copy'
    c = make_context('invoice')
    numbered = c.pdf.parent.parent/'pds_desktop_pdfs'/(desktop.digest(raw)+'.pdf')
    numbered.parent.mkdir()
    numbered.write_bytes(raw)
    def refs(_):
        return {'invoice:'+c.number:dict(source_hash=desktop.source_hash('invoice',c.doc),
            pdf_hash=desktop.digest(c.pdf.read_bytes()),quickbooks_number='220111',
            numbered_pdf_sha256=desktop.digest(raw))}
    if not after_issue:
        monkeypatch.setattr(desktop,'scoped_refs',refs)
    issued(lambda kind:c)
    doc = resolve(c.request,c.row)
    if after_issue:
        monkeypatch.setattr(desktop,'scoped_refs',refs)
        assert copy_pdf(c.request,doc) is None
        reminder = resolve(c.request,dict(c.row,subject='Re: Payment reminder · QuickBooks #220111'))
        assert reminder and copy_pdf(c.request,reminder) is None
    else:
        original, = json.loads(c.calls[0].data)['attachments']
        assert base64.b64decode(original['content']) == raw != c.pdf.read_bytes()
        assert copy_pdf(c.request,doc) == (original['filename'],raw)
        numbered.write_bytes(b'%PDF-Replaced')
        assert copy_pdf(c.request,doc) is None
