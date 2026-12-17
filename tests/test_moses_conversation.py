"""Verified active-workspace followups and blocked archived action references."""
import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import HTTPException
from app.services.moses_conversation import followup

PID = 'b' * 32
CTX = {'kind': 'job_status', 'proposal_id': PID, 'workspace': 'pds'}
RECEIPT = 'app.services.moses_butler_flow.receipt'
NEXT_STEP = 'app.services.moses_butler_flow.next_step'


def req(workspace='pds', role='office_admin'):
    return SimpleNamespace(session={'active_platform': workspace},
                           state=SimpleNamespace(auth_user={'id': 'test'}, auth_role=role))


def saved(state='executed', executed=True):
    return {'state': state, 'executed': executed, 'workspace': 'pds',
            'proposal_id': PID, 'requires_manual_review': False}


def test_ordinary_message_does_not_invoke_action_tools():
    with patch(RECEIPT) as receipt:
        assert followup(req(), 'Can you help me with a customer?', CTX) is None
    receipt.assert_not_called()


def test_confirmed_job_status_does_not_start_an_estimate():
    request = req()
    with patch(RECEIPT, return_value=saved()) as receipt, patch(NEXT_STEP) as step:
        out = followup(request, 'What is next?', CTX)
    receipt.assert_called_once_with(request, 'job_status', PID)
    step.assert_not_called()
    assert out['action_verified'] and out['read_only']
    assert out['action'] == {'kind': 'job_status', 'proposal_id': PID, 'state': 'executed', 'executed': True}
    assert 'confirmed executed' in out['answer'] and 'next_action' not in out


@pytest.mark.parametrize('workspace', ['pds', 'sdc', 'doorks'])
def test_retired_work_order_never_suggests_an_estimate(workspace):
    archived = {**CTX, 'kind': 'new_work_order', 'workspace': 'doorks'}
    with patch(RECEIPT) as receipt, patch(NEXT_STEP) as step:
        out = followup(req(workspace), 'What is next?', archived)
    receipt.assert_not_called()
    step.assert_not_called()
    assert not out['action_verified'] and out['read_only']
    assert 'retired' in out['answer'] and 'next_action' not in out


def test_unconfirmed_action_never_suggests_followup():
    with patch(RECEIPT, return_value=saved('pending', False)), patch(NEXT_STEP) as step:
        out = followup(req(), 'Did it go through?', CTX)
    step.assert_not_called()
    assert 'next_action' not in out and 'waiting' in out['answer']


@pytest.mark.parametrize('state', ['rejected', 'uncertain', 'needs_review', 'executing'])
def test_nonexecuted_states_never_continue(state):
    with patch(RECEIPT, return_value=saved(state, False)):
        out = followup(req(), 'What happened with that action?', CTX)
    assert out['action']['state'] == state and not out['action']['executed']
    assert 'next_action' not in out


def test_workspace_switch_denies_stale_context():
    with patch(RECEIPT) as receipt:
        out = followup(req('sdc'), 'What is next?', CTX)
    receipt.assert_not_called()
    assert not out['action_verified'] and 'another workspace' in out['answer']


def test_role_guard():
    with pytest.raises(HTTPException) as ex:
        followup(req(role='tech'), 'Did it work?', CTX)
    assert ex.value.status_code == 403


def test_forged_receipt_never_confirms():
    wrong = {**saved(), 'proposal_id': 'a' * 32}
    with patch(RECEIPT, return_value=wrong):
        out = followup(req(), 'What is next?', CTX)
    assert not out['action_verified'] and 'did not match' in out['answer']


def test_missing_receipt_stops_safely():
    with patch(RECEIPT, side_effect=HTTPException(404, 'not found')):
        assert not followup(req(), 'Did that save?', CTX)['action_verified']


def test_bad_action_reference_not_fuzzy_matched():
    bad = {**CTX, 'proposal_id': 'not-real'}
    with patch(RECEIPT) as receipt:
        assert followup(req(), 'What happened?', bad)['action_verified'] is False
    receipt.assert_not_called()


def test_next_step_absent_does_not_guess():
    with patch(RECEIPT, return_value=saved()), patch(NEXT_STEP) as step:
        out = followup(req(), 'What should we do next?', CTX)
    step.assert_not_called()
    assert out['action_verified'] and 'next_action' not in out
    assert 'estimate' not in out['answer'].lower()


@pytest.mark.parametrize('current_status', ['Scheduled', 'Complete', None])
def test_changed_current_record_is_not_misrepresented_as_current(tmp_path, current_status):
    request = req()
    job = {'id': 'j1', 'status': current_status} if current_status else None
    store = SimpleNamespace(get_job=lambda identifier: job if identifier == 'j1' else None)
    request.app = SimpleNamespace(state=SimpleNamespace(data_dir=tmp_path, calendar_store=store))
    ledger = tmp_path / 'moses_pds' / 'status_proposals.json'
    ledger.parent.mkdir()
    ledger.write_text(json.dumps([{'id': PID, 'kind': 'pds_job_status', 'record_id': 'j1',
                                   'new_status': 'Scheduled', 'state': 'executed'}]))
    before = ledger.read_bytes()
    out = followup(request, 'Did it go through?', CTX)
    assert out['action_verified'] and out['action']['executed'] and out['read_only']
    assert 'next_action' not in out and before == ledger.read_bytes()
    if current_status == 'Scheduled':
        assert 'confirmed executed' in out['answer']
    else:
        assert 'manual review' in out['answer'] and 'confirmed executed' not in out['answer']
        if current_status:
            assert 'underlying record has changed' in out['answer']
        else:
            assert 'could not verify' in out['answer']
