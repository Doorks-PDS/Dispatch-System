"""Verify every copy at the provider boundary with a disposable PO."""
import json
from io import BytesIO
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.services import moses_delivery, moses_email_transport, moses_po_delivery as mail
from app.services.pds_mail_routing import OFFICE
from test_moses_po_delivery import setup


def test_preview_send_and_resend_as_another_employee(tmp_path, monkeypatch):
    req, _, _ = setup(tmp_path, monkeypatch, 'pds')
    monkeypatch.setenv('MOSES_PDS_PURCHASING_CC', ', '.join(OFFICE))
    sent = []

    def accept(request, timeout):
        sent.append(json.loads(request.data))
        reply = BytesIO(b'{"id":"test-receipt"}')
        reply.status = 200
        return reply

    monkeypatch.setattr(moses_email_transport, 'urlopen', accept)
    previous = ''
    for user, sender in [('admin', 'sender@example.com'), ('other', 'another@example.test')]:
        req.state.auth_user.update(id=user, email=sender)
        recipients = mail.recipients(req, 'pds', 'po1')
        assert recipients['to'] == 'ap@vendor.example'
        assert recipients['cc'] == recipients['required_cc'] == [sender]
        assert recipients['choices'] == [] and recipients['resend_of'] == previous
        preview = moses_delivery.preview(req, 'pds', 'purchase_order', 'po1')
        assert (preview['to'], preview['cc']) == (recipients['to'], sender)
        proposal = mail.propose(req, 'pds', 'po1', resend_of=previous)['proposal']
        assert proposal['cc'] == sender
        assert mail.decide(req, 'pds', proposal['id'], True)['sent']
        assert sent[-1]['to'] == [recipients['to']] and sent[-1]['cc'] == [sender]
        assert sent[-1]['attachments'][0]['filename'] == 'PO-00123.pdf'
        previous = proposal['id']
    assert [r['cc'] for r in mail.history(req, 'pds', 'po1')] == ['sender@example.com', 'another@example.test']


def test_pending_old_department_copies_require_fresh_review(tmp_path, monkeypatch):
    req, _, _ = setup(tmp_path, monkeypatch, 'pds')
    ident = mail.propose(req, 'pds', 'po1')['proposal']['id']
    path = mail._path(req, 'pds')
    rows = mail._read(path)
    rows[0]['snapshot']['cc'] += ', ' + ', '.join(OFFICE)
    rows[0]['fingerprint'] = mail._fingerprint(rows[0]['snapshot'])
    mail._write(path, rows)
    monkeypatch.setattr(mail, '_transmit', lambda *args: pytest.fail('Sent obsolete CC list'))
    with pytest.raises(HTTPException, match='prepare a new proposal'):
        mail.decide(req, 'pds', ident, True)
    assert mail.history(req, 'pds', 'po1')[0]['state'] == 'stale'
    fresh = mail.propose(req, 'pds', 'po1')['proposal']
    assert fresh['id'] != ident and fresh['cc'] == 'sender@example.com'


@pytest.mark.parametrize('department', OFFICE)
def test_department_login_uses_own_linked_mailbox(tmp_path, monkeypatch, department):
    req, _, _ = setup(tmp_path, monkeypatch, 'pds')
    req.state.auth_user.update(email=department.upper())
    with pytest.raises(HTTPException, match='individual email'):
        mail.propose(req, 'pds', 'po1')
    req.app.state.employees_store = SimpleNamespace(list=lambda: [
        dict(login_user_id='other', email='someone@example.test'),
        dict(login_user_id='admin', email='owner@example.test'),
    ])
    assert mail.propose(req, 'pds', 'po1')['proposal']['cc'] == 'owner@example.test'


def test_vendor_and_sender_same_address_appears_only_once(tmp_path, monkeypatch):
    req, _, _ = setup(tmp_path, monkeypatch, 'pds')
    req.state.auth_user['email'] = 'AP@vendor.example'
    assert mail.recipients(req, 'pds', 'po1')['required_cc'] == []
    assert moses_delivery.preview(req, 'pds', 'purchase_order', 'po1')['cc'] == ''
    assert mail.propose(req, 'pds', 'po1')['proposal']['cc'] == ''


def test_sdc_keeps_configured_purchasing_copy(tmp_path, monkeypatch):
    req, _, _ = setup(tmp_path, monkeypatch, 'sdc')
    monkeypatch.setenv('MOSES_PURCHASING_CC', 'purchasing@example.test')
    assert mail.propose(req, 'sdc', 'po1')['proposal']['cc'] == 'purchasing@example.test, sender@example.com'


def test_estimate_approval_order_uses_same_sender_copy(tmp_path, monkeypatch):
    from app.services import pds_approval_orders as approvals
    req, path, po = setup(tmp_path, monkeypatch, 'pds')
    ref = json.dumps(['job', 'RE00123', 0])
    po.update(job_id='job', line_items=json.dumps([dict(item='Closer', qty=2, rate=125, estimate_source=ref)]))
    path.write_text(json.dumps([po]))
    monkeypatch.setenv('MOSES_PDS_PURCHASING_CC', OFFICE[0])
    entry, = approvals.preview(req, 'job', 'RE00123')
    assert entry['cc'] == 'sender@example.com'
    captured = []
    monkeypatch.setattr(mail, '_transmit', lambda snap, pdf: captured.append(snap['cc']) or 'test-receipt')
    assert approvals.deliver(req, entry) == 'Sent'
    assert approvals.deliver(req, entry) == 'Sent'
    assert captured == ['sender@example.com']
