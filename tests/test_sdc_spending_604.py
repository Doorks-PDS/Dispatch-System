"""HTTP tests for accurate SDC expenditure totals and deliberate evidence links."""
from __future__ import annotations

import copy
import json
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
import pytest
from starlette.middleware.sessions import SessionMiddleware

from app.routers import document_vault, platforms, saddleback, sdc_accounting, workspaces
from app.services import sdc_spending


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding='utf-8')


def snapshot(root):
    return {str(path.relative_to(root)): (path.read_bytes(), path.stat().st_mtime_ns, path.stat().st_mode)
            for path in root.rglob('*') if path.is_file()}


@pytest.fixture
def client(tmp_path):
    app = FastAPI()
    app.state.data_dir = str(tmp_path)
    current = tmp_path / 'business_workspaces/sdc/expenses.json'
    legacy = tmp_path / 'saddleback_data.json'
    vault = tmp_path / 'document_vault/sdc/records.json'
    write(current, [
        {'id': 'e1', 'date': '2026-01-10', 'amount': '20.00', 'vendor': 'Same vendor', 'person_id': 'user:u1', 'person_name': 'Jason Brewster', 'expense_scope': 'personal'},
        {'id': 'e2', 'date': '2026-01-10', 'amount': '20.00', 'vendor': 'Same vendor'},
        {'id': 'migrated', 'date': '2026-01-12', 'amount': '10.00', 'legacy_saddleback_key': 'expenses:l1', 'legacy_saddleback_id': 'l1'},
    ])
    write(legacy, {'version': 1, 'orders': [{'id': 'sale', 'total': 50000}], 'expenses': [
        {'id': 'l1', 'date': '2026-01-12', 'amount': 10},
        {'id': 'l2', 'date': '2026-02-01', 'amount': 30},
        {'date': '2026-01-18', 'amount': '2.50'},
        {'id': 'refund', 'date': '2025-12-31', 'amount': '-4.00'},
    ], 'purchases': [{'id': 'p1', 'date': '2026-01-20', 'amount': '5.00', 'tax_paid': 1.25}]})
    write(vault, [
        {'id': 'receipt', 'document_type': 'receipt', 'document_date': '2026-01-10', 'created_at': '2026-02-20', 'amount': 9999, 'extracted': {'total': 9999}, 'attachment': 'receipt.pdf'},
        {'id': 'statement', 'document_type': 'statement', 'document_date': '2026-01-31', 'extracted': {'transactions': [{'amount': 10000}]}, 'attachment': 'statement.pdf'},
    ])
    write(tmp_path / 'document_vault/pds/records.json', [{'id': 'pds-only', 'document_type': 'receipt'}])
    write(tmp_path / 'business_workspaces/pds/expenses.json', [{'id': 'pds-expense', 'amount': 999999}])
    write(tmp_path / 'business_workspaces/sdc/orders.json', [{'id': 'order-sdc', 'ref': 'SDC-100'}])
    write(tmp_path / 'users.json', {'items': [{'id': 'u1', 'name': 'Jason Brewster', 'active': True, 'password_hash': 'do-not-return'},
                                            {'id': 'u2', 'name': 'Manny', 'active': True}]})
    write(tmp_path / 'employees.json', {'items': [{'id': 'emp1', 'name': 'Sam', 'status': 'Active', 'pay_rate': 77}]})
    def forbidden_read():
        raise AssertionError('Legacy get/list methods must not be called by the read-only view')
    app.state.saddleback_store = SimpleNamespace(path=legacy, get_all=forbidden_read)
    app.state.users_store = SimpleNamespace(path=tmp_path / 'users.json')
    app.state.employees_store = SimpleNamespace(path=tmp_path / 'employees.json', list=forbidden_read)

    @app.middleware('http')
    async def auth(request: Request, call_next):
        role = request.headers.get('x-role', 'office_admin')
        request.state.auth_user = None if role == 'anonymous' else {'id': 'u1', 'name': 'Jason Brewster', 'role': role}
        request.state.auth_role = None if role == 'anonymous' else role
        return await call_next(request)

    app.add_middleware(SessionMiddleware, secret_key='isolated-sdc-spending')
    for module in (platforms, workspaces, document_vault, sdc_accounting):
        app.include_router(module.router)

    @app.get('/__select__')
    def select(request: Request, platform: str = 'sdc'):
        request.session['active_platform'] = platform
        return {'platform': platform}

    with TestClient(app) as value:
        value.root, value.current, value.legacy, value.vault = tmp_path, current, legacy, vault
        value.get('/__select__')
        yield value


def get(client, **params):
    response = client.get('/sdc/accounting/spending', params={'period': 'all', **params})
    assert response.status_code == 200, response.text
    return response.json()


def post(client, **data):
    return client.post('/sdc/accounting/expenses', json={'data': data})


def test_projection_combines_partial_migration_without_double_counting_or_writes(client):
    before = snapshot(client.root)
    result = get(client)
    assert result['summary']['net'] == '83.50'
    assert result['summary']['outflows'] == '87.50'
    assert result['summary']['refunds'] == '4.00'
    assert result['summary']['transaction_count'] == 7
    assert result['summary']['deduplicated_count'] == 1
    assert result['summary']['legacy_missing_id_count'] == 1
    assert result['summary']['unassigned_count'] == 6
    assert len([row for row in result['items'] if row['amount'] == '20.00']) == 2
    assert len(result['documents']) == 2
    assert 'do-not-return' not in json.dumps(result) and 'pay_rate' not in json.dumps(result)
    assert snapshot(client.root) == before


def test_month_year_all_custom_and_person_use_transaction_dates(client):
    assert get(client, period='month', month='2026-01')['summary']['net'] == '57.50'
    assert get(client, period='year', year='2026')['summary']['net'] == '87.50'
    assert get(client, period='custom', from_date='2026-01-10', to_date='2026-01-12')['summary']['net'] == '50.00'
    result = get(client, person='self')
    assert result['summary']['net'] == '20.00'
    assert result['items'][0]['person_id'] == 'sdc:jason-brewster'
    assert get(client, person='unassigned')['summary']['net'] == '63.50'
    assert get(client, scope='personal')['summary']['net'] == '20.00'
    assert get(client, scope='unclassified')['summary']['net'] == '63.50'
    assert {row['id'] for row in result['people']} == {'unassigned', 'sdc:jason-brewster', 'sdc:reese-brewster'}


@pytest.mark.parametrize('params', [{'period': 'month', 'month': '2026-13'}, {'period': 'year', 'year': 'x'},
                                   {'period': 'custom', 'from_date': '2026-02-01', 'to_date': '2026-01-01'},
                                   {'period': 'custom'}, {'person': 'user:unknown'}, {'scope': 'unknown'}])
def test_invalid_filters_are_rejected(client, params):
    before = snapshot(client.root)
    assert client.get('/sdc/accounting/spending', params=params).status_code == 422
    assert snapshot(client.root) == before


def test_unknown_dates_and_invalid_amounts_are_visible_without_guessed_totals(client):
    rows = json.loads(client.current.read_text())
    rows += [{'id': 'undated', 'amount': '7.00', 'created_at': '2026-01-01', 'document_date': '2026-01-01'},
             {'id': 'bad', 'date': '2026-01-01', 'amount': 'NaN'},
             {'id': 'blank', 'date': '2026-01-01', 'amount': ''},
             {'id': 'fraction', 'date': '2026-01-01', 'amount': '1.001'}]
    write(client.current, rows)
    month = get(client, period='month', month='2026-01')
    assert month['summary']['net'] == '57.50'
    assert month['summary']['undated_count'] == 1 and month['summary']['invalid_amount_count'] == 3
    undated = next(row for row in month['items'] if row['record_id'] == 'undated')
    assert undated['date'] == '' and undated['included_in_total'] is False
    assert month['summary']['partial'] is True
    assert get(client)['summary']['net'] == '90.50'


@pytest.mark.parametrize('conflict', [False, True])
def test_duplicate_current_provenance_counts_once_or_excludes_conflicting_values(client, conflict):
    rows = json.loads(client.current.read_text())
    duplicate = copy.deepcopy(rows[2]); duplicate['id'] = 'second-copy'
    if conflict:
        duplicate['amount'] = '11.00'
    rows.append(duplicate); write(client.current, rows)
    result = get(client)
    item = next(row for row in result['items'] if row['legacy_key'] == 'expenses:l1')
    assert result['summary']['net'] == ('73.50' if conflict else '83.50')
    assert item['conflict'] is conflict
    assert result['summary']['conflict_count'] == int(conflict)
    assert set(item['duplicate_record_ids']) == {'migrated', 'second-copy'}
    if conflict:
        assert item['amount'] is None and item['editable'] is False
        assert {row['amount'] for row in item['source_copies']} == {'10.00', '11.00'}


def test_identical_legacy_rows_without_ids_are_ambiguous_not_assumed_one_purchase(client):
    legacy = json.loads(client.legacy.read_text())
    legacy['expenses'].append(copy.deepcopy(legacy['expenses'][2]))
    write(client.legacy, legacy)
    result = get(client)
    assert result['summary']['conflict_count'] == 1
    assert result['summary']['legacy_missing_id_count'] == 1
    assert result['summary']['net'] == '81.00'


def test_earlier_migration_cannot_hide_ambiguous_no_id_legacy_rows(client):
    legacy = json.loads(client.legacy.read_text())
    original = legacy['expenses'][2]
    legacy['expenses'].append(copy.deepcopy(original)); write(client.legacy, legacy)
    rows = json.loads(client.current.read_text())
    rows.append({**original, 'id': 'earlier-copy', 'legacy_saddleback_key': sdc_spending.legacy_key('expenses', original), 'legacy_saddleback_id': ''})
    write(client.current, rows)
    result = get(client)
    assert result['summary']['conflict_count'] == 1
    assert result['summary']['net'] == '81.00'
    conflict = next(row for row in result['items'] if row['conflict'])
    assert len(conflict['source_copies']) == 3


def test_projection_total_is_stable_when_remaining_legacy_rows_are_explicitly_migrated(client):
    before = get(client)
    original_bytes = client.legacy.read_bytes()
    legacy = json.loads(original_bytes)
    current = json.loads(client.current.read_text())
    keys = {row.get('legacy_saddleback_key') for row in current}
    for kind in ('expenses', 'purchases'):
        for index, row in enumerate(legacy[kind]):
            key = sdc_spending.legacy_key(kind, row)
            if key not in keys:
                current.append({**row, 'id': kind + '-copy-' + str(index), 'legacy_saddleback_key': key,
                                'legacy_saddleback_id': str(row.get('id', '')), 'legacy_record_type': kind})
    write(client.current, current)
    after = get(client)
    assert after['summary']['net'] == before['summary']['net']
    assert after['summary']['transaction_count'] == before['summary']['transaction_count']
    assert after['summary']['legacy_missing_id_count'] == 1
    assert client.legacy.read_bytes() == original_bytes


@pytest.mark.parametrize('role', ['anonymous', 'office', 'lead', 'tech', 'admin'])
def test_spending_read_and_write_require_selected_sdc_office_admin(client, role):
    before = snapshot(client.root)
    expected = 401 if role == 'anonymous' else 403
    headers = {'x-role': role}
    assert client.get('/sdc/accounting/spending', headers=headers).status_code == expected
    assert client.post('/sdc/accounting/expenses', headers=headers, json={'data': {'date': '2026-01-01', 'amount': 12}}).status_code == expected
    assert client.patch('/sdc/accounting/expenses/e1', headers=headers, json={'data': {'notes': 'denied'}}).status_code == expected
    assert snapshot(client.root) == before


def test_admin_in_other_workspace_cannot_read_or_write_sdc(client):
    client.get('/__select__', params={'platform': 'pds'})
    before = snapshot(client.root)
    assert client.get('/sdc/accounting/spending').status_code == 403
    assert post(client, date='2026-01-01', amount='1.00').status_code == 403
    assert snapshot(client.root) == before


def test_upload_does_not_post_expense_and_reviewed_receipt_links_once(client):
    before = get(client)['summary']['net']
    response = client.post('/document-vault/sdc', data={'document_type': 'receipt', 'notes': 'Receipt shows $8.25'},
                           files={'file': ('new.pdf', b'%PDF-1.4 fixture', 'application/pdf')})
    assert response.status_code == 200, response.text
    document = response.json()['item']['id']
    assert get(client)['summary']['net'] == before
    saved = post(client, date='2026-01-25', amount='8.25', vendor='Supplier', person_id='sdc:jason-brewster',
                 expense_scope='business', document_id=document, source_order_id='order-sdc')
    assert saved.status_code == 200, saved.text
    identifier = saved.json()['item']['id']
    result = get(client)
    assert result['summary']['net'] == '91.75'
    item = next(row for row in result['items'] if row['record_id'] == identifier)
    assert item['source_order_id'] == 'order-sdc'
    assert item['document_links'][0]['file_url'].startswith('/document-vault/sdc/')
    assert post(client, date='2026-01-25', amount='8.25', document_id=document).status_code == 409


def test_linking_statement_to_existing_receipt_expense_does_not_add_amount(client):
    saved = post(client, date='2026-01-25', amount='8.25', document_id='receipt')
    identifier = saved.json()['item']['id']
    before = get(client)['summary']['net']
    linked = client.patch('/sdc/accounting/expenses/' + identifier,
                          json={'data': {'document_id': 'statement', 'document_line_id': 'bank-transaction-123'}})
    assert linked.status_code == 200, linked.text
    assert len(linked.json()['item']['document_links']) == 2
    assert get(client)['summary']['net'] == before
    repeated = client.patch('/sdc/accounting/expenses/' + identifier,
                            json={'data': {'document_id': 'statement', 'document_line_id': 'bank-transaction-123'}})
    assert repeated.status_code == 200 and len(repeated.json()['item']['document_links']) == 2
    assert post(client, date='2026-01-25', amount=8.25, document_id='statement', document_line_id='bank-transaction-123').status_code == 409
    assert post(client, date='2026-01-25', amount=9, document_id='statement', document_line_id='bank-transaction-124').status_code == 200
    assert post(client, date='2026-01-25', amount=2000, document_id='statement').status_code == 422


@pytest.mark.parametrize('document,line', [('receipt', ''), ('statement', 'legacy-bank-transaction')])
def test_legacy_evidence_cannot_be_used_for_another_expense_but_its_original_can_be_reviewed(client, document, line):
    legacy = json.loads(client.legacy.read_text())
    legacy['expenses'][1].update(document_id=document, document_line_id=line)
    write(client.legacy, legacy)
    original = client.legacy.read_bytes()
    before = snapshot(client.root)
    data = {'date': '2026-02-01', 'amount': '30.00', 'document_id': document, 'document_line_id': line}
    assert post(client, **data).status_code == 409
    assert client.post('/workspaces/sdc/expenses', json={'data': data}).status_code == 409
    assert client.patch('/workspaces/sdc/expenses/e1', json={'data': data}).status_code == 409
    assert snapshot(client.root) == before
    assert get(client)['summary']['net'] == '83.50'
    reviewed = post(client, **data, legacy_key='expenses:l2', person_id='sdc:jason-brewster')
    assert reviewed.status_code == 200, reviewed.text
    identifier = reviewed.json()['item']['id']
    assert get(client)['summary']['net'] == '83.50'
    again = client.patch('/sdc/accounting/expenses/' + identifier, json={'data': data})
    assert again.status_code == 200, again.text
    assert len(again.json()['item']['document_links']) == 1
    assert client.legacy.read_bytes() == original


@pytest.mark.parametrize('document', ['pds-only', '../pds/records.json', 'unknown'])
def test_evidence_must_be_a_real_sdc_document(client, document):
    before = snapshot(client.root)
    assert post(client, date='2026-01-01', amount='10.00', document_id=document).status_code == 422
    assert snapshot(client.root) == before


def test_legacy_review_creates_one_current_copy_and_keeps_original_bytes(client):
    original = client.legacy.read_bytes()
    item = next(row for row in get(client)['items'] if row['legacy_key'] == 'purchases:p1')
    result = post(client, date=item['date'], amount='6.00', person_id='sdc:reese-brewster',
                  expense_scope='business', legacy_key=item['legacy_key'], notes='Reviewed amount against receipt')
    assert result.status_code == 200, result.text
    assert result.json()['item']['legacy_saddleback_key'] == 'purchases:p1'
    assert get(client)['summary']['net'] == '84.50'
    assert get(client, person='sdc:reese-brewster')['summary']['net'] == '6.00'
    assert post(client, date=item['date'], amount='6.00', legacy_key=item['legacy_key']).status_code == 409
    assert client.legacy.read_bytes() == original


def test_manual_entry_retry_is_idempotent_and_distinct_requests_can_have_equal_amounts(client):
    values = {'date': '2026-01-25', 'amount': '8.25', 'request_id': 'request-604-first'}
    first = post(client, **values)
    again = post(client, **values)
    assert first.status_code == again.status_code == 200
    assert first.json()['item']['id'] == again.json()['item']['id']
    assert again.json()['already_saved'] is True
    assert post(client, **{**values, 'amount': '8.26'}).status_code == 409
    second = post(client, **{**values, 'request_id': 'request-604-second'})
    assert second.status_code == 200 and second.json()['item']['id'] != first.json()['item']['id']
    assert get(client)['summary']['net'] == '100.00'


@pytest.mark.parametrize('data', [{'date': 'wrong', 'amount': 1}, {'date': '2026-01-01', 'amount': 'Infinity'},
                                {'date': '2026-01-01', 'amount': '1.001'}, {'date': '2026-01-01'},
                                {'date': '2026-01-01', 'amount': 1, 'person_id': 'user:missing'},
                                {'date': '2026-01-01', 'amount': 1, 'source_order_id': 'pds-order'}])
def test_bad_reviewed_expenses_fail_without_writes(client, data):
    before = snapshot(client.root)
    response = post(client, **data)
    assert response.status_code in (422, 404), response.text
    assert snapshot(client.root) == before


def test_generic_sdc_crud_cannot_forge_origin_or_bypass_amount_date_person_validation(client):
    before = snapshot(client.root)
    for data in ({'amount': 'NaN'}, {'date': 'bad'}, {'transaction_date': 'bad'},
                 {'legacy_saddleback_key': 'expenses:l2'}, {'creation_request_id': 'forged'},
                 {'person_name': 'Jason Brewster'}, {'document_id': 'pds-only'}):
        response = client.patch('/workspaces/sdc/expenses/e1', json={'data': data})
        assert response.status_code == 422, response.text
    assert snapshot(client.root) == before


def test_expense_write_is_atomic_and_preserves_source_files_on_replace_failure(client, monkeypatch):
    before = snapshot(client.root)
    def fail(source, destination):
        raise OSError('injected atomic replacement failure')
    monkeypatch.setattr(sdc_spending.os, 'replace', fail)
    with pytest.raises(OSError, match='injected atomic'):
        post(client, date='2026-01-01', amount='9.00')
    assert snapshot(client.root) == before
    assert not list(client.current.parent.glob('.sdc-expenses-*'))


def test_corrupt_source_is_not_replaced_with_empty_data_or_silent_zero_totals(client):
    client.legacy.write_text('{broken JSON')
    before = snapshot(client.root)
    assert client.get('/sdc/accounting/spending').status_code == 409
    assert post(client, date='2026-01-01', amount='9.00').status_code == 409
    assert snapshot(client.root) == before


@pytest.mark.parametrize('platform,kind,amount,currency,expected', [
    ('sdc', 'receipt', '12.34', 'USD', '12.34'),
    ('sdc', 'receipt', 'Infinity', 'USD', ''),
    ('sdc', 'receipt', '12.34', 'EUR', '12.34'),
    ('sdc', 'statement', '9000.00', 'USD', None),
    ('pds', 'receipt', '12.34', 'USD', None),
])
def test_sdc_receipt_preview_only_suggests_valid_amount_without_posting(client, monkeypatch, platform, kind, amount, currency, expected):
    monkeypatch.setenv('OPENAI_API_KEY', 'isolated-preview-fixture')
    client.get('/__select__', params={'platform': platform})
    before = snapshot(client.root)
    fields = {'vendor': 'Example', 'document_date': '2026-01-10', 'amount': amount, 'currency': currency}
    class Response:
        def raise_for_status(self):
            return None
        def json(self):
            return {'output': [{'content': [{'type': 'output_text', 'text': json.dumps(fields)}]}]}
    class Provider:
        def __init__(self, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            pass
        async def post(self, *args, **kwargs):
            prompt = kwargs['json']['input'][0]['content'][0]['text']
            assert ('receipt total' in prompt) is (platform == 'sdc' and kind == 'receipt')
            return Response()
    monkeypatch.setattr(document_vault.httpx, 'AsyncClient', Provider)
    result = client.post('/document-vault/' + platform + '/preview-file', data={'document_type': kind},
                         files={'file': ('receipt.pdf', b'%PDF-1.4 fixture', 'application/pdf')})
    assert result.status_code == 200, result.text
    suggested = result.json()['fields']
    if expected is None:
        assert 'amount' not in suggested and 'currency' not in suggested
    else:
        assert suggested['amount'] == expected and suggested['currency'] == currency
    assert snapshot(client.root) == before


def test_saved_receipt_suggestions_are_not_expenses_and_statement_balances_are_not_suggested(client):
    documents = json.loads(client.vault.read_text())
    documents[0]['extracted'] = {'amount': '25.50', 'currency': 'EUR'}
    documents[1]['extracted'] = {'amount': '2000.00', 'currency': 'USD'}
    write(client.vault, documents)
    result = get(client)
    by_id = {row['id']: row for row in result['documents']}
    assert by_id['receipt']['suggested_amount'] == '25.50'
    assert by_id['receipt']['suggested_currency'] == 'EUR'
    assert by_id['statement']['suggested_amount'] is None
    assert result['summary']['net'] == '83.50'
