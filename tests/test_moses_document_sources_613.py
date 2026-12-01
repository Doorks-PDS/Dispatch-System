"""Source-grounded draft preparation, without a model, live data or side effects."""
import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.services import moses_pds_document_sources_613 as sources


def request(tmp_path, *, role='office_admin', platform='pds', signed_in=True):
    job = {'id': 'job-613', 'job_number': '1126-613', 'customer': 'Example Customer',
           'address': '123 Example St', 'status': 'Scheduled', 'completion_forms': []}
    catalog = {'items': [
        {'id': 'ar-8600', 'manufacturer': 'Adams Rite', 'part_number': '8600-36-628',
         'description': '8600 concealed vertical rod exit device, 36 inch, clear anodized',
         'price': '631.00', 'supplier_rate': '315.00', 'list_price_reference': '700.00',
         'price_source_date': '2026-11-01', 'price_kind': 'customer_price'},
        {'id': 'ar-8600-alt', 'manufacturer': 'Adams Rite', 'part_number': '8600-48-313',
         'description': '8600 exit device, 48 inch, dark bronze', 'price': ''},
        {'id': 'archived', 'manufacturer': 'Adams Rite', 'part_number': '8600-OLD',
         'description': 'Archived variant', 'price': 10, 'catalog_archived': True},
        {'id': 'misc', 'part_number': 'MISC', 'description': 'Fasteners, lubricant, shims, etc.',
         'item_type': 'service', 'price': '', 'supplier_rate': '', 'list_price_reference': '99.00'}]}
    (tmp_path / 'parts_catalog.json').write_text(json.dumps(catalog))
    (tmp_path / 'pricing.json').write_text(json.dumps({
        'trip': 190, 'fuel': 20, 'labor': 190, 'crew_labor': 250,
        'tax': 7.75, 'default_terms': 'Net 30'}))
    state = SimpleNamespace(data_dir=tmp_path,
        calendar_store=SimpleNamespace(get_job=lambda identifier: copy.deepcopy(job) if identifier == job['id'] else None),
        documents_store=SimpleNamespace(list_documents=lambda **kwargs: []))
    return SimpleNamespace(state=SimpleNamespace(auth_user={'id': 'office'} if signed_in else None, auth_role=role,
        moses_user_inputs=['Use 8600-36-628 quantity 1; single technician labor 2 hours; 1 trip; 1 fuel surcharge; freight $0; tax 8.75%.']),
        session={'active_platform': platform}, app=SimpleNamespace(state=state)), job


def complete_details(**updates):
    details = {'scope': 'Furnish and install an Adams Rite 8600 exit device at the main entrance.',
               'opening': 'Main entrance', 'parts': [{'part_id': 'ar-8600', 'quantity': 1}],
               'labor_type': 'single', 'labor_hours': 2, 'trip_quantity': 1,
               'fuel_quantity': 1, 'freight_amount': 0, 'tax_rate': 8.75}
    details.update(updates)
    return details


def file_snapshot(root):
    return {str(path.relative_to(root)): path.read_bytes() for path in root.rglob('*') if path.is_file()}


def test_catalog_discovery_preserves_variants_and_price_meanings(tmp_path):
    req, _ = request(tmp_path)
    before = file_snapshot(tmp_path)
    result = sources.search_parts(req, 'Adams Ray 8600')
    assert result['total_matches'] == 2
    assert {part['id'] for part in result['matches']} == {'ar-8600', 'ar-8600-alt'}
    exact = next(part for part in result['matches'] if part['id'] == 'ar-8600')
    assert (exact['customer_price'], exact['supplier_cost'], exact['list_price_reference']) == (631, 315, 700)
    assert result['read_only'] and 'does not confirm' in result['note']
    assert file_snapshot(tmp_path) == before
    assert sources.search_parts(req, '860036628')['matches'][0]['id'] == 'ar-8600'


def test_search_is_bounded_and_duplicates_are_not_selectable(tmp_path):
    req, _ = request(tmp_path)
    rows = [{'id': f'part-{i}', 'part_number': f'8600-{i}', 'manufacturer': 'Adams Rite'} for i in range(30)]
    rows += [{'id': 'duplicate', 'part_number': '8600-D'}] * 2
    (tmp_path / 'parts_catalog.json').write_text(json.dumps({'items': rows}))
    result = sources.search_parts(req, '8600')
    assert result['total_matches'] == 30 and result['truncated']
    assert len(result['matches']) == 20
    with pytest.raises(HTTPException) as exc:
        sources.resolve_catalog_part(req, 'duplicate')
    assert exc.value.status_code == 409


def test_missing_catalog_is_read_only_and_legacy_id_stable(tmp_path):
    req, _ = request(tmp_path)
    (tmp_path / 'parts_catalog.json').unlink()
    before = file_snapshot(tmp_path)
    assert sources.search_parts(req, '8600')['matches'] == []
    assert file_snapshot(tmp_path) == before
    row = {'manufacturer': 'Adams Rite', 'part_number': '8600', 'price': 500}
    identity = sources.catalog_identity(row)
    row['price'] = 600
    assert identity == sources.catalog_identity(row)


def test_direct_estimate_scope_uses_catalog_and_configured_prices_without_quote_form(tmp_path):
    req, job = request(tmp_path)
    before = file_snapshot(tmp_path)
    result = sources.build_document(req, job, 'estimate', complete_details())
    assert not result['missing_fields']
    editor = result['editor']
    assert editor['reference'] == 'Job #1126-613' and editor['number'] == ''
    assert 'Furnish and install an Adams Rite 8600' in editor['work']
    assert 'Proposal Includes' in editor['work']
    rates = {line['code']: line['rate'] for line in editor['items']}
    assert rates == {'8600-36-628': 631, 'TRIP': 190, 'FUEL': 20, 'LABOR': 190}
    assert editor['tax_rate'] == 8.75 and editor['terms'] == 'Net 30'
    assert result['sources']['scope_source'] == 'user_request'
    assert result['official_document_created'] is False and result['email_sent'] is False
    assert file_snapshot(tmp_path) == before


def test_unknown_costs_and_quantities_are_not_zero_or_list_price(tmp_path):
    req, job = request(tmp_path)
    result = sources.build_document(req, job, 'estimate', {
        'scope': 'Install the requested exit device.', 'parts': [{'part_id': 'misc'}]})
    misc = result['editor']['items'][0]
    assert misc['rate'] is None and misc['qty'] is None and misc['taxable'] is False
    assert 'Customer price for MISC' in result['missing_fields']
    assert result['editor']['tax_rate'] is None
    labor = next(line for line in result['editor']['items'] if line['code'] == 'LABOR')
    assert labor['rate'] is None and labor['qty'] is None
    assert 'Labor setup: single technician or crew' in result['missing_fields']


def test_labor_recommendations_ask_instead_of_pricing_a_guess(tmp_path):
    req, job = request(tmp_path)
    hardware = sources.build_document(req, job, 'estimate', {'scope':
        'Furnish and install an Adams Rite 8600 exit device on the main entrance storefront door.'})
    assert next(row for row in hardware['recommendations'] if row['field'] == 'labor_type')['suggested_value'] == 'single'
    door = sources.build_document(req, job, 'estimate', {'scope': 'Furnish and install a new door frame and door leaf.'})
    recommendation = next(row for row in door['recommendations'] if row['field'] == 'labor_type')
    assert recommendation['suggested_value'] == 'crew' and recommendation['requires_confirmation']
    freight = next(row for row in door['recommendations'] if row['field'] == 'freight_amount')
    assert freight['suggested_value'] is None and 'freight quote' in freight['reason']
    req.state.moses_user_inputs.append('Use crew labor for this job.')
    confirmed = sources.build_document(req, job, 'estimate', complete_details(labor_type='crew'))
    assert not confirmed['recommendations']
    assert next(line for line in confirmed['editor']['items'] if line['code'] == 'LABOR')['rate'] == 250


def test_invoice_uses_completed_work_not_proposals_and_has_no_reference(tmp_path):
    req, job = request(tmp_path)
    job['status'] = 'To Be Invoiced'
    job['completion_forms'] = [{'id': 'completed-1', 'technician_name': 'Jason Brewster',
        'door_location': 'Main entrance',
        'tech_notes': 'Jason Brewster replaced the exit device. Tested the latch and verified the door closed.',
        'recommendations': 'Replace the access-control panel next.', 'ready_to_quote': True}]
    result = sources.build_document(req, job, 'invoice', complete_details())
    assert 'reference' not in result['editor']
    work = result['editor']['work']
    assert 'Replaced the exit device' in work and 'Jason Brewster' not in work
    assert 'access-control panel' not in work and 'Furnish and install' not in work
    assert not result['missing_fields']
    assert result['sources']['forms'][0]['index'] == 0


def test_invoice_does_not_assume_job_completed_from_recommendation(tmp_path):
    req, job = request(tmp_path)
    job['status'] = 'Completed'
    job['completion_forms'] = [{'recommendations': 'Install a new exit device', 'ready_to_quote': True}]
    result = sources.build_document(req, job, 'invoice', complete_details())
    assert any('Completed-work notes' in value for value in result['missing_fields'])
    assert 'No completed-work description was recorded' in result['editor']['work']
    completed = 'Replaced the damaged exit device. The door could not latch due to frame damage.'
    req.state.moses_user_inputs.append(completed)
    explicit = sources.build_document(req, job, 'invoice', complete_details(completed_work=completed))
    assert not any('Completed-work notes' in value for value in explicit['missing_fields'])
    assert 'could not latch' in explicit['editor']['work']
    assert explicit['sources']['completed_work_source'] == 'user_report'


def test_exact_completion_selection_and_existing_invoice_review(tmp_path):
    req, job = request(tmp_path)
    job['completion_forms'] = [{'tech_notes': 'Replaced the closer.'}, {'tech_notes': 'Lubricated the hinges.'}]
    job['invoice_number'] = 'JS00613'
    result = sources.build_document(req, job, 'invoice', complete_details(source_form_indices=[1]))
    assert 'Lubricated' in result['editor']['work'] and 'Replaced' not in result['editor']['work']
    assert any('JS00613' in field for field in result['missing_fields'])
    assert result['sources']['forms'][0]['index'] == 1


@pytest.mark.parametrize('updates', [
    {'parts': [{'part_id': 'ar-8600', 'quantity': -1}]},
    {'parts': [{'part_id': 'ar-8600', 'quantity': 1, 'rate': 1}]},
    {'parts': [{'part_id': 'ar-8600'}, {'part_id': 'ar-8600'}]},
    {'labor_hours': True}, {'labor_type': 'guess'}, {'tax_rate': 'NaN'},
    {'freight_amount': '10.111'}, {'source_form_indices': [False]}, {'unknown_field': 'value'}])
def test_invalid_details_fail_without_writes(tmp_path, updates):
    req, job = request(tmp_path)
    before = file_snapshot(tmp_path)
    with pytest.raises(HTTPException):
        sources.build_document(req, job, 'estimate', complete_details(**updates))
    assert file_snapshot(tmp_path) == before


@pytest.mark.parametrize('role,platform,signed_in,code', [
    ('tech', 'pds', True, 403), ('office_admin', 'sdc', True, 403),
    ('office_admin', 'pds', False, 401)])
def test_role_and_workspace_boundaries(tmp_path, role, platform, signed_in, code):
    req, job = request(tmp_path, role=role, platform=platform, signed_in=signed_in)
    before = file_snapshot(tmp_path)
    with pytest.raises(HTTPException) as exc:
        sources.search_parts(req, '8600')
    assert exc.value.status_code == code
    with pytest.raises(HTTPException) as exc:
        sources.build_document(req, job, 'estimate', complete_details())
    assert exc.value.status_code == code
    assert file_snapshot(tmp_path) == before


def test_corrupt_catalog_is_not_erased_and_unknown_part_is_not_created(tmp_path):
    req, job = request(tmp_path)
    before = file_snapshot(tmp_path)
    with pytest.raises(HTTPException) as exc:
        sources.build_document(req, job, 'estimate', complete_details(parts=[{'part_id': 'invented', 'quantity': 1}]))
    assert exc.value.status_code == 409 and file_snapshot(tmp_path) == before
    (tmp_path / 'parts_catalog.json').write_text('{broken')
    with pytest.raises(HTTPException) as exc:
        sources.search_parts(req, '8600')
    assert exc.value.status_code == 503
    assert (tmp_path / 'parts_catalog.json').read_text() == '{broken'


def test_fresh_job_identity_used_and_source_changes_change_hash(tmp_path):
    req, job = request(tmp_path)
    stale = copy.deepcopy(job)
    first = sources.build_document(req, stale, 'estimate', complete_details())
    job['address'] = '456 Corrected St'
    second = sources.build_document(req, stale, 'estimate', complete_details())
    assert second['editor']['address'] == '456 Corrected St'
    assert second['sources']['job_hash'] != first['sources']['job_hash']
    with pytest.raises(HTTPException) as exc:
        sources.build_document(req, {'id': 'missing'}, 'estimate', complete_details())
    assert exc.value.status_code == 404
    with pytest.raises(HTTPException):
        sources.build_document(req, job, 'invoice', complete_details(reference='Lead #123'))


def test_absent_pricing_stays_unpriced_and_no_defaults_are_seeded(tmp_path):
    req, job = request(tmp_path)
    (tmp_path / 'pricing.json').unlink()
    result = sources.build_document(req, job, 'estimate', complete_details())
    assert next(line for line in result['editor']['items'] if line['code'] == 'LABOR')['rate'] is None
    assert 'Configured labor rate' in result['missing_fields']
    assert not (tmp_path / 'pricing.json').exists()


def test_model_invented_quantities_staffing_freight_and_completion_stay_unconfirmed(tmp_path):
    req, job = request(tmp_path)
    req.state.moses_user_inputs = ['Prepare an estimate for an Adams Rite 8600 exit device on this job.']
    result = sources.build_document(req, job, 'estimate', complete_details(freight_amount=75))
    assert all(line['qty'] is None for line in result['editor']['items'] if line['code'] != 'FREIGHT')
    assert result['editor']['tax_rate'] is None
    assert next(line for line in result['editor']['items'] if line['code'] == 'FREIGHT')['rate'] is None
    assert any('Confirm exact part' in field for field in result['missing_fields'])
    assert 'Labor setup: single technician or crew' in result['missing_fields']
    invoice = sources.build_document(req, job, 'invoice', complete_details(
        completed_work='Replaced the exit device and tested successful operation.'))
    assert 'Replaced the exit device' not in invoice['editor']['work']
    assert any('Completed-work notes' in field for field in invoice['missing_fields'])


def test_explicit_manual_form_inputs_are_allowed_and_invoice_index_changes_fingerprint(tmp_path):
    req, job = request(tmp_path)
    req.state.moses_user_inputs = []
    details = complete_details(completed_work='Replaced the damaged exit device.')
    req.state.moses_document_human_details = details.copy()
    first = sources.build_document(req, job, 'invoice', details)
    assert not first['missing_fields']
    assert 'Replaced the damaged exit device' in first['editor']['work']
    req.app.state.documents_store.list_documents = lambda **kwargs: [
        {'job_id': job['id'], 'type': 'invoice', 'number': 'JSNEW'}]
    second = sources.build_document(req, job, 'invoice', details)
    assert first['sources']['invoice_index_hash'] != second['sources']['invoice_index_hash']
    assert any('saved invoice' in field for field in second['missing_fields'])


def test_invoice_uses_full_report_so_model_cannot_drop_failure_tail(tmp_path):
    req, job = request(tmp_path)
    req.state.moses_user_inputs = ['Replaced the closer. The door could not latch due to frame damage.']
    result = sources.build_document(req, job, 'invoice', {'completed_work': 'Replaced the closer.'})
    assert 'could not latch' in result['editor']['work']


def test_ambiguous_question_is_not_confirmed_labor_or_freight(tmp_path):
    req, job = request(tmp_path)
    req.state.moses_user_inputs = ['Should we use crew labor for 2 hours and freight $75?']
    result = sources.build_document(req, job, 'estimate', complete_details(labor_type='crew', freight_amount=75))
    assert 'Labor setup: single technician or crew' in result['missing_fields']
    assert next(line for line in result['editor']['items'] if line['code'] == 'FREIGHT')['rate'] is None
