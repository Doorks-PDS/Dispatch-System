"""Real Agents SDK regressions; all model responses are local, with no API call.

The optional import keeps source-only development environments usable. The
release installer separately requires the pinned SDK before applying files.
"""
import json
from types import SimpleNamespace

import pytest

agents = pytest.importorskip('agents')
from agents import Model, ModelResponse, Runner
from agents.usage import Usage
from openai.types.responses import ResponseFunctionToolCall, ResponseOutputMessage, ResponseOutputText
from openai.types.responses.response_usage import InputTokensDetails

from app.routers import doorks_assistant as assistant
from app.services import moses_agent
from app.services import moses_pds_document_drafts_613 as drafts


def test_usage_initialization_supports_required_cache_write_tokens():
    # This exact constructor crashed in the old resolved Agents/OpenAI pair.
    usage = Usage()
    assert usage.input_tokens_details.cached_tokens == 0
    if 'cache_write_tokens' in InputTokensDetails.model_fields:
        assert usage.input_tokens_details.cache_write_tokens == 0
    usage.add(Usage(requests=1, input_tokens=10, output_tokens=4, total_tokens=14))
    assert (usage.requests, usage.total_tokens) == (1, 14)


def test_real_sdk_accepts_all_pds_tool_schemas(monkeypatch):
    captured = {}

    def inspect(agent, turns, **kwargs):
        captured['tools'] = agent.tools
        assert kwargs['run_config'].tracing_disabled is True
        return SimpleNamespace(final_output='Schema check only.')

    monkeypatch.setattr(Runner, 'run_sync', staticmethod(inspect))
    monkeypatch.delenv('DOORKS_MOSES_WEB_SEARCH_ENABLED', raising=False)
    request = SimpleNamespace(state=SimpleNamespace(auth_user='office', auth_role='office_admin'),
                              session={'active_platform': 'pds'}, app=SimpleNamespace(state=SimpleNamespace()))
    assert moses_agent.answer(request, 'Review the office.', []) == 'Schema check only.'
    names = {tool.name for tool in captured['tools']}
    assert {'prepare_pds_document_draft', 'prepare_pds_job_update', 'create_pds_work_plan',
            'search_pds_catalog_parts', 'get_pds_office_overview'} <= names
    assert not any(name.startswith(('approve_', 'execute_', 'send_')) for name in names)
    for tool in captured['tools']:
        schema = tool.params_json_schema
        assert schema['type'] == 'object'
        assert schema['additionalProperties'] is False
        assert set(schema.get('properties', {})) == set(schema.get('required', []))


class LocalModel(Model):
    def __init__(self, calls):
        self.calls = list(calls)
        self.turns = 0

    async def get_response(self, *args, **kwargs):
        self.turns += 1
        if self.calls:
            name, arguments = self.calls.pop(0)
            ident = 'local-call-' + str(self.turns)
            output = [ResponseFunctionToolCall(id=ident, call_id=ident, type='function_call',
                                              name=name, arguments=json.dumps(arguments))]
        else:
            output = [ResponseOutputMessage(id='local-message', type='message', role='assistant',
                status='completed', content=[ResponseOutputText(type='output_text',
                    text='The editable draft is saved for review. The remaining choices still need confirmation.',
                    annotations=[])])]
        return ModelResponse(output=output, usage=Usage(requests=1, input_tokens=20,
                             output_tokens=8, total_tokens=28), response_id='local-response-' + str(self.turns))

    async def stream_response(self, *args, **kwargs):
        raise AssertionError('Streaming was not requested')
        yield  # pragma: no cover


@pytest.mark.parametrize('document_type', ['estimate', 'invoice', 'purchase_order'])
def test_real_sdk_tool_turn_persists_user_example_without_issuing(monkeypatch, tmp_path, document_type):
    job = {'id': 'job-a', 'job_number': '1126-101', 'customer': 'Example Customer',
           'address': '100 Example Street', 'status': 'Complete', 'completion_forms': [
               {'id': 'form-a', 'tech_notes': 'Replaced the main entrance exit device and tested operation.'}]}
    calendar = tmp_path / 'calendar_jobs.json'
    calendar.write_text(json.dumps({'jobs': [job]}))
    (tmp_path / 'parts_catalog.json').write_text(json.dumps({'items': [
        {'id': 'ar-8600', 'part_number': '8600-36-628', 'manufacturer': 'Adams Rite',
         'description': '8600 exit device, 36 inch, clear anodized', 'price': 631, 'supplier_rate': 315}]}))
    (tmp_path / 'pricing.json').write_text(json.dumps({'labor': 175, 'crew_labor': 235,
                                                     'trip': 175, 'fuel': 20, 'tax': 7.75}))
    supplier_dir = tmp_path / 'pds_suppliers'
    supplier_dir.mkdir()
    (supplier_dir / 'records.json').write_text(json.dumps([{'id': 'home', 'name': 'The Home Depot'}]))
    before = {path: path.read_bytes() for path in tmp_path.rglob('*.json')}
    state = SimpleNamespace(data_dir=tmp_path,
        calendar_store=SimpleNamespace(path=calendar, get_job=lambda _: dict(job), list_jobs=lambda: [dict(job)]),
        documents_store=SimpleNamespace(list_documents=lambda **_: []))
    request = SimpleNamespace(state=SimpleNamespace(auth_user={'id': 'office'}, auth_role='office_admin'),
                              session={'active_platform': 'pds'}, app=SimpleNamespace(state=state))
    if document_type == 'estimate':
        message = 'Prepare an estimate to furnish and install an Adams Rite 8600-36-628 at the main entrance; quantity 1.'
        details = {'scope': 'Furnish and install an Adams Rite 8600-36-628 at the main entrance.',
                   'parts': [{'part_id': 'ar-8600', 'quantity': 1}]}
        lookup = ('search_pds_catalog_parts', {'query': 'Adams Rite 8600'})
    elif document_type == 'purchase_order':
        message = 'Prepare a Home Depot purchase order for miscellaneous parts for this job.'
        details = {'supplier_id': 'home', 'scope': 'miscellaneous parts'}
        lookup = ('search_pds_suppliers', {'query': 'Home Depot'})
    else:
        message = 'Prepare an invoice for this completed job from its saved completion form.'
        details = {}
        lookup = ('get_pds_verified_invoice_handoff', {'job_id': 'job-a'})
    model = LocalModel([lookup, ('prepare_pds_document_draft', {
        'document_type': document_type, 'job_id': 'job-a', 'details_json': json.dumps(details)})])
    original_run = Runner.run_sync
    failures = []

    def local_run(agent, turns, **kwargs):
        agent.model = model
        try:
            return original_run(agent, turns, **kwargs)
        except Exception:
            import traceback
            failures.append(traceback.format_exc())
            raise

    monkeypatch.setattr(Runner, 'run_sync', staticmethod(local_run))
    monkeypatch.setattr(moses_agent, 'readiness', lambda *_: {'ready_for_live_check': True})
    monkeypatch.delenv('DOORKS_MOSES_WEB_SEARCH_ENABLED', raising=False)
    monkeypatch.delenv('OPENAI_API_KEY', raising=False)
    for name in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'http_proxy', 'https_proxy', 'all_proxy'):
        monkeypatch.delenv(name, raising=False)
    import httpx
    monkeypatch.setattr(httpx.Client, 'send', lambda *_a, **_kw: pytest.fail('Unexpected network request'))
    monkeypatch.setattr(httpx.AsyncClient, 'send', lambda *_a, **_kw: pytest.fail('Unexpected network request'))
    result = assistant.chat(assistant.Message(message=message, job_context={'job_id': 'job-a'}), request)
    assert model.turns == 3, '\n'.join(failures)
    assert len(result['document_drafts']) == 1, result
    card = result['document_drafts'][0]
    assert card['document_type'] == document_type
    saved = drafts.get_draft(request, card['id'])['draft']
    assert saved['job_id'] == 'job-a'
    assert saved['missing_fields']  # No invented hours, shipping or purchase cost.
    assert saved['numbered'] is False and saved['sent'] is False
    assert all(path.read_bytes() == data for path, data in before.items())
    assert not (tmp_path / 'pds_purchase_orders').exists()
    assert not (tmp_path / 'documents_index.json').exists()
    if document_type == 'invoice':
        assert not saved['editor'].get('reference')
