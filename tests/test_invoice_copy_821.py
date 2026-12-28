"""Exercise the real mail review and PDF pipeline with an offline provider."""
import base64
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.routers import moses_pds_document_email as route
from app.services import moses_pds_document_email as mail, pds_customer_portal as portal
from app.services import pds_desktop_auto, pds_sent_handoffs
from test_moses_document_email_format_608 import make_context as make_context


@pytest.fixture
def ctx(make_context):
    c = make_context('invoice')
    c.doc.update(po_number='PO #ABC-501', tax_rate=8, items=[dict(qty=2, rate=625, taxable=True)])
    c.job.update(invoice_email='ap@example.test', po_number='ABC-501')
    return c


def draft(c, purpose, **fields):
    params = {purpose: True} if purpose != 'delivery' else {}
    preview = route.preview('invoice', c.number, c.request, **params)
    assert preview['email_purpose'] == purpose
    data = dict(to=preview['to_recipients'], text=preview['text'],
                preview_fingerprint=preview['content_fingerprint'], **params)
    proposal = route.propose('invoice', c.number, c.request, route.Recipients(**(data | fields)))
    assert proposal['proposal']['email_purpose'] == purpose and not proposal['sent']
    return proposal['proposal']['id']


def approve(c, identifier):
    return route.decide(identifier, route.Approval(approve=True), c.request)


@pytest.mark.parametrize('purpose', ['po_update', 'invoice_copy'])
@pytest.mark.parametrize('role', ['office', 'office_admin'])
def test_review_send_exact_saved_pdf_and_keep_upload_separate(ctx, purpose, role, monkeypatch):
    ctx.request.state.auth_role = role
    monkeypatch.setattr(portal, 'origin', lambda: 'https://example.test')
    def unexpected(*args, **kwargs):
        pytest.fail('An invoice copy cannot issue the invoice or change billing')
    monkeypatch.setattr(portal, 'email_fields', unexpected)
    monkeypatch.setattr(pds_sent_handoffs, 'after_send', unexpected)
    monkeypatch.setattr(pds_desktop_auto, 'active_scope', unexpected)
    original = deepcopy((ctx.doc, ctx.job, ctx.pdf.read_bytes()))
    preview = route.preview('invoice', ctx.number, ctx.request, **{purpose: True})
    assert preview['to_recipients'] == ['customer@example.test']
    assert preview['cc_recipients'] == ['invoice@prioritydoors.com']
    assert 'billing_review' not in preview and 'due_date' not in preview
    assert 'Payment' not in preview['text'] and 'portal' not in preview['text']
    assert ctx.number in preview['subject'] and 'PO #ABC-501' in preview['subject']
    assert 'PO #PO #' not in preview['subject'] and not preview['message_warning']
    assert ctx.job['address'] in preview['text']
    if purpose == 'po_update':
        assert 'Please update the purchase order (PO #ABC-501)' in preview['text']
        assert '$1,350.00' in preview['text'] and 'revised PO' in preview['text']
    else:
        assert 'for your records' in preview['text'] and 'update the purchase order' not in preview['text']
    body = preview['text'].replace('Hello,', 'Hello Purchasing,')
    identifier = draft(ctx, purpose, to='purchasing@example.test', text=body)
    assert not ctx.calls and not ctx.writes
    result = approve(ctx, identifier)
    assert result['sent'] and result['status_sync'] == 'not_applicable'
    assert 'accounting_review' not in result and 'followup_offer' not in result
    sent, = [json.loads(call.data) for call in ctx.calls]
    assert sent['to'] == ['purchasing@example.test'] and sent['text'] == body
    assert sent['cc'] == ['invoice@prioritydoors.com']
    attachment, = sent['attachments']
    assert attachment['filename'] == ctx.pdf.name
    assert base64.b64decode(attachment['content']) == original[2]
    assert not ctx.writes and original == (ctx.doc, ctx.job, ctx.pdf.read_bytes())
    history, = mail.history(ctx.request, 'invoice', ctx.number)
    assert history['email_purpose'] == purpose and history['text'] == body


@pytest.mark.parametrize('first', ['delivery', 'po_update', 'invoice_copy'])
def test_distinct_first_sends_and_resend_guards(ctx, first):
    sequence = [first] + [p for p in ['po_update', 'invoice_copy', 'delivery'] if p != first]
    ids = {}
    for action in sequence:
        ids[action] = draft(ctx, action)
        assert approve(ctx, ids[action])['sent']
        with pytest.raises(HTTPException) as err:
            draft(ctx, action)
        assert err.value.status_code == 409
    assert ctx.job['status'] == 'Done' and len(ctx.writes) == 1
    with pytest.raises(HTTPException):
        draft(ctx, 'invoice_copy', resend_of=ids['po_update'])
    repeat = draft(ctx, 'po_update', resend_of=ids['po_update'])
    assert approve(ctx, repeat)['sent']
    assert len(ctx.calls) == 4 and len(ctx.writes) == 1


def test_different_purpose_pending_remains_valid_duplicate_expires(ctx):
    original = draft(ctx, 'delivery')
    one = draft(ctx, 'po_update')
    two = draft(ctx, 'po_update', to='another@example.test')
    assert approve(ctx, one)['sent']
    with pytest.raises(HTTPException) as err:
        approve(ctx, two)
    assert err.value.status_code == 409
    assert approve(ctx, original)['sent'] and len(ctx.calls) == 2


@pytest.mark.parametrize('change', ['pdf', 'recipient_account', 'amount', 'po'])
def test_recheck_before_transport(ctx, change):
    proposal = draft(ctx, 'po_update')
    if change == 'pdf':
        ctx.pdf.write_bytes(b'%PDF-1.4 changed')
    elif change == 'recipient_account':
        ctx.job['customer'] = 'Other company'
    elif change == 'amount':
        ctx.doc['items'][0]['rate'] = 150
    else:
        ctx.doc['po_number'] = 'NEW-PO'
    with pytest.raises(HTTPException) as err:
        approve(ctx, proposal)
    assert err.value.status_code == 409 and not ctx.calls


def test_ap_and_cc_do_not_leak_and_missing_contact_can_be_entered(ctx):
    ctx.job.update(customer_id='company', contact_email='', invoice_email='')
    account = dict(id='company', company_name=ctx.doc['customer'], email='site@example.test',
                   invoice_email='ap@example.test', invoice_cc='financial@example.test')
    ctx.request.app.state.crm_store = SimpleNamespace(list_customers=lambda: [account], list_contacts=lambda: [])
    def view():
        return route.preview('invoice', ctx.number, ctx.request, po_update=True)
    assert view()['to'] == account['email']
    assert 'financial@example.test' not in view()['cc_recipients']
    account['email'] = ''
    assert view()['to'] == account['invoice_email']
    account['invoice_email'] = 'invalid'
    assert not view()['to_recipients']
    with pytest.raises(HTTPException):
        draft(ctx, 'po_update', to=' ')
    assert approve(ctx, draft(ctx, 'po_update', to='buyer@example.test'))['sent']
    assert account['invoice_email'] == 'invalid'


def test_do_not_invent_totals_or_hide_conflicting_po(ctx):
    ctx.job.update(po_number='NEW-PO')
    ctx.doc.update(items=[])
    preview = route.preview('invoice', ctx.number, ctx.request, po_update=True)
    assert '$' not in preview['text'] and 'NEW-PO' not in preview['text']
    assert 'NEW-PO' in preview['message_warning'] and 'ABC-501' in preview['text']
    ctx.doc.update(po_number='pending')
    ctx.job.update(po_number='')
    preview = route.preview('invoice', ctx.number, ctx.request, po_update=True)
    assert 'PO #' not in preview['subject'] and 'pending' not in preview['text']


@pytest.mark.parametrize('role', ['tech', 'lead', 'hybrid'])
def test_no_field_access(ctx, role):
    ctx.request.state.auth_role = role
    for mode in ['invoice_copy', 'po_update']:
        with pytest.raises(HTTPException) as err:
            draft(ctx, mode)
        assert err.value.status_code == 403
    assert not ctx.calls


@pytest.mark.parametrize('kind,po', [('estimate', False), ('invoice', True)])
def test_no_conflicting_or_estimate_copy_mode(ctx, kind, po):
    with pytest.raises(HTTPException) as err:
        route.preview(kind, ctx.number, ctx.request, po_update=po, invoice_copy=True)
    assert err.value.status_code == 422
    with pytest.raises(HTTPException) as err:
        route.propose(kind, ctx.number, ctx.request, route.Recipients(to='a@example.test', po_update=po, invoice_copy=True))
    assert err.value.status_code == 422
    assert not ctx.calls


def test_confirmed_accounting_copy_matches_the_customer_number(ctx, monkeypatch):
    from app.services import pds_desktop_numbers as desktop

    issued = ctx.pdf.parent / 'numbered.pdf'
    issued.write_bytes(b'%PDF-1.4\nSynthetic confirmed accounting invoice\n')
    monkeypatch.setattr(desktop, 'invoice_attachment', lambda *_: (issued, 'QB-408'))
    assert approve(ctx, draft(ctx, 'po_update'))['sent']
    actual = json.loads(ctx.calls[-1].data)
    assert 'QB-408' in actual['text'] and 'QB-408' in actual['subject']
    assert ctx.number not in actual['text']
    assert base64.b64decode(actual['attachments'][0]['content']) == issued.read_bytes()


def test_unrelated_send_cannot_bypass_hold_by_changing_case_or_purpose(ctx, monkeypatch):
    from app.services import moses_email_transport as transport

    def interrupted(*args, **kwargs):
        raise OSError('Simulated interrupted provider response')

    monkeypatch.setattr(transport, 'send_resend_attachment', interrupted)
    assert approve(ctx, draft(ctx, 'po_update'))['state'] == 'uncertain'
    for purpose in ('po_update', 'invoice_copy', 'delivery'):
        ctx.number = ctx.number.lower()
        with pytest.raises(HTTPException) as err:
            draft(ctx, purpose)
        assert err.value.status_code == 409 and 'provider review' in str(err.value.detail)
    assert not ctx.writes
