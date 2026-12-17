"""Customer document mail through the real office routes and an offline provider."""
from base64 import b64decode
import json
import os
from pathlib import Path

import pytest
from fastapi import HTTPException

from app.routers import calendar, documents
from app.services import moses_pds_document_email as delivery
from app.services import moses_pds_document_actions as actions
from test_moses_document_email_format_608 import make_context
from test_pds_customer_portal_650 import OFF, setup_portal


PNG = b'\x89PNG\r\n\x1a\njob photo'
JPEG = b'\xff\xd8\xffcompletion photo'


def test_invoice_greeting_only_uses_the_approved_scope_and_customer_po(make_context):
    ctx = make_context('invoice')
    ctx.job.update(estimate_number='RE00330', approved=True, po_number='A123',
                   parts_order={'po_number': 'supplier-order'})

    def greeting():
        return delivery.preview(ctx.request, ctx.kind, ctx.number)['text'].splitlines()[0]

    assert greeting() == 'Hello, (APPROVED ESTIMATE #RE00330 / PO #A123)'
    ctx.doc['po_number'] = 'PO #678'
    assert greeting() == 'Hello, (APPROVED ESTIMATE #RE00330 / PO #678)'
    ctx.job['sent_quote_number'] = 'RE00331'
    assert greeting() == 'Hello, (PO #678)'
    ctx.job.update(sent_quote_number='', approved=False)
    assert greeting() == 'Hello, (PO #678)'
    ctx.doc.update(source_estimate_number='RE00330', po_number='')
    ctx.job.update(po_number='')
    path = Path(ctx.request.app.state.data_dir) / 'document_approvals.json'
    approval = {'approved': True, 'customer': ctx.job['customer']}
    path.write_text(json.dumps({'items': {'estimate:RE00330': approval}}))
    assert greeting() == 'Hello, (APPROVED ESTIMATE #RE00330)'
    ctx.job.update(approved=True)
    approval['approved'] = False
    path.write_text(json.dumps({'items': {'estimate:RE00330': approval}}))
    assert greeting() == 'Hello,'
    path.unlink()
    ctx.doc['source_estimate_number'] = 'RE00331'
    assert greeting() == 'Hello,'
    ctx.doc['source_estimate_number'] = 'RE00330'
    ctx.request.app.state.documents_store.list_documents = lambda: [
        ctx.doc, dict(type='estimate', number='RE00330', job_id='other-ticket')]
    assert greeting() == 'Hello,'


@pytest.mark.parametrize('kind', ['estimate', 'invoice'])
def test_send_edited_copy_and_the_selected_bytes_once(make_context, kind):
    ctx = make_context(kind)
    folder = ctx.pdf.parent / 'uploads'
    ctx.request.app.state.calendar_store.upload_root = folder
    directory = folder / ctx.job['id'] / 'job'
    directory.mkdir(parents=True)
    (directory / 'service.png').write_bytes(PNG)
    (directory / 'other.png').write_bytes(PNG + b'unselected')
    ctx.job['attachments'] = [{'filename': name + '.png'} for name in ('service', 'other')]
    preview = delivery.preview(ctx.request, kind, ctx.number)
    requested = preview['available_attachments'][0]
    original = preview['text']
    body = original.replace('Hello,', 'Hello,\n\nThe site photo is attached.')
    args = dict(text=body, preview_fingerprint=preview['content_fingerprint'], attachment_ids=[requested['id']])
    proposal = delivery.propose(ctx.request, kind, ctx.number, args)['proposal']
    assert proposal['text'] == body and proposal['attachments'] == [requested]
    assert proposal['content_fingerprint'] != preview['content_fingerprint'] == proposal['preview_fingerprint']
    pending = actions.pending(ctx.request)['proposals'][0]
    assert pending['attachments'] == [requested]
    assert pending['preview_fingerprint'] == preview['content_fingerprint']
    assert delivery.propose(ctx.request, kind, ctx.number, args)['proposal']['id'] == proposal['id']
    assert ctx.calls == []
    assert delivery.decide(ctx.request, proposal['id'], True)['sent']
    message = json.loads(ctx.calls[0].data)
    assert message['text'] == body
    assert [a['filename'] for a in message['attachments']] == [ctx.pdf.name, 'service.png']
    assert [b64decode(a['content']) for a in message['attachments']] == [ctx.pdf.read_bytes(), PNG]
    assert delivery.history(ctx.request, kind, ctx.number)[0]['attachments'] == [requested]
    with pytest.raises(HTTPException):
        delivery.decide(ctx.request, proposal['id'], True)
    assert len(ctx.calls) == 1


@pytest.fixture
def office(setup_portal):
    client, accounts, sent = setup_portal
    client.headers.update(OFF)
    client.app.state.require_key = lambda *args: 'office_admin'
    client.app.include_router(documents.router)
    client.app.include_router(calendar.router)
    return client, accounts, sent


def test_ticket_upload_completion_and_signed_pdf_in_one_message(office):
    client, accounts, sent = office
    _, job, invoice = accounts[0]
    store = client.app.state.calendar_store
    form = store.add_completion_form(job['id'], dict(date='2026-12-03', technician_name='QA',
            door_type='Other', time_in='08:00', time_out='09:00', tech_notes='Test'))
    store.add_completion_attachments(job['id'], form['id'], [('on site.jpg', JPEG)])
    base = '/moses-pds-email/invoice/' + invoice['number']
    before = client.get(base + '/preview').json()
    assert client.post('/calendar/jobs/' + job['id'] + '/attachments',
                       files={'files': ('on site.jpg', JPEG + b'second', 'image/jpeg')}).is_success
    for _, ticket, _ in accounts:
        assert client.post('/documents/signoff', json=dict(job_id=ticket['id'], contact_name='QA')).is_success
    preview = client.get(base + '/preview').json()
    assert before['content_fingerprint'] == preview['content_fingerprint']
    options = preview['available_attachments']
    assert [a['source'] for a in options] == ['Sign-off', 'Job attachment', 'Completion · 2026-12-03']
    assert all('path' not in item and 'sha256' not in item for item in options)
    assert client.get(options[0]['url']).content.startswith(b'%PDF')
    assert client.get(options[1]['url']).content == JPEG + b'second'
    assert client.get(options[2]['url']).content == JPEG
    proposal = client.post(base + '/proposal', json=dict(to=preview['to'], attachment_ids=[a['id'] for a in options],
                           text='Please see the attached work.', preview_fingerprint=before['content_fingerprint']))
    assert proposal.is_success, proposal.text
    approved = proposal.json()['proposal']
    assert approved['text'].endswith('Thank you,\nPriority Door Systems')
    assert [a['filename'] for a in approved['attachments']][1:] == ['on site.jpg', 'on site-2.jpg']
    assert not sent
    assert client.post('/moses-pds-email/proposals/' + approved['id'] + '/decision', json={'approve': True}).json()['sent']
    assert sent[0]['text'] == approved['text']


def test_changed_file_same_size_and_modification_time_cannot_send(office):
    client, accounts, sent = office
    _, job, invoice = accounts[0]
    store = client.app.state.calendar_store
    meta, = store.add_job_attachments(job['id'], [('proof.png', PNG)])
    path = Path(meta['path'])
    before = path.stat()
    url = '/moses-pds-email/invoice/' + invoice['number']
    preview = client.get(url + '/preview').json()
    args = dict(to=preview['to'], preview_fingerprint=preview['content_fingerprint'],
                attachment_ids=[preview['available_attachments'][0]['id']])
    ident = client.post(url + '/proposal', json=args).json()['proposal']['id']
    path.write_bytes(PNG[:-1] + b'X')
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert client.post('/moses-pds-email/proposals/' + ident + '/decision', json={'approve': True}).status_code == 409
    assert client.get(url + '/history').json()['items'][-1]['state'] == 'stale'
    assert not sent


def test_cross_job_selection_malformed_file_or_invalid_body_refused(office):
    client, accounts, sent = office
    _, job, invoice = accounts[0]
    store = client.app.state.calendar_store
    store.add_job_attachments(job['id'], [('bad.jpg', b'%PDF wrong file'), ('video.mov', b'video')])
    store.add_job_attachments(accounts[1][1]['id'], [('elsewhere.png', PNG)])
    url = '/moses-pds-email/invoice/' + invoice['number']
    assert client.get(url + '/preview', headers={'role': 'tech'}).status_code == 403
    preview = client.get(url + '/preview').json()
    foreign = client.get('/moses-pds-email/invoice/' + accounts[1][2]['number'] + '/preview').json()
    assert len(preview['available_attachments']) == 1
    ident = foreign['available_attachments'][0]['id']
    args = dict(to=preview['to'], preview_fingerprint=preview['content_fingerprint'])
    for change in [dict(attachment_ids=[ident]), dict(attachment_ids=['../secret']),
                   dict(attachment_ids=[preview['available_attachments'][0]['id']]),
                   dict(text='  '), dict(text='Hello\x00'), dict(text='X'*12001),
                   dict(text='Hi', preview_fingerprint='')]:
        assert client.post(url + '/proposal', json=args | change).status_code in (409, 422)
    assert not client.get(url + '/history').json()['items'] and not sent


def test_custom_text_cannot_bypass_changes_to_invoice_references(make_context):
    ctx = make_context('invoice')
    ctx.job.update(estimate_number='RE00123', approved=True)
    preview = delivery.preview(ctx.request, ctx.kind, ctx.number)
    selection = dict(text='Hello,\nPlease see the attached invoice.', preview_fingerprint=preview['content_fingerprint'])
    proposal = delivery.propose(ctx.request, ctx.kind, ctx.number, selection)['proposal']
    ctx.job['approved'] = False
    with pytest.raises(HTTPException) as exc:
        delivery.decide(ctx.request, proposal['id'], True)
    assert exc.value.status_code == 409 and not ctx.calls
