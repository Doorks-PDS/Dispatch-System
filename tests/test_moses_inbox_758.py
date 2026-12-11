import pytest
from fastapi import HTTPException

from app.routers import doorks_assistant as assistant, pds_moses_center as center
from test_moses_center_741 import ctx, decide


def test_forwarded_inbox_chat_and_recoverable_trash(ctx):
    req, _ = ctx
    req.state.auth_role = 'office_admin'
    req.session['active_platform'] = 'pds'
    data = center.Input(sender='buyer@example.test', subject='FW: Service request', body='Need a technician at 18 Example St.')
    ident = center.store(req, data, 'fixture-forward', auto_route=True)
    row, = center.index(req)['items']
    question = assistant.Message(message="Hey Moses, what's waiting in my inbox?")
    result = assistant._reviewed_chat(question, req)
    assert result['read_only'] and result['workspace_card']['key'] == 'receptionist'
    assert '1 new inquiry' in result['answer'] and 'FW: Service request → Reception' in result['answer']
    saved = decide(req, row, 'Save review', assign_to_me=True)
    assert saved['routing_pending'] and saved['owner']
    with pytest.raises(HTTPException) as stale:
        center.trash(req, ident, center.TrashReview(version=row['version']))
    assert stale.value.status_code == 409
    trashed = center.trash(req, ident, center.TrashReview(version=saved['version']))
    assert 'clear' in center.inbox_brief(req)['answer']
    with pytest.raises(HTTPException):
        decide(req, trashed, 'Reopen')
    restored = center.trash(req, ident, center.TrashReview(version=trashed['version'], restore=True))
    assert restored['routing_pending'] and restored['owner'] == saved['owner']
    assert center.store(req, data, 'fixture-forward', auto_route=True) == ident
    req.state.auth_role = 'tech'
    with pytest.raises(HTTPException) as denied:
        assistant._reviewed_chat(question, req)
    assert denied.value.status_code == 403


def test_approval_reply_matches_job_state():
    pending = {'kind': 'Estimate approval'}
    assert 'check the estimate' in center.suggested_reply(pending)
    assert 'recorded your approval on job 123' in center.suggested_reply({**pending, 'job_number': '123'})
