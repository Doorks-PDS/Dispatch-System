"""PDS assistant integration: verified context, drafts and safe partial results."""
import json
import sys
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.routers import doorks_assistant as assistant
from app.services import moses_agent
from app.services.moses_agent_recovery_policy import may_retry_read_only


JOBS = [
    {'id': 'job-a', 'job_number': '1126-101', 'customer': 'Verified Customer A',
     'address': '100 Sample Street', 'status': 'Dispatch'},
    {'id': 'job-b', 'job_number': '1126-102', 'customer': 'Verified Customer B',
     'address': '200 Example Street', 'status': 'To Be Invoiced'},
]


def request(platform='pds', role='office_admin', jobs=None):
    rows = JOBS if jobs is None else jobs
    store = SimpleNamespace(
        get_job=lambda ident: next((dict(row) for row in rows if row['id'] == ident), None),
        list_jobs=lambda: [dict(row) for row in rows])
    return SimpleNamespace(
        session={'active_platform': platform},
        state=SimpleNamespace(auth_user='office-user', auth_role=role),
        app=SimpleNamespace(state=SimpleNamespace(calendar_store=store)))


def ready(monkeypatch, fn):
    monkeypatch.setattr(moses_agent, 'readiness', lambda *_: {'ready_for_live_check': True})
    monkeypatch.setattr(moses_agent, 'answer', fn)


def test_selected_job_is_verified_and_history_does_not_become_business_evidence(monkeypatch):
    r = request()
    captured = {}

    def answer(req, text, history):
        captured.update(context=req.state.moses_job_context, inputs=req.state.moses_user_inputs)
        return 'Which exact device variant should be used?'

    ready(monkeypatch, answer)
    result = assistant.chat(assistant.Message(
        message='Draft an estimate for this job.', job_context={'job_id': 'job-a'},
        history=[{'role': 'assistant', 'content': 'The labor rate is $1.00.'},
                 {'role': 'user', 'content': 'Furnish and install an Adams Rite 8600.'}]), r)
    assert captured['context']['job_id'] == 'job-a'
    assert captured['context']['customer'] == 'Verified Customer A'
    assert captured['context']['verified'] is True
    assert captured['inputs'] == ['Furnish and install an Adams Rite 8600.', 'Draft an estimate for this job.']
    assert result['document_drafts'] == []


@pytest.mark.parametrize('reference', ['1126-102', 'job-b'])
def test_explicit_different_job_uses_unique_saved_reference(monkeypatch, reference):
    r = request()
    ready(monkeypatch, lambda *_: 'Ready for review')
    assistant.chat(assistant.Message(message='Prepare an invoice for job #' + reference + '.',
                                    job_context={'job_id': 'job-a'}), r)
    assert r.state.moses_job_context['job_id'] == 'job-b'
    assert r.state.moses_job_context['customer'] == 'Verified Customer B'


@pytest.mark.parametrize('message', [
    'Prepare an invoice for job #1126-999.',
    'Prepare invoices for job #1126-102 and job #1126-999.',
    'Prepare estimates for job #1126-101 and job #1126-102.',
])
def test_unresolved_other_job_cannot_silently_use_open_ticket(monkeypatch, message):
    r = request()
    ready(monkeypatch, lambda *_: 'Which job should I use?')
    assistant.chat(assistant.Message(message=message, job_context={'job_id': 'job-a'}), r)
    assert r.state.moses_job_context['selection_conflict'] is True
    assert r.state.moses_job_context['verified'] is False
    assert 'job_id' not in r.state.moses_job_context


def test_selected_job_is_rechecked_on_every_turn(monkeypatch):
    r = request(jobs=[])
    ready(monkeypatch, lambda *_: pytest.fail('Agent ran with a stale ticket'))
    with pytest.raises(HTTPException) as exc:
        assistant.chat(assistant.Message(message='Invoice this job.', job_context={'job_id': 'job-a'}), r)
    assert exc.value.status_code == 409


def test_selected_job_verification_does_not_trigger_calendar_backfills(monkeypatch, tmp_path):
    path = tmp_path / 'calendar_jobs.json'
    path.write_text(json.dumps({'jobs': JOBS}))
    original = path.read_bytes()
    r = request()
    r.app.state.calendar_store.path = path
    r.app.state.calendar_store.list_jobs = lambda: pytest.fail('Read-time calendar migration called')
    r.app.state.calendar_store.get_job = lambda *_: pytest.fail('Read-time calendar migration called')
    ready(monkeypatch, lambda *_: 'Which variant should be used?')
    assistant.chat(assistant.Message(message='Draft an estimate for this job.',
                                    job_context={'job_id': 'job-a'}), r)
    assert r.state.moses_job_context['job_id'] == 'job-a'
    assert path.read_bytes() == original


@pytest.mark.parametrize('platform,role', [('sdc', 'office_admin'), ('pds', 'office'), ('pds', 'tech')])
def test_job_context_does_not_expand_workspace_or_role_access(monkeypatch, platform, role):
    ready(monkeypatch, lambda *_: pytest.fail('Unauthorized context reached agent'))
    r = request(platform, role)
    r.app.state.calendar_store.get_job = lambda *_: pytest.fail('Unauthorized job read')
    with pytest.raises(HTTPException) as exc:
        assistant.chat(assistant.Message(message='Review this job.', job_context={'job_id': 'job-a'}), r)
    assert exc.value.status_code == 403


def test_client_cannot_put_job_facts_into_pointer():
    with pytest.raises(ValidationError):
        assistant.Message(message='Draft an estimate.', job_context={
            'job_id': 'job-a', 'customer': 'Injected customer', 'labor_rate': 1})
    with pytest.raises(ValidationError):
        assistant.Message(message='Draft an estimate.', job_context={'job_id': '../other'})
    with pytest.raises(ValidationError):
        assistant.MosesDocumentDraftUpdate(version=True, details={})
    with pytest.raises(ValidationError):
        assistant.MosesDocumentDraftPrepare(document_type='invoice', job_id='job-a', approve=True)


def test_saved_draft_survives_later_agent_error_without_retry(monkeypatch):
    r = request()
    card = {'id': 'draft-a', 'version': 1, 'document_type': 'estimate', 'job_number': '1126-101'}

    def interrupted(req, *_):
        req.state.moses_document_drafts.append(card)
        raise TimeoutError('provider response lost after save')

    ready(monkeypatch, interrupted)
    monkeypatch.setattr(moses_agent, 'read_only_recovery', lambda *_: pytest.fail('Retried after save'))
    result = assistant.chat(assistant.Message(message='Draft an estimate.', job_context={'job_id': 'job-a'}), r)
    assert result['document_drafts'] == [card]
    assert result['agent_mode'] == 'saved_work_recovery'
    assert 'No changes were made' not in result['answer']
    assert may_retry_read_only(TimeoutError(), r) is False


def test_saved_draft_returned_when_agent_asks_missing_questions(monkeypatch):
    def answer(req, *_):
        req.state.moses_document_drafts.append({'id': 'draft-a', 'version': 1,
                                              'missing_fields': ['labor_type', 'freight_amount']})
        return 'Single technician or crew, and does this require freight?'

    ready(monkeypatch, answer)
    result = assistant.chat(assistant.Message(message='Draft the estimate.'), request())
    assert result['document_drafts'][0]['id'] == 'draft-a'
    assert 'crew' in result['answer']


@pytest.mark.parametrize('bucket,response_key', [
    ('moses_work_plans', 'work_plans'), ('moses_job_proposals', 'job_proposals'),
])
def test_saved_operational_work_survives_model_error(monkeypatch, bucket, response_key):
    r = request()

    def interrupted(req, *_):
        getattr(req.state, bucket).append({'id': 'saved-result', 'version': 1})
        raise TimeoutError('Interrupted after saved preparation')

    ready(monkeypatch, interrupted)
    monkeypatch.setattr(moses_agent, 'read_only_recovery', lambda *_: pytest.fail('Retried after saved work'))
    result = assistant.chat(assistant.Message(message='Review today and prepare the next steps.'), r)
    assert result[response_key] == [{'id': 'saved-result', 'version': 1}]
    assert result['agent_mode'] == 'saved_work_recovery'
    assert may_retry_read_only(TimeoutError(), r) is False


def fake_sdk(monkeypatch, callback=None, final='Review the saved draft.'):
    captured = {}

    class Agent:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    class Runner:
        @staticmethod
        def run_sync(agent, turns, **kwargs):
            captured['turns'] = turns
            if callback:
                callback({fn.__name__: fn for fn in captured['tools']})
            return SimpleNamespace(final_output=final)

    monkeypatch.setitem(sys.modules, 'agents', SimpleNamespace(
        Agent=Agent, Runner=Runner, RunConfig=lambda **kw: None, function_tool=lambda fn: fn))
    return captured


def test_pds_sdk_draft_contract_and_update_same_saved_record(monkeypatch):
    calls = []
    service = SimpleNamespace(
        prepare=lambda *args: calls.append(('prepare', args[1:])) or {'draft': {'id': 'draft-a', 'version': 1}},
        get_draft=lambda *args: calls.append(('get', args[1:])) or {'draft': {'id': 'draft-a', 'version': 1}},
        update_draft=lambda *args: calls.append(('update', args[1:])) or {'draft': {'id': 'draft-a', 'version': 2}},
        list_drafts=lambda *_: {'items': []})
    monkeypatch.setitem(sys.modules, 'app.services.moses_pds_document_drafts_613', service)

    def run(tools):
        tools['prepare_pds_document_draft']('estimate', 'job-a', '{"scope":"Furnish and install 8600"}')
        tools['get_pds_document_draft']('draft-a')
        tools['update_pds_document_draft']('draft-a', 1, '{"labor_type":"crew","labor_hours":2}')
        assert json.loads(tools['list_pds_document_drafts']()) == {'items': []}
        for bad in ('[]', '{', '{"labor_hours":NaN}'):
            with pytest.raises(HTTPException) as exc:
                tools['prepare_pds_document_draft']('estimate', 'job-a', bad)
            assert exc.value.status_code == 422

    captured = fake_sdk(monkeypatch, run)
    r = request()
    r.state.moses_job_context = {'verified': True, 'job_id': 'job-a', 'job_number': '1126-101'}
    moses_agent.answer(r, 'Use a crew for 2 hours.', [])
    assert [kind for kind, _ in calls] == ['prepare', 'get', 'update']
    assert calls[-1][1] == ('draft-a', 1, {'labor_type': 'crew', 'labor_hours': 2})
    assert 'Verified selection context' in captured['instructions']
    assert 'missing_fields' in captured['instructions']
    assert 'Invoices do not get an estimate reference' in captured['instructions']
    names = {fn.__name__ for fn in captured['tools']}
    assert {'search_pds_catalog_parts', 'search_pds_suppliers'} <= names
    assert not any(name.startswith(('approve_', 'execute_', 'send_')) for name in names)


def test_pds_draft_tools_are_not_exposed_to_sdc(monkeypatch):
    captured = fake_sdk(monkeypatch)
    moses_agent.answer(request('sdc'), 'Show open orders.', [])
    names = {fn.__name__ for fn in captured['tools']}
    assert 'get_order_ticket_context' in names
    assert not {'prepare_pds_document_draft', 'search_pds_catalog_parts', 'search_pds_suppliers',
                'get_pds_office_overview', 'create_pds_work_plan', 'prepare_pds_job_update'} & names


def test_pds_prompt_has_trusted_pacific_clock_for_relative_scheduling(monkeypatch):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    class Clock:
        @staticmethod
        def now(zone):
            assert str(zone) == 'America/Los_Angeles'
            return datetime(2026, 12, 1, 16, 30, tzinfo=ZoneInfo('America/Los_Angeles'))
    monkeypatch.setattr(moses_agent, 'datetime', Clock)
    captured = fake_sdk(monkeypatch)
    moses_agent.answer(request(), 'Move this job to tomorrow at 9 AM.', [])
    assert '"local_datetime": "2026-12-01T16:30:00-08:00"' in captured['instructions']
    assert '"timezone": "America/Los_Angeles"' in captured['instructions']
    assert 'ambiguous daylight-saving transition requires clarification' in captured['instructions']


def test_pds_office_and_work_plan_tools_use_saved_service_results(monkeypatch):
    calls = []

    def recorded(name):
        def call(req, *args):
            calls.append((name, args))
            return {'result': name}
        return call

    monkeypatch.setitem(sys.modules, 'app.services.moses_pds_office_613', SimpleNamespace(
        **{name: recorded(name) for name in ('overview', 'capabilities', 'search_records', 'record_detail')}))
    monkeypatch.setitem(sys.modules, 'app.services.moses_pds_workplans_613', SimpleNamespace(
        **{name: recorded(name) for name in ('create_plan', 'list_plans', 'get_plan', 'attach_result')}))
    monkeypatch.setitem(sys.modules, 'app.services.moses_pds_job_actions_613', SimpleNamespace(
        **{name: recorded(name) for name in ('search_staff', 'propose', 'pending', 'get_proposal')}))

    def run(tools):
        tools['get_pds_office_overview']()
        tools['get_pds_office_capabilities']()
        tools['search_pds_office_records']('customers', 'Example')
        tools['get_pds_office_record']('customers', 'customer-a')
        tools['search_pds_staff']('Technician A')
        tools['prepare_pds_job_update']('job-a', '{"append_job_note":"Customer asked for an update"}')
        tools['list_pds_job_updates']()
        tools['get_pds_job_update']('proposal-a')
        tools['create_pds_work_plan']('Prepare morning work', '[{"title":"Draft estimate","kind":"estimate","job_id":"job-a"}]')
        tools['list_pds_work_plans']()
        tools['get_pds_work_plan']('plan-a')
        tools['attach_pds_work_plan_result']('plan-a', 1, 'step-a', 'document_draft', 'draft-a')
        assert not any(name.startswith(('approve_', 'execute_', 'send_')) for name in tools)
        with pytest.raises(HTTPException):
            tools['create_pds_work_plan']('Bad plan', '{}')

    captured = fake_sdk(monkeypatch, run)
    moses_agent.answer(request(), 'Review today and prepare what needs office approval.', [])
    assert [name for name, _ in calls] == [
        'overview', 'capabilities', 'search_records', 'record_detail',
        'search_staff', 'propose', 'pending', 'get_proposal',
        'create_plan', 'list_plans', 'get_plan', 'attach_result']
    assert calls[-1][1] == ('plan-a', 1, 'step-a', 'document_draft', 'draft-a')
    assert 'payroll review is not payroll approval' in captured['instructions']


def test_blank_model_output_does_not_deny_saved_work(monkeypatch):
    r = request()

    def save(_):
        r.state.moses_document_drafts = [{'id': 'saved'}]

    fake_sdk(monkeypatch, save, final='')
    answer = moses_agent.answer(r, 'Prepare the estimate.', [])
    assert 'saved' in answer.lower()
    assert 'No records were changed' not in answer


def test_document_draft_http_routes_preserve_contract_and_guards(monkeypatch):
    calls = []

    def recorded(name):
        def invoke(req, *args):
            calls.append((name, args))
            return {'operation': name, 'args': args}
        return invoke

    monkeypatch.setitem(sys.modules, 'app.services.moses_pds_document_drafts_613', SimpleNamespace(
        **{name: recorded(name) for name in ('list_drafts', 'prepare', 'get_draft',
                                           'update_draft', 'handoff', 'archive_draft', 'link_saved_document')}))
    monkeypatch.setitem(sys.modules, 'app.services.moses_pds_workplans_613', SimpleNamespace(
        **{name: recorded(name) for name in ('list_plans', 'create_plan', 'get_plan', 'attach_result')}))
    monkeypatch.setitem(sys.modules, 'app.services.moses_pds_job_actions_613', SimpleNamespace(
        **{name: recorded(name) for name in ('pending', 'propose', 'get_proposal', 'decide')}))
    app = FastAPI()

    @app.middleware('http')
    async def auth(req: Request, call_next):
        req.scope['session'] = {'active_platform': req.headers.get('workspace', 'pds')}
        req.state.auth_user = 'office-user' if req.headers.get('logged-in', 'yes') == 'yes' else None
        req.state.auth_role = req.headers.get('role', 'office_admin')
        return await call_next(req)

    app.include_router(assistant.router)
    client = TestClient(app)
    base = '/doorks-assistant/pds/document-drafts'
    routes = [
        ('GET', base, None, 'list_drafts'),
        ('POST', base, {'document_type': 'estimate', 'job_id': 'job-a', 'details': {'scope': 'Repair door'}}, 'prepare'),
        ('GET', base + '/draft-a', None, 'get_draft'),
        ('PATCH', base + '/draft-a', {'version': 1, 'details': {'labor_type': 'crew'}}, 'update_draft'),
        ('GET', base + '/draft-a/handoff', None, 'handoff'),
        ('POST', base + '/draft-a/archive', {'version': 2}, 'archive_draft'),
        ('POST', base + '/draft-a/link', {'version': 2, 'document_id': 'RE00101.pdf'}, 'link_saved_document'),
        ('GET', '/doorks-assistant/pds/work-plans', None, 'list_plans'),
        ('POST', '/doorks-assistant/pds/work-plans', {'title': 'Office review', 'steps': [
            {'title': 'Review open jobs', 'kind': 'review'}]}, 'create_plan'),
        ('GET', '/doorks-assistant/pds/work-plans/plan-a', None, 'get_plan'),
        ('POST', '/doorks-assistant/pds/work-plans/plan-a/results', {
            'version': 1, 'step_id': 'step-a', 'result_kind': 'document_draft', 'result_id': 'draft-a'}, 'attach_result'),
        ('GET', '/doorks-assistant/pds/job-proposals', None, 'pending'),
        ('POST', '/doorks-assistant/pds/job-proposals', {
            'job_id': 'job-a', 'changes': {'append_job_note': 'Customer requested an update'}}, 'propose'),
        ('GET', '/doorks-assistant/pds/job-proposals/proposal-a', None, 'get_proposal'),
        ('POST', '/doorks-assistant/pds/job-proposals/proposal-a/decide', {
            'version': 1, 'approve': True}, 'decide'),
    ]
    for method, url, body, operation in routes:
        result = client.request(method, url, json=body)
        assert result.status_code == 200, result.text
        assert result.json()['operation'] == operation
        before = len(calls)
        for headers, code in [({'role': 'tech'}, 403), ({'workspace': 'sdc'}, 403), ({'logged-in': 'no'}, 401)]:
            assert client.request(method, url, json=body, headers=headers).status_code == code
        assert len(calls) == before
    assert client.post(base, json={'document_type': 'invoice', 'job_id': 'job-a', 'approve': True}).status_code == 422
    assert client.patch(base + '/draft-a', json={'version': True, 'details': {}}).status_code == 422
    assert client.post('/doorks-assistant/pds/job-proposals/proposal-a/decide',
                       json={'version': 1, 'approve': 'yes'}).status_code == 422
