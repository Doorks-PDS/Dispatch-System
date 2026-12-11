from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.routers import pds_moses_center as center
from app.services import pds_business_mail as mail, pds_mail_threads as threads
from test_moses_center_741 import decide
from test_pds_business_mail_630 import office
from test_pds_conversation_615 import ctx


def test_received_po_question_and_approved_reply_share_history(office, monkeypatch):
    req, outgoing = office
    req.state.auth_user['email'] = 'reviewer@example.test'
    monkeypatch.setenv('PDS_INBOUND_MOSES', 'desk@example.test')
    def receive(sender, message, parent):
        envelope = dict(subject='Re: Purchase Order PO-00006', text='Do you have a tracking number?\n-----Original Message-----\nFrom: Office <desk@example.test>',
                        to=['desk@example.test'], headers={'Message-ID': message, 'In-Reply-To': parent}, **{'from': sender})
        monkeypatch.setattr(center, 'provider', lambda _: envelope)
        event = dict(type='email.received', data=dict(email_id=str(uuid4()), to=envelope['to']))
        ident = center.receive(req, event)['id']
        assert center.receive(req, event)['tracked']
        return next(r for r in center.index(req)['items'] if r['id'] == ident)

    first = receive('vendor@example.test', '<one@example.test>', '<po@example.test>')
    second = receive('vendor@example.test', '<two@example.test>', '<one@example.test>')
    other = receive('elsewhere@example.test', '<three@example.test>', '<po@example.test>')
    assert first['thread_key'] == second['thread_key'] != other['thread_key']
    assert first['contact'] == 'vendor@example.test' and first['kind'] == 'Purchase order correspondence'
    second = decide(req, second, 'Approve routing')
    second = decide(req, second, 'Draft reply')
    draft = mail.load(req, second['reply_id'])
    assert draft['subject'] == 'Re: Purchase Order PO-00006'
    def history():
        return center.conversation(req, first['id'])['messages']
    assert [m['direction'] for m in history()] == ['Received', 'Received']
    assert threads.reply_headers(second, ['new@example.test']) == {}
    mail.submit(req, draft['id'], draft['version'])
    assert outgoing[0]['headers']['In-Reply-To'] == '<two@example.test>'
    assert outgoing[0]['headers']['References'].endswith('<two@example.test>')
    assert [m['direction'] for m in history()] == ['Received', 'Received', 'Sent']
    req.state.auth_role = 'tech'
    with pytest.raises(HTTPException) as denied:
        history()
    assert denied.value.status_code == 403
