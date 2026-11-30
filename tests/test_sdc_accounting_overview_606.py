"""Financial identities, date bases and read-only isolation for the SDC hub."""
from __future__ import annotations

import copy
import json
from types import SimpleNamespace

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
import pytest
from starlette.middleware.sessions import SessionMiddleware

from app.routers import accounting_ledger, sdc_accounting


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding='utf-8')


def snapshot(root):
    return {str(path.relative_to(root)): (path.read_bytes(), path.stat().st_mtime_ns, path.stat().st_mode)
            for path in root.rglob('*') if path.is_file()}


@pytest.fixture
def client(tmp_path):
    app = FastAPI()
    app.state.data_dir = str(tmp_path)
    paths = {kind: tmp_path / 'business_workspaces/sdc' / (kind + '.json')
             for kind in ('orders', 'estimates_invoices', 'receivables', 'expenses')}
    paths['legacy'] = tmp_path / 'saddleback_data.json'
    paths['payments'] = tmp_path / 'accounting_ledger/sdc/payments.json'
    paths['documents'] = tmp_path / 'document_vault/sdc/records.json'
    for key, path in paths.items():
        write(path, {'orders': [], 'expenses': [], 'purchases': []} if key == 'legacy' else [])

    def forbidden():
        raise AssertionError('Read-only accounting must not call legacy get_all')

    app.state.saddleback_store = SimpleNamespace(path=paths['legacy'], get_all=forbidden)

    @app.middleware('http')
    async def auth(request: Request, call_next):
        role = request.headers.get('x-role', 'office_admin')
        request.state.auth_user = None if role == 'anonymous' else {'id': 'u1', 'name': 'Owner', 'role': role}
        request.state.auth_role = None if role == 'anonymous' else role
        return await call_next(request)

    app.add_middleware(SessionMiddleware, secret_key='isolated-sdc-overview')
    app.include_router(sdc_accounting.router)
    app.include_router(accounting_ledger.router)

    @app.get('/__select__')
    def select(request: Request, platform: str = 'sdc'):
        request.session['active_platform'] = platform
        return {'platform': platform}

    with TestClient(app) as value:
        value.root, value.paths = tmp_path, paths
        value.get('/__select__')
        yield value


def get(client, **params):
    response = client.get('/sdc/accounting/overview', params={'period': 'all', **params})
    assert response.status_code == 200, response.text
    return response.json()


def seed(client):
    legacy = {'orders': [
        {'id': 'l1', 'date': '2026-01-10', 'ref': 'OLD-1', 'customer': 'Same customer', 'category': 'Doors', 'channel': 'Etsy', 'total': '100.00', 'payment_received': '100.00'},
        {'id': 'l2', 'date': '2026-01-11', 'ref': 'OLD-2', 'customer': 'Same customer', 'category': 'Signs', 'channel': 'In person', 'total': '50.00', 'status': 'Delivered'},
        {'id': 'l3', 'date': '2026-01-11', 'ref': 'OLD-3', 'customer': 'Same customer', 'category': 'Signs', 'channel': 'In person', 'total': '50.00', 'status': 'Open'},
    ], 'expenses': [], 'purchases': []}
    migrated = {**legacy['orders'][0], 'id': 'migrated', 'legacy_saddleback_key': 'orders:l1', 'legacy_saddleback_id': 'l1'}
    orders = [migrated,
        {'id': 'new', 'order_date': '2026-01-12', 'ref': 'NEW-1', 'customer': 'Buyer', 'category': 'Doors', 'channel': 'Direct', 'total': '100.00', 'payment_received': '40.00', 'payment_date': '2026-02-02'},
        {'id': 'unpaid', 'date': '2026-01-15', 'ref': 'NEW-2', 'customer': 'Unpaid buyer', 'category': 'Doors', 'total': '200.00', 'paid': '0.00', 'status': 'Unpaid'},
        {'id': 'cancelled', 'date': '2026-01-16', 'ref': 'VOID-1', 'total': '30.00', 'paid': '0', 'status': 'Cancelled'},
        {'id': 'returned', 'date': '2026-01-20', 'ref': 'RETURN-1', 'category': 'Doors', 'channel': 'Direct', 'total': '100.00', 'payment_received': '100.00', 'payment_date': '2026-01-20', 'refund_amount': '20.00', 'refund_date': '2026-01-25'},
    ]
    invoices = [{'id': 'inv1', 'document_type': 'Invoice', 'document_number': 'INV-1', 'source_order_id': 'new',
                 'date': '2026-01-15', 'total': '100.00', 'paid': '40.00'}]
    expenses = [
        {'id': 'e1', 'date': '2026-01-18', 'amount': '20.00', 'category': 'Materials', 'expense_scope': 'business'},
        {'id': 'e2', 'date': '2026-01-21', 'amount': '5.00', 'category': 'Fees', 'expense_scope': 'business'},
        {'id': 'er', 'date': '2026-01-22', 'amount': '-2.00', 'category': 'Materials', 'expense_scope': 'business'},
        {'id': 'cc', 'date': '2026-01-22', 'amount': '100.00', 'category': 'Credit card payment'},
    ]
    payments = [
        {'id': 'p1', 'direction': 'received', 'date': '2026-02-02', 'amount': '40.00', 'reference_id': 'INV-1', 'party': 'Buyer', 'method': 'Cash'},
        {'id': 'p2', 'direction': 'sent', 'date': '2026-01-25', 'amount': '20.00', 'reference_id': 'BILL-1', 'source_expense_id': 'e1', 'method': 'Card'},
        {'id': 'p3', 'direction': 'sent', 'date': '2026-01-26', 'amount': '7.00', 'reference_id': 'BILL-OTHER', 'method': 'ACH'},
        {'id': 'transfer', 'direction': 'sent', 'date': '2026-01-26', 'amount': '100.00', 'reference_id': 'CC-1', 'category': 'Credit card repayment'},
    ]
    for key, data in [('orders', orders), ('legacy', legacy), ('estimates_invoices', invoices), ('expenses', expenses), ('payments', payments)]:
        write(client.paths[key], data)


def test_known_sales_receipts_expenses_and_balances_have_distinct_bases(client):
    seed(client)
    before = snapshot(client.root)
    result = get(client)
    summary = result['summary']
    assert summary['gross_order_sales'] == '600.00'
    assert summary['order_refunds'] == '20.00'
    assert summary['net_order_sales'] == '580.00'
    assert summary['recorded_receipts'] == '140.00'
    assert summary['recorded_customer_refunds'] == '20.00'
    assert summary['net_recorded_receipts'] == '120.00'
    assert summary['expense_outflows'] == '25.00'
    assert summary['expense_refunds'] == '2.00'
    assert summary['net_expenses'] == '23.00'
    assert summary['recorded_cash_outflows'] == '52.00'
    assert summary['net_recorded_cash_flow'] == '90.00'
    assert summary['outstanding_balance'] == '260.00'
    assert summary['undated_paid_summary'] == '100.00'
    assert summary['undated_paid_summary_count'] == 1
    assert summary['cancelled_order_count'] == 1
    assert summary['deduplicated_order_count'] == 1
    assert len([row for row in result['orders'] if row['total'] == '50.00']) == 2
    migrated = next(row for row in result['orders'] if row['record_id'] == 'migrated')
    assert migrated['source'] == 'workspace' and len(migrated['source_copies']) == 2
    assert next(row for row in result['expenses'] if row['record_id'] == 'e1')['included_in_cash_flow'] is False
    assert snapshot(client.root) == before


def test_order_dates_and_payment_dates_filter_independently(client):
    seed(client)
    january = get(client, period='month', month='2026-01')
    february = get(client, period='month', month='2026-02')
    assert january['summary']['net_order_sales'] == '580.00'
    assert january['summary']['recorded_receipts'] == '100.00'
    assert january['summary']['net_recorded_cash_flow'] == '50.00'
    assert february['summary']['gross_order_sales'] == '0.00'
    assert february['summary']['recorded_receipts'] == '40.00'
    assert february['summary']['net_recorded_cash_flow'] == '40.00'
    assert get(client, period='year', year='2025')['summary']['gross_order_sales'] == '0.00'
    assert get(client, period='year', year='2026')['summary']['gross_order_sales'] == '600.00'
    ranged = get(client, period='custom', from_date='2026-01-20', to_date='2026-01-25')
    assert ranged['summary']['gross_order_sales'] == '100.00'
    assert ranged['summary']['recorded_receipts'] == '100.00'
    assert ranged['summary']['recorded_customer_refunds'] == '20.00'
    assert ranged['summary']['undated_paid_summary'] == '100.00'
    assert all(row['scope'] == 'all_time_history' for row in ranged['undated_paid_summaries'])


def test_category_and_channel_breakdowns_reconcile_to_known_sales(client):
    seed(client)
    result = get(client)
    categories = {row['name']: row for row in result['breakdowns']['sales_by_category']}
    assert categories['Doors']['gross'] == '500.00'
    assert categories['Doors']['net'] == '480.00'
    assert categories['Signs']['gross'] == '100.00'
    channels = {row['name']: row for row in result['breakdowns']['sales_by_channel']}
    assert channels['Etsy']['net'] == '100.00'
    assert channels['In person']['net'] == '100.00'
    expenses = {row['name']: row for row in result['breakdowns']['expenses_by_category']}
    assert expenses['Materials']['net'] == '18.00'
    assert expenses['Fees']['net'] == '5.00'
    assert expenses['Credit card payment']['net'] == '0.00'


def test_ledger_receipt_suppresses_linked_order_invoice_and_receivable_summaries(client):
    seed(client)
    write(client.paths['receivables'], [{'id': 'ar1', 'invoice_number': 'INV-1', 'invoice_date': '2026-01-15', 'amount': '100', 'paid': '40'}])
    result = get(client)
    assert result['summary']['recorded_receipts'] == '140.00'
    assert result['summary']['outstanding_balance'] == '260.00'
    related = [row for row in result['payments'] if row.get('superseded_by') == ['ledger:p1']]
    assert len(related) == 3
    assert all(not row['included_in_cash_flow'] for row in related)
    assert len([row for row in result['receivables'] if 'estimates_invoices:inv1' in row['source_ids']]) == 1


def test_linked_invoice_summary_without_ledger_is_not_added_to_order_summary(client):
    write(client.paths['orders'], [{'id': 'o', 'date': '2026-03-01', 'total': '100', 'payment_received': '60', 'payment_date': '2026-03-03'}])
    write(client.paths['estimates_invoices'], [{'id': 'i', 'document_type': 'Invoice', 'document_number': 'INV-A', 'source_order_id': 'o', 'date': '2026-03-02', 'total': '100', 'paid': '60', 'payment_date': '2026-03-03'}])
    write(client.paths['receivables'], [{'id': 'r', 'invoice_number': 'INV-A', 'invoice_date': '2026-03-02', 'amount': '100', 'paid': '60', 'payment_date': '2026-03-03'}])
    result = get(client)
    assert result['summary']['gross_order_sales'] == '100.00'
    assert result['summary']['recorded_receipts'] == '60.00'
    assert result['summary']['outstanding_balance'] == '40.00'
    assert sum(row['included_in_cash_flow'] for row in result['payments']) == 1


def test_status_only_paid_or_delivered_cannot_create_dated_receipts(client):
    write(client.paths['orders'], [
        {'id': 'paid', 'date': '2026-01-01', 'total': '100', 'status': 'Paid', 'created_at': '2026-01-05'},
        {'id': 'delivered', 'date': '2026-01-02', 'total': '200', 'status': 'Delivered'},
    ])
    result = get(client)
    assert result['summary']['gross_order_sales'] == '300.00'
    assert result['summary']['recorded_receipts'] == '0.00'
    assert result['summary']['undated_paid_summary'] == '0.00'
    assert result['summary']['undated_paid_summary_count'] == 1
    row = result['undated_paid_summaries'][0]
    assert row['amount'] is None and row['date'] == ''
    assert 'paid_status_only' in row['issue_codes']
    assert result['summary']['partial'] is True
    assert all(row['balance'] is None for row in result['receivables'])


def test_duplicate_standalone_receivable_numbers_do_not_double_balances_or_receipts(client):
    write(client.paths['receivables'], [
        {'id': identifier, 'invoice_number': 'INV-DUP', 'invoice_date': '2026-01-01',
         'amount': '100', 'paid': '20', 'payment_date': '2026-01-02'}
        for identifier in ('one', 'two')
    ])
    result = get(client)
    assert result['summary']['outstanding_balance'] == '0.00'
    assert result['summary']['recorded_receipts'] == '0.00'
    assert all(row['balance'] is None for row in result['receivables'])
    assert all('conflict' in row['issue_codes'] for row in result['payments'])
    assert result['summary']['partial'] is True


def test_ambiguous_invoice_order_number_cannot_add_a_second_obligation(client):
    write(client.paths['orders'], [
        {'id': 'a', 'date': '2026-01-01', 'ref': 'SAME', 'total': '100', 'paid': '0'},
        {'id': 'b', 'date': '2026-01-01', 'ref': 'SAME', 'total': '200', 'paid': '0'},
    ])
    write(client.paths['estimates_invoices'], [
        {'id': 'i', 'document_type': 'Invoice', 'order_number': 'SAME', 'date': '2026-01-01',
         'total': '100', 'paid': '20', 'payment_date': '2026-01-02'}
    ])
    result = get(client)
    assert result['summary']['gross_order_sales'] == '300.00'
    assert result['summary']['outstanding_balance'] == '300.00'
    assert result['summary']['recorded_receipts'] == '0.00'
    invoice = next(row for row in result['receivables'] if row['source_record_id'] == 'i')
    assert invoice['balance'] is None and not invoice['included_in_balance']
    assert 'ambiguous_reference' in invoice['issue_codes']


@pytest.mark.parametrize('date_alias', ['paid_date', 'date_paid', 'received_date', 'refund_date', 'refunded_date'])
def test_duplicate_order_conflicting_date_aliases_never_choose_arbitrary_cash_month(client, date_alias):
    first = {'id': 'o', 'date': '2026-01-01', 'total': '100', 'payment_received': '100',
             'payment_date': '2026-01-02', 'refund_amount': '20', date_alias: '2026-01-03'}
    second = dict(first, **{date_alias: '2026-02-03'})
    if date_alias in ('paid_date', 'date_paid', 'received_date'):
        first.pop('payment_date')
        second.pop('payment_date')
    outputs = []
    for copies in ([first, second], [second, first]):
        write(client.paths['orders'], copies)
        result = get(client, period='month', month='2026-01')
        assert result['orders'][0]['conflict'] is True
        assert result['summary']['recorded_receipts'] == '0.00'
        assert result['summary']['recorded_customer_refunds'] == '0.00'
        assert len(result['orders'][0]['source_copies']) == 2
        outputs.append({key: value for key, value in result['summary'].items() if key != 'review_count'})
    assert outputs[0] == outputs[1]


def test_payment_with_contradictory_explicit_order_and_invoice_links_is_flagged(client):
    write(client.paths['orders'], [
        {'id': identifier, 'date': '2026-01-01', 'total': '100', 'paid': '0'} for identifier in ('a', 'b')
    ])
    write(client.paths['estimates_invoices'], [
        {'id': 'ib', 'document_type': 'Invoice', 'source_order_id': 'b', 'date': '2026-01-01', 'total': '100', 'paid': '0'}
    ])
    write(client.paths['payments'], [
        {'id': 'p', 'direction': 'received', 'date': '2026-01-02', 'amount': '25',
         'source_order_id': 'a', 'source_invoice_id': 'ib'}
    ])
    result = get(client)
    assert result['summary']['recorded_receipts'] == '0.00'
    assert result['summary']['outstanding_balance'] == '200.00'
    assert result['payments'][0]['source_invoice_id'] == 'ib'
    assert 'ambiguous_reference' in result['payments'][0]['issue_codes']


def test_multiple_invoice_summaries_with_partial_ledger_coverage_are_disclosed(client):
    write(client.paths['orders'], [{'id': 'o', 'date': '2026-01-01', 'total': '200'}])
    write(client.paths['estimates_invoices'], [
        {'id': identifier, 'document_type': 'Invoice', 'source_order_id': 'o', 'document_number': identifier,
         'date': '2026-01-01', 'total': '100', 'paid': '100', 'payment_date': '2026-01-02'}
        for identifier in ('ia', 'ib')
    ])
    write(client.paths['payments'], [
        {'id': 'p', 'direction': 'received', 'date': '2026-01-02', 'amount': '100', 'reference_id': 'ia'}
    ])
    result = get(client)
    assert result['summary']['recorded_receipts'] == '100.00'
    suppressed = [row for row in result['payments'] if row['source_collection'] == 'estimates_invoices']
    assert len(suppressed) == 2 and all('summary_disagrees' in row['issue_codes'] for row in suppressed)
    assert result['summary']['partial'] is True
    copies = result['receivables'][0]['source_copies']
    assert any(row['source_financial_fields'].get('paid') == '100' for row in copies)


def test_ledger_legacy_expense_id_still_links_after_migration(client):
    historical = {'id': 'old', 'date': '2026-01-01', 'amount': '25'}
    write(client.paths['legacy'], {'orders': [], 'expenses': [historical], 'purchases': []})
    write(client.paths['expenses'], [{**historical, 'id': 'new', 'legacy_saddleback_key': 'expenses:old', 'legacy_saddleback_id': 'old'}])
    write(client.paths['payments'], [
        {'id': 'p', 'date': '2026-01-02', 'direction': 'sent', 'amount': '25', 'source_expense_id': 'old'}
    ])
    result = get(client)
    assert result['summary']['net_expenses'] == '25.00'
    assert result['summary']['recorded_cash_outflows'] == '25.00'
    assert result['summary']['net_recorded_cash_flow'] == '-25.00'
    assert len(result['expenses']) == 1
    assert result['expenses'][0]['linked_payment_ids'] == ['ledger:p']
    assert not result['expenses'][0]['included_in_cash_flow']
    assert 'unmatched_reference' not in result['payments'][0]['issue_codes']
    # The historical row itself also proves its old ID when the migration copy
    # has the collection-qualified key but omits the redundant legacy-ID field.
    write(client.paths['expenses'], [{**historical, 'id': 'new', 'legacy_saddleback_key': 'expenses:old'}])
    assert get(client)['summary']['recorded_cash_outflows'] == '25.00'


def test_same_legacy_id_in_expense_and_purchase_collections_is_not_guessed(client):
    write(client.paths['legacy'], {'orders': [],
        'expenses': [{'id': 'old', 'date': '2026-01-01', 'amount': '25'}],
        'purchases': [{'id': 'old', 'date': '2026-01-01', 'amount': '10'}]})
    write(client.paths['payments'], [
        {'id': 'p', 'date': '2026-01-02', 'direction': 'sent', 'amount': '25', 'source_expense_id': 'old'}
    ])
    result = get(client)
    assert len(result['expenses']) == 2
    assert result['summary']['net_expenses'] == '35.00'
    assert result['summary']['recorded_cash_outflows'] == '35.00'
    assert 'ambiguous_reference' in result['payments'][0]['issue_codes']
    assert not result['payments'][0]['included_in_cash_flow']


@pytest.mark.parametrize('direction,kind,expected_outstanding,expected_credit', [
    ('received', '', '0.00', '1199999900.00'),
    ('sent', 'customer refund', '1200000100.00', '0.00'),
])
def test_computed_balances_above_single_source_amount_limit_remain_exact(client, direction, kind, expected_outstanding, expected_credit):
    write(client.paths['orders'], [{'id': 'o', 'date': '2026-01-01', 'total': '100', 'paid': '0'}])
    write(client.paths['payments'], [
        {'id': identifier, 'date': '2026-01-02', 'amount': '600000000.00', 'direction': direction,
         'kind': kind, 'source_order_id': 'o'} for identifier in ('p1', 'p2')
    ])
    result = get(client)
    assert result['summary']['outstanding_balance'] == expected_outstanding
    assert result['summary']['recorded_credit_balance'] == expected_credit
    assert result['receivables'][0]['balance'] is not None
    assert result['summary']['recorded_receipts' if direction == 'received' else 'recorded_customer_refunds'] == '1200000000.00'


def test_undated_history_flag_matches_exactly_the_known_included_subtotal(client):
    write(client.paths['orders'], [
        {'id': 'known', 'date': '2026-01-01', 'total': '100', 'paid': '10'},
        {'id': 'conflict', 'date': '2026-01-01', 'total': '100', 'paid': '100'},
        {'id': 'conflict', 'date': '2026-01-01', 'total': '100', 'paid': '90'},
        {'id': 'status', 'date': '2026-01-01', 'total': '100', 'status': 'Paid'},
    ])
    result = get(client)
    assert result['summary']['undated_paid_summary'] == '10.00'
    assert result['summary']['undated_paid_summary_count'] == 3
    included = [row for row in result['undated_paid_summaries'] if row['included_in_undated_summary']]
    assert len(included) == 1 and included[0]['source_record_id'] == 'known'
    excluded = [row for row in result['undated_paid_summaries'] if not row['included_in_undated_summary']]
    assert len(excluded) == 2
    assert all(not row['included_in_cash_flow'] for row in result['undated_paid_summaries'])


@pytest.mark.parametrize('receipt_date_field', ['payment_date', 'paid_date', 'date_paid', 'received_date'])
def test_undated_refund_never_inherits_an_order_or_receipt_date(client, receipt_date_field):
    source = {'id': 'o', 'date': '2026-01-01', 'total': '100', 'payment_received': '100',
              receipt_date_field: '2026-01-02', 'refund_amount': '20'}
    write(client.paths['orders'], [source])
    result = get(client, period='month', month='2026-01')
    assert result['summary']['recorded_receipts'] == '100.00'
    assert result['summary']['recorded_customer_refunds'] == '0.00'
    assert result['summary']['net_recorded_cash_flow'] == '100.00'
    assert result['summary']['net_order_sales'] == '80.00'
    row = next(row for row in result['payments'] if row['kind'] == 'customer_refund')
    assert row['date'] == '' and row['original_date'] == ''
    assert not row['included_in_cash_flow'] and 'undated' in row['issue_codes']
    source['refunded_date'] = '2026-02-03'
    write(client.paths['orders'], [source])
    february = get(client, period='month', month='2026-02')
    assert february['summary']['recorded_receipts'] == '0.00'
    assert february['summary']['recorded_customer_refunds'] == '20.00'
    assert february['summary']['net_recorded_cash_flow'] == '-20.00'
    row = next(row for row in february['payments'] if row['kind'] == 'customer_refund')
    assert row['date_field'] == 'refunded_date'
    source['refund_date'] = 'malformed'
    write(client.paths['orders'], [source])
    malformed = get(client)
    row = next(row for row in malformed['payments'] if row['kind'] == 'customer_refund')
    assert row['original_date'] == 'malformed' and row['date'] == ''
    assert malformed['summary']['recorded_customer_refunds'] == '0.00'


@pytest.mark.parametrize('bad', [None, '', 'NaN', 'Infinity', True, '1.001', 'not money'])
def test_invalid_money_is_preserved_as_unknown_and_never_silently_zeroed(client, bad):
    write(client.paths['orders'], [{'id': 'bad', 'date': '2026-01-01', 'total': bad}, {'id': 'good', 'date': '2026-01-01', 'total': '2.10', 'paid': '0'}])
    write(client.paths['payments'], [{'id': 'bad-p', 'date': '2026-01-01', 'direction': 'received', 'amount': bad, 'reference_id': 'bad'}])
    result = get(client)
    assert result['summary']['gross_order_sales'] == '2.10'
    assert result['summary']['recorded_receipts'] == '0.00'
    assert next(row for row in result['orders'] if row['record_id'] == 'bad')['total'] is None
    assert result['payments'][0]['amount'] is None
    assert result['summary']['partial'] is True


def test_missing_dates_have_explicit_all_time_history_but_no_guessed_cash_date(client):
    write(client.paths['orders'], [{'id': 'o', 'total': '20', 'payment_received': '10', 'order_date': 'wrong', 'created_at': '2026-01-03'}])
    write(client.paths['expenses'], [{'id': 'e', 'amount': '3', 'date': '', 'created_at': '2026-01-03'}])
    write(client.paths['payments'], [{'id': 'p', 'amount': '5', 'direction': 'received', 'reference_id': 'unallocated', 'created_at': '2026-01-03'}])
    monthly = get(client, period='month', month='2026-01')
    all_time = get(client)
    assert monthly['summary']['gross_order_sales'] == '0.00'
    assert monthly['summary']['net_expenses'] == '0.00'
    assert all_time['summary']['gross_order_sales'] == '20.00'
    assert all_time['summary']['net_expenses'] == '3.00'
    assert all_time['summary']['net_recorded_cash_flow'] == '0.00'
    assert all_time['summary']['recorded_receipts'] == '0.00'
    assert all_time['summary']['undated_paid_summary'] == '10.00'


def test_explicit_legacy_id_alone_and_shared_ids_deduplicate_without_name_matching(client):
    historical = {'id': 'old', 'date': '2026-01-01', 'total': '10', 'paid': '0'}
    write(client.paths['legacy'], {'orders': [historical], 'expenses': [], 'purchases': []})
    write(client.paths['orders'], [{**historical, 'id': 'copy', 'legacy_saddleback_id': 'old'}])
    assert get(client)['summary']['gross_order_sales'] == '10.00'
    write(client.paths['orders'], [historical])
    assert get(client)['summary']['gross_order_sales'] == '10.00'
    write(client.paths['orders'], [{**historical, 'id': 'unrelated'}])
    assert get(client)['summary']['gross_order_sales'] == '20.00'


def test_competing_current_and_ambiguous_no_id_legacy_copies_are_flagged(client):
    write(client.paths['orders'], [
        {'id': 'a', 'legacy_saddleback_key': 'orders:x', 'date': '2026-01-01', 'total': '10'},
        {'id': 'b', 'legacy_saddleback_key': 'orders:x', 'date': '2026-01-01', 'total': '11'},
    ])
    no_id = {'date': '2026-01-02', 'total': '5', 'customer': 'Same'}
    write(client.paths['legacy'], {'orders': [no_id, copy.deepcopy(no_id)], 'expenses': [], 'purchases': []})
    result = get(client)
    assert result['summary']['gross_order_sales'] == '0.00'
    assert len(result['orders']) == 2
    assert all(row['conflict'] and row['total'] is None and len(row['source_copies']) == 2 for row in result['orders'])


def test_source_estimate_and_unique_numbers_link_but_customer_names_never_do(client):
    write(client.paths['orders'], [
        {'id': 'a', 'date': '2026-01-01', 'ref': 'ORDER-A', 'customer': 'Same', 'total': '100', 'source_estimate_id': 'est'},
        {'id': 'b', 'date': '2026-01-01', 'ref': 'ORDER-B', 'customer': 'Same', 'total': '100'},
    ])
    write(client.paths['estimates_invoices'], [
        {'id': 'est', 'document_type': 'Estimate', 'date': '2026-01-01', 'total': '100'},
        {'id': 'ia', 'document_type': 'Invoice', 'source_estimate_id': 'est', 'document_number': 'INV-A', 'date': '2026-01-02', 'total': '100', 'paid': '10'},
    ])
    write(client.paths['payments'], [
        {'id': 'p1', 'direction': 'received', 'date': '2026-01-03', 'amount': '10', 'reference_id': 'INV-A', 'party': 'Same'},
        {'id': 'p2', 'direction': 'received', 'date': '2026-01-03', 'amount': '7', 'reference_id': 'NO-MATCH', 'party': 'Same'},
    ])
    result = get(client)
    assert result['summary']['gross_order_sales'] == '200.00'
    assert result['summary']['recorded_receipts'] == '17.00'
    a = next(row for row in result['receivables'] if row['record_id'] == 'a')
    b = next(row for row in result['receivables'] if row['record_id'] == 'b')
    assert a['balance'] == '90.00' and b['balance'] is None
    p2 = next(row for row in result['payments'] if row['id'] == 'ledger:p2')
    assert 'unallocated_payment' in p2['issue_codes']


def test_explicit_refund_and_negative_order_are_not_status_guesses(client):
    write(client.paths['orders'], [
        {'id': 'negative', 'date': '2026-01-01', 'total': '-12.50'},
        {'id': 'unknown-refund', 'date': '2026-01-02', 'total': '30', 'status': 'Refunded'},
        {'id': 'void', 'date': '2026-01-03', 'total': '1000', 'status': 'Voided'},
    ])
    result = get(client)
    assert result['summary']['gross_order_sales'] == '30.00'
    assert result['summary']['order_refunds'] == '12.50'
    assert result['summary']['net_order_sales'] is None
    assert result['summary']['recorded_customer_refunds'] == '0.00'
    assert result['summary']['cancelled_order_count'] == 1


def test_payment_id_duplicates_conflicts_and_summary_disagreement_preserve_evidence(client):
    write(client.paths['orders'], [{'id': 'o', 'ref': 'O', 'date': '2026-01-01', 'total': '100', 'payment_received': '100', 'payment_date': '2026-01-02'}])
    payment = {'id': 'p', 'direction': 'received', 'date': '2026-01-02', 'amount': '60', 'reference_id': 'O'}
    write(client.paths['payments'], [payment, dict(payment)])
    result = get(client)
    assert result['summary']['recorded_receipts'] == '60.00'
    assert 'summary_disagrees' in next(row for row in result['payments'] if row['id'].startswith('paid:'))['issue_codes']
    write(client.paths['payments'], [payment, {**payment, 'amount': '61'}])
    conflicted = get(client)
    assert conflicted['summary']['recorded_receipts'] == '0.00'
    ledger = next(row for row in conflicted['payments'] if row['id'] == 'ledger:p')
    assert ledger['amount'] is None and len(ledger['source_copies']) == 2


def test_outgoing_payment_is_not_customer_refund_merely_because_number_matches(client):
    write(client.paths['orders'], [{'id': 'o', 'ref': 'COMMON', 'date': '2026-01-01', 'total': '100', 'paid': '0'}])
    write(client.paths['payments'], [{'id': 'p', 'direction': 'sent', 'date': '2026-01-02', 'amount': '20', 'reference_id': 'COMMON'}])
    result = get(client)
    assert result['summary']['recorded_customer_refunds'] == '0.00'
    assert result['summary']['recorded_cash_outflows'] == '20.00'
    assert result['summary']['outstanding_balance'] == '100.00'


def test_expense_cash_link_across_months_and_hidden_order_costs_do_not_duplicate(client):
    write(client.paths['orders'], [{'id': 'o', 'date': '2026-01-01', 'total': '100', 'paid': '0', 'shipping_cost': '40', 'cost_of_goods': '50', 'sales_tax_remitted': '10', 'marketplace_fees': '5'}])
    write(client.paths['expenses'], [{'id': 'e', 'date': '2026-01-05', 'amount': '25', 'category': 'Materials'}])
    write(client.paths['payments'], [{'id': 'p', 'direction': 'sent', 'date': '2026-02-01', 'amount': '25', 'reference_id': 'B', 'source_expense_id': 'e'}])
    january = get(client, period='month', month='2026-01')
    february = get(client, period='month', month='2026-02')
    assert january['summary']['net_expenses'] == '25.00'
    assert january['summary']['recorded_cash_outflows'] == '0.00'
    assert february['summary']['net_expenses'] == '0.00'
    assert february['summary']['recorded_cash_outflows'] == '25.00'
    assert not any('unmatched_reference' in row['issue_codes'] for row in february['payments'])


@pytest.mark.parametrize('key,bad', [('orders', '{'), ('estimates_invoices', '{}'), ('receivables', 'null'), ('payments', '{'), ('expenses', '{}'), ('legacy', '{"orders":{}}')])
def test_malformed_sources_fail_safely_without_overwriting(client, key, bad):
    client.paths[key].write_text(bad)
    before = snapshot(client.root)
    response = client.get('/sdc/accounting/overview', params={'period': 'all'})
    assert response.status_code == 409
    assert snapshot(client.root) == before


@pytest.mark.parametrize('role', ['anonymous', 'office', 'lead', 'tech', 'admin'])
def test_existing_office_admin_and_selected_workspace_guard(client, role):
    before = snapshot(client.root)
    response = client.get('/sdc/accounting/overview', headers={'x-role': role})
    assert response.status_code == (401 if role == 'anonymous' else 403)
    assert snapshot(client.root) == before


def test_other_workspace_data_is_not_read_and_pds_pin_guard_stays_intact(client):
    write(client.root / 'business_workspaces/pds/orders.json', '{malformed but out of scope}')
    write(client.root / 'accounting_ledger/pds/payments.json', [{'id': 'pds-secret', 'amount': '999999'}])
    result = get(client)
    assert result['summary']['gross_order_sales'] == '0.00'
    assert 'pds-secret' not in json.dumps(result)
    client.get('/__select__', params={'platform': 'pds'})
    assert client.get('/sdc/accounting/overview').status_code == 403
    assert client.get('/accounting-ledger/pds/payments').status_code == 403


@pytest.mark.parametrize('params', [{'period': 'month', 'month': '2026-13'}, {'period': 'year', 'year': 'bad'}, {'period': 'custom'}, {'period': 'custom', 'from_date': '2026-02-02', 'to_date': '2026-01-01'}])
def test_invalid_periods_are_rejected(client, params):
    before = snapshot(client.root)
    assert client.get('/sdc/accounting/overview', params=params).status_code == 422
    assert snapshot(client.root) == before


def test_empty_stores_have_known_zero_totals_and_reads_do_not_create_missing_paths(client):
    for path in client.paths.values():
        path.unlink()
    before = snapshot(client.root)
    result = get(client)
    assert result['summary']['gross_order_sales'] == '0.00'
    assert result['summary']['recorded_receipts'] == '0.00'
    assert result['summary']['net_recorded_cash_flow'] == '0.00'
    assert result['summary']['partial'] is False
    assert result['orders'] == result['payments'] == result['expenses'] == result['receivables'] == []
    assert snapshot(client.root) == before
