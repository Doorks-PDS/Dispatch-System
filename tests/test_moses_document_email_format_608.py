"""6.08 PDS email copy and approval integrity with synthetic, offline records.

The real transport is exercised only against an in-process provider double.
The user-supplied examples define the expected copy independently of the code.
"""
import base64
import hashlib
from copy import deepcopy
import json
from types import SimpleNamespace

from fastapi import HTTPException
import pytest

from app.services import moses_email_transport as transport
from app.services import moses_pds_document_actions as actions
from app.services import moses_pds_document_email as delivery


ESTIMATE_DIGEST = '37c5d93dc2ec69e7d628cba0e4865c40976894ec786c8eb31cd29f30d2e2742c'

INVOICE_DIGEST = '93436fbf0da1435dd2f74ed65ffe1a7cc685191e2e61325d73ffbd439a0c3eca'


def copy_digest(text):
    # Keep the pre-disclosure digests to guard the original office copy as well.
    body, separator, note = text.rpartition("\n\n")
    mailbox = "estimates" if "Attached is estimate" in body else "invoice"
    assert separator and note == (
        "(Reply here to Moses, the AI assistant built by our owner Jason and monitored daily by our office, "
        f"or email {mailbox}@prioritydoors.com to reach our team directly.)"
    )
    return hashlib.sha256(body.encode()).hexdigest()


@pytest.fixture
def make_context(tmp_path, monkeypatch):
    for key, value in {
        'MOSES_EMAIL_PROVIDER': 'resend',
        'RESEND_API_KEY': 're_offline_format_test_only',
        'MOSES_DOCUMENTS_FROM': 'NoReply@example.test',
        'MOSES_PDS_DOCUMENT_SEND_ENABLED': 'true',
        'MOSES_PDS_ESTIMATES_REPLY_TO': 'estimates@example.test',
        'MOSES_PDS_INVOICES_REPLY_TO': 'invoices@example.test',
        'MOSES_PDS_GENERAL_EMAIL': 'office@example.test',
        'MOSES_PDS_ESTIMATES_CC': 'officecopy@example.test',
        'MOSES_PDS_INVOICES_CC': 'officecopy@example.test',
    }.items():
        monkeypatch.setenv(key, value)
    calls = []

    class OfflineReply:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, limit):
            return b'{"id":"offline-format-608"}'

    def offline_provider(request, timeout):
        calls.append(request)
        return OfflineReply()

    monkeypatch.setattr(transport, 'urlopen', offline_provider)

    def build(kind='estimate', role='office_admin'):
        folder = tmp_path / kind / 'documents'
        folder.mkdir(parents=True)
        number = 'RE00106' if kind == 'estimate' else 'JS00001'
        customer = 'Fixture Customer A' if kind == 'estimate' else 'Fixture Customer B'
        address = ('10 Example Way, Sample City, CA 00000' if kind == 'estimate'
                   else '20 Fixture Lane, Test City, CA 00000')
        pdf = folder / (number + '.pdf')
        pdf.write_bytes(b'%PDF-1.4\nSynthetic email formatting test.\n')
        job = {'id': 'job-608-' + kind, 'job_number': '1126-608',
               'customer': customer, 'address': address,
               'contact_email': 'customer@example.test',
               'status': 'Quote' if kind == 'estimate' else 'Complete'}
        doc = {'type': kind, 'number': number, 'filename': pdf.name,
               'customer': customer, 'job_id': job['id'], 'job_number': job['job_number'],
               'address': '999 Billing Office, Another City, CA 90000',
               'ship_to': '888 Shipping Warehouse, Another City, CA 90000',
               'terms': 'Saved document terms must stay unchanged', 'items': []}
        writes = []

        def update_job(job_id, updates):
            assert job_id == job['id']
            writes.append(deepcopy(updates))
            job.update(updates)
            return dict(job)

        request = SimpleNamespace(
            state=SimpleNamespace(auth_user={'id': 'offline-608-' + role, 'name': 'Document Sender'},
                                  auth_role=role, moses_document_proposals=[]),
            session={'active_platform': 'pds'},
            app=SimpleNamespace(state=SimpleNamespace(
                data_dir=folder.parent,
                documents_store=SimpleNamespace(dir=folder, list_documents=lambda: [doc]),
                calendar_store=SimpleNamespace(list_jobs=lambda: [job],
                    get_job=lambda identifier: job if identifier == job['id'] else None,
                    update_job=update_job),
            )),
        )
        return SimpleNamespace(request=request, job=job, doc=doc, pdf=pdf,
                               calls=calls, writes=writes, kind=kind, number=number)

    return build


@pytest.mark.parametrize('kind,subject,text,reply', [
    ('estimate', 'Estimate #RE00106 - Fixture Customer A', ESTIMATE_DIGEST, 'moses@prioritydoors.com'),
    ('invoice', 'Invoice #JS00001 - Fixture Customer B', INVOICE_DIGEST, 'moses@prioritydoors.com'),
])
def test_exact_office_copy_survives_preview_approval_and_real_transport(make_context, kind, subject, text, reply):
    ctx = make_context(kind)
    original_doc = deepcopy(ctx.doc)
    original_pdf = ctx.pdf.read_bytes()
    preview = delivery.preview(ctx.request, kind, ctx.number)
    assert preview['subject'] == subject
    assert copy_digest(preview['text']) == text
    assert preview['site_address'] == ctx.job['address']
    assert preview['message_warning'] == ''
    assert not delivery._file(ctx.request).exists()
    assert ctx.calls == [] and ctx.writes == []
    proposal = delivery.propose(ctx.request, kind, ctx.number)['proposal']
    assert copy_digest(proposal['text']) == text
    assert proposal['content_fingerprint'] == preview['content_fingerprint']
    assert ctx.calls == [] and ctx.writes == []
    result = delivery.decide(ctx.request, proposal['id'], True)
    assert result['sent'] is True
    assert len(ctx.calls) == 1
    sent = json.loads(ctx.calls[0].data)
    assert sent['subject'] == subject and copy_digest(sent['text']) == text
    assert sent['from'] == 'moses@prioritydoors.com'
    assert sent['reply_to'] == reply
    assert sent['to'] == ['customer@example.test']
    assert set(sent['cc']) == {'officecopy@example.test','estimates@prioritydoors.com','invoice@prioritydoors.com','reception@prioritydoors.com'}
    assert sent['attachments'][0]['filename'] == ctx.number + '.pdf'
    assert base64.b64decode(sent['attachments'][0]['content']) == original_pdf
    assert ctx.pdf.read_bytes() == original_pdf and ctx.doc == original_doc
    assert copy_digest(delivery.history(ctx.request, kind, ctx.number)[0]['text']) == text
    expected_update = ({'sent_quote_number': ctx.number}
                       if kind == 'estimate' else {'status': 'Done', 'invoice_number': ctx.number})
    expected_update.update(last_modified_by='offline-608-office_admin', last_modified_by_name='Document Sender')
    assert ctx.writes == [expected_update]


@pytest.mark.parametrize('field', ['address', 'job_address', 'street_address'])
def test_only_linked_job_location_fields_are_used_and_multiline_is_readable(make_context, field):
    ctx = make_context()
    ctx.job['address'] = ''
    ctx.job[field] = ' 10 Example Way,\r\n\t \n , \n Sample City, CA 00000 '
    ctx.job['billing_address'] = '777 Wrong Billing Address'
    preview = delivery.preview(ctx.request, ctx.kind, ctx.number)
    assert preview['site_address'] == '10 Example Way, Sample City, CA 00000'
    assert copy_digest(preview['text']) == ESTIMATE_DIGEST
    assert 'Billing' not in preview['text'] and 'Warehouse' not in preview['text']


def test_canonical_site_wins_over_legacy_aliases(make_context):
    ctx = make_context()
    ctx.job.update(job_address='Old site', street_address='Another old site')
    assert copy_digest(delivery.preview(ctx.request, ctx.kind, ctx.number)['text']) == ESTIMATE_DIGEST


@pytest.mark.parametrize('kind', ['estimate', 'invoice'])
def test_missing_site_is_disclosed_and_uses_saved_job_not_billing(make_context, kind):
    ctx = make_context(kind)
    ctx.job['address'] = '  '
    preview = delivery.preview(ctx.request, kind, ctx.number)
    assert preview['site_address'] == ''
    assert preview['message_warning']
    assert ' on job 1126-608.' in preview['text']
    assert ' at .' not in preview['text']
    assert 'Billing' not in preview['text'] and 'Warehouse' not in preview['text']
    assert 'None' not in preview['text']


def test_job_id_only_legacy_record_does_not_invent_a_location(make_context):
    ctx = make_context()
    ctx.job['address'] = ''
    ctx.job['job_number'] = ctx.doc['job_number'] = ''
    preview = delivery.preview(ctx.request, ctx.kind, ctx.number)
    assert 'recommended work for Fixture Customer A.' in preview['text']
    assert 'customer instead' in preview['message_warning']


@pytest.mark.parametrize('change', ['address', 'customer', 'pdf', 'template'])
def test_change_after_approval_request_blocks_provider(make_context, monkeypatch, change):
    ctx = make_context()
    proposal = delivery.propose(ctx.request, ctx.kind, ctx.number)['proposal']
    if change == 'address':
        ctx.job['address'] = '100 Changed Site, Sample City, CA 00000'
    elif change == 'customer':
        ctx.job['customer'] = ctx.doc['customer'] = 'Changed Company'
    elif change == 'pdf':
        ctx.pdf.write_bytes(b'%PDF-1.4\nChanged PDF\n')
    else:
        monkeypatch.setattr(delivery, 'EMAIL_TEMPLATE_VERSION', 'future-format')
    with pytest.raises(HTTPException) as error:
        delivery.decide(ctx.request, proposal['id'], True)
    assert error.value.status_code == 409
    assert delivery.history(ctx.request, ctx.kind, ctx.number)[0]['state'] == 'stale'
    assert ctx.calls == [] and ctx.writes == []


@pytest.mark.parametrize('change', ['address', 'pdf', 'template'])
def test_preview_token_changes_if_document_changes_before_proposal(make_context, monkeypatch, change):
    ctx = make_context()
    preview = delivery.preview(ctx.request, ctx.kind, ctx.number)
    if change == 'address':
        ctx.job['address'] = '200 New Location'
    elif change == 'pdf':
        ctx.pdf.write_bytes(b'%PDF-1.4\nNew attachment\n')
    else:
        monkeypatch.setattr(delivery,'EMAIL_TEMPLATE_VERSION','new-version')
    proposed = delivery.propose(ctx.request, ctx.kind, ctx.number)['proposal']
    assert proposed['content_fingerprint'] != preview['content_fingerprint']
    assert ctx.calls == []


def test_recipient_selection_keeps_reviewed_body_but_is_bound_to_approval(make_context):
    ctx = make_context()
    preview = delivery.preview(ctx.request, ctx.kind, ctx.number)
    proposal = delivery.propose(ctx.request, ctx.kind, ctx.number, {
        'to': 'first@example.test; second@example.test',
        'cc': 'copy@example.test; first@example.test',
    })['proposal']
    assert proposal['content_fingerprint'] == preview['content_fingerprint']
    assert proposal['text'] == preview['text']
    assert proposal['to_recipients'] == ['first@example.test', 'second@example.test']
    assert proposal['cc_recipients'] == ['copy@example.test','estimates@prioritydoors.com','invoice@prioritydoors.com','reception@prioritydoors.com']
    delivery.decide(ctx.request, proposal['id'], True)
    sent = json.loads(ctx.calls[0].data)
    assert sent['to'] == proposal['to_recipients'] and sent['cc'] == proposal['cc_recipients']
    assert copy_digest(sent['text']) == ESTIMATE_DIGEST


@pytest.mark.parametrize('field,value', [
    ('text', 'This body was never approved.'), ('subject', 'Changed subject'),
    ('to_recipients', ['changed@example.test']),
])
def test_saved_snapshot_alteration_cannot_bypass_approved_fingerprint(make_context, field, value):
    ctx = make_context()
    proposal = delivery.propose(ctx.request, ctx.kind, ctx.number)['proposal']
    rows = delivery._load(delivery._file(ctx.request))
    rows[0]['snapshot'][field] = value
    delivery._save(delivery._file(ctx.request), rows)
    with pytest.raises(HTTPException) as error:
        delivery.decide(ctx.request, proposal['id'], True)
    assert error.value.status_code == 409
    assert delivery._load(delivery._file(ctx.request))[0]['state'] == 'stale'
    assert ctx.calls == [] and ctx.writes == []


def legacy_row(ctx, state):
    proposal = delivery.propose(ctx.request, ctx.kind, ctx.number)['proposal']
    rows = delivery._load(delivery._file(ctx.request))
    row = rows[0]
    for key in ('text', 'site_address', 'message_warning', 'template_version'):
        row['snapshot'].pop(key)
    row['snapshot']['subject'] = 'Estimate ' + ctx.number
    row['fingerprint'] = delivery._fingerprint(row['snapshot'])
    row['state'] = state
    delivery._save(delivery._file(ctx.request), rows)
    return proposal['id']


def test_old_pending_approval_requires_new_message_review(make_context):
    ctx = make_context()
    identifier = legacy_row(ctx, 'pending')
    public = delivery.history(ctx.request, ctx.kind, ctx.number)[0]
    assert public['text'] is None and public['content_fingerprint'] is None
    with pytest.raises(HTTPException) as error:
        delivery.decide(ctx.request, identifier, True)
    assert error.value.status_code == 409
    assert ctx.calls == []
    fresh = delivery.propose(ctx.request, ctx.kind, ctx.number)['proposal']
    assert fresh['id'] != identifier and copy_digest(fresh['text']) == ESTIMATE_DIGEST


@pytest.mark.parametrize('state', ['sent', 'uncertain'])
def test_old_history_is_not_rewritten_or_automatically_resent(make_context, state):
    ctx = make_context()
    legacy_row(ctx, state)
    before = delivery._file(ctx.request).read_bytes()
    item = delivery.history(ctx.request, ctx.kind, ctx.number)[0]
    assert item['text'] is None and item['subject'] == 'Estimate ' + ctx.number
    with pytest.raises(HTTPException):
        delivery.propose(ctx.request, ctx.kind, ctx.number)
    assert delivery._file(ctx.request).read_bytes() == before
    assert ctx.calls == [] and ctx.writes == []


def test_moses_prepare_and_pending_forward_full_saved_message(make_context):
    ctx = make_context()
    proposal = actions.prepare(ctx.request, ctx.kind, ctx.number)['proposal']
    pending = actions.pending(ctx.request)['proposals'][0]
    assert proposal['text'] == pending['text'] and copy_digest(pending['text']) == ESTIMATE_DIGEST
    for key in ('text', 'subject', 'site_address', 'customer', 'template_version',
                'content_fingerprint', 'to_recipients', 'cc_recipients', 'reply_to'):
        assert pending[key] == proposal[key]
    assert ctx.request.state.moses_document_proposals == [proposal]
    assert ctx.calls == [] and ctx.writes == []


def test_office_queue_shows_technicians_exact_copy_and_no_technician_send(make_context):
    ctx = make_context('invoice', 'tech')
    proposal = delivery.propose(ctx.request, ctx.kind, ctx.number,
                                {'cc': ''})['proposal']
    with pytest.raises(HTTPException) as error:
        delivery.decide(ctx.request, proposal['id'], True)
    assert error.value.status_code == 403 and ctx.calls == []
    ctx.request.state.auth_role = 'office'
    item = delivery.review_queue(ctx.request)['items'][0]
    assert copy_digest(item['text']) == INVOICE_DIGEST
    assert item['content_fingerprint'] == proposal['content_fingerprint']


def test_customer_whitespace_is_normalized_and_html_remains_plain_text(make_context):
    ctx = make_context()
    ctx.doc['customer'] = ctx.job['customer'] = '  Café & Door\nServices <sample>  '
    ctx.job['address'] = '<img src=x onerror=alert(1)>, San Diego'
    preview = delivery.preview(ctx.request, ctx.kind, ctx.number)
    assert preview['subject'] == 'Estimate #RE00106 - Café & Door Services <sample>'
    assert '\n' not in preview['subject'] and '\r' not in preview['subject']
    proposal = delivery.propose(ctx.request, ctx.kind, ctx.number)['proposal']
    delivery.decide(ctx.request, proposal['id'], True)
    sent = json.loads(ctx.calls[0].data)
    assert 'html' not in sent
    assert '<img src=x onerror=alert(1)>' in sent['text']


@pytest.mark.parametrize('field,value', [
    ('address', {'unexpected': 'object'}), ('address', '123 Main\x00Street'),
    ('address', '123 Main\x1bStreet'), ('customer', 'Company\x00Name'),
])
def test_malformed_saved_message_fields_fail_before_provider(make_context, field, value):
    ctx = make_context()
    ctx.job[field] = value
    if field == 'customer':
        ctx.doc[field] = value
    with pytest.raises(HTTPException) as error:
        delivery.preview(ctx.request, ctx.kind, ctx.number)
    assert error.value.status_code == 409
    assert ctx.calls == [] and not delivery._file(ctx.request).exists()
