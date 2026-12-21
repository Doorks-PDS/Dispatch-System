"""Real draft and PDF paths with synthetic field paperwork. No mail, model, or QB sends."""
import re

import pytest
from pypdf import PdfReader

from app.services import moses_pds_document_sources_613 as sources, pds_moses_batch as board
from app.services.documents_store import DocumentsStore
from app.services.pds_document_brief import proposed_lines
from app.services.pds_field_narrative import proposed_labor, return_labor
from app.services.pds_invoice_description import invoice_description
from test_moses_document_sources_613 import request, complete_details
from test_pds_billing_board_725 import invoice
from test_pds_conversation_615 import ctx


def visits():
    first = dict(form_kind='completion', form_date='2026-12-16', visit_id='am',
                 time_in='8:00 AM', time_out='9:30 AM', technician_name='Alex Sample',
                 door_location='East entry', tech_notes='Inspected the closer. Could not repair the closer.',
                 status_update='In Progress')
    last = dict(first, visit_id='pm', time_in='1:00 PM', time_out='3:30 PM',
                technician_name='Pat Sample', status_update='Complete',
                tech_notes='Replaced the closer and verified the door latches.')
    return first, last


def render(store, kind, editor):
    doc = store.create_pdf(kind, editor)
    return [p.extract_text() for p in PdfReader(store.dir/doc['filename']).pages]


def test_same_day_return_crew_then_single_visit_survive_editor_and_pdf(invoice):
    req, job = invoice
    first, last = visits()
    coworker = dict(first, technician_name='Jordan Example')
    forms = [last, first, coworker]
    editor, issues = board.build(req, dict(job, completion_forms=forms, status='Complete'), 'invoice')
    assert not any('Confirm completion' in check for check in issues)
    labor = [i for i in editor['items'] if i['kind']=='labor']
    assert [(i['code'], i['qty']) for i in labor] == [('CREW', 1.5), ('LABOR', 2.5)]
    for index, item in enumerate(labor, 1):
        assert f'Trip {index} · 2026-12-16' in item['description']
    text = '\n'.join(render(req.app.state.documents_store, 'invoice', editor))
    assert text.index('Trip 1') < text.index('Could not repair') < text.index('Trip 2') < text.index('replaced')
    assert text.count('Could not repair') == text.count('JOB COMPLETE') == 1
    assert all(name not in text for name in ('Alex Sample','Pat Sample','Jordan Example'))


def test_chat_selected_scope_orders_visits_and_preserves_open_issues(tmp_path):
    req, job = request(tmp_path)
    first, last = visits()
    last.update(form_date='2026-12-19', work_completed='Still will not latch.')
    job.update(status='Complete', completion_forms=[last, dict(first, tech_notes='Repaired the dock gate.'), first])
    packet = sources.build_document(req, job, 'invoice', complete_details(source_form_indices=[0,2]))
    text = packet['editor']['work']
    assert text.index('2026-12-16') < text.index('Could not repair') < text.index('2026-12-19')
    assert 'dock gate' not in text and 'JOB COMPLETE' not in text
    assert any('Confirm completion' in issue for issue in packet['missing_fields'])


def test_different_opening_or_uncertain_report_cannot_clear_an_earlier_hold():
    first, last = visits()
    for later in (dict(last, door_location='West exit', form_date='2026-12-19'),
                  dict(last, time_in='8:45 AM'), dict(last, visit_id=first['visit_id'])):
        checks = []
        text, _ = invoice_description(dict(completion_forms=[first, later], status='Complete'), office_review=checks)
        assert 'JOB COMPLETE' not in text and checks


@pytest.mark.parametrize('unresolved', [
    'Still won’t latch.', 'Must come back tomorrow.', 'Work not yet complete.',
    'Unable to repair the closer.', 'Waiting for customer approval.',
    'Door does not lock.', 'Lower pivot still seized.', 'Waiting on replacement parts.',
    'Could not replace the arm.', 'Will not return until approved.', 'Door still needs repairs.',
])
def test_conflict_in_secondary_work_field_blocks_complete(unresolved):
    last = dict(visits()[1], work_completed=unresolved)
    checks = []
    text, _ = invoice_description(dict(completion_forms=[last], status='Complete'), office_review=checks)
    assert 'JOB COMPLETE' not in text and any('Confirm completion' in item for item in checks)


def test_different_legacy_ids_cannot_clear_an_earlier_hold_at_the_same_location():
    first, last = visits()
    forms = [dict(first, opening_id='right'), dict(last, opening_id='left')]
    text, _ = invoice_description(dict(completion_forms=forms,status='Complete'))
    assert 'JOB COMPLETE' not in text


def test_initial_diagnosis_can_be_resolved_only_by_verifying_the_same_function():
    for function, resolved in [('latches',True),('opens',False)]:
        report = dict(visits()[1], tech_notes=f'Door does not latch. Adjusted the closer. Verified the door now {function}.')
        text, _ = invoice_description(dict(completion_forms=[report],status='Complete'))
        assert ('JOB COMPLETE' in text) == resolved


def test_empty_return_never_implies_completed_work():
    first, last = visits()
    checks = []
    last.update(tech_notes='Waiting on parts. Need to return.')
    text, _ = invoice_description(dict(completion_forms=[last,first], status='Complete'), office_review=checks)
    assert 'JOB COMPLETE' not in text and any('Check the field report' in item for item in checks)
    last.update(tech_notes='Replaced the closer. No further work needed. No need to return.')
    assert 'JOB COMPLETE' in invoice_description(dict(completion_forms=[last,first], status='Complete'))[0]


def test_linked_estimate_and_deposit_cannot_override_incomplete_work(invoice, monkeypatch):
    req, job = invoice
    state = req.app.state
    state.calendar_store.add_completion_form(job['id'], dict(visits()[1], door_type='Storefront', time_in='13:00', time_out='15:30', tech_notes='Adjusted the strike. Still will not latch.'))
    line = dict(description='Door service', qty=3, rate=78, kind='labor', taxable=False)
    doc = state.documents_store.create_pdf('estimate', dict(job_id=job['id'], job_number=job['job_number'],
        customer=job['customer'], work='Proposal Includes - Repair east entry', terms='Net 30', tax_rate=7.75, items=[line]))
    monkeypatch.setattr(board.documents, 'remaining_lines', lambda *_: dict(items=[line], deposit_number='JS11997'))
    row = next(r for r in board.rows(req) if r['kind']=='invoice' and r['job_id']==job['id'])
    packet = board.prepare(req, 'invoice', job['id'], row['revision'], doc['number'])
    text = packet['editor']['work']
    assert 'JS11997' in text and doc['number'] in text and 'Still will not latch' in text
    assert 'JOB COMPLETE' not in text and any('Confirm completion' in issue for issue in packet['issues'])
    assert not next(r for r in board.rows(req) if r['kind']=='invoice')['email_ready']


def test_chat_estimate_preserves_two_openings_and_queries_mismatched_counts(tmp_path):
    req, job = request(tmp_path)
    east = dict(ready_to_quote=True, door_location='East entry', recommendations='Replace two hinges.',
                tech_notes='Internal note: replace the entire operator.')
    west = dict(east, door_location='West exit', recommendations='Replace three hinges.')
    job.update(completion_forms=[east, west, dict(west, ready_to_quote=False, recommendations='Replace the lock.')])
    packet = sources.build_document(req, job, 'estimate', complete_details(scope=''))
    text = packet['editor']['work'].lower().partition('\n\n')[2]
    assert text.index('east entry') < text.index('two hinges') < text.index('west exit') < text.index('three hinges')
    assert 'operator' not in text and 'lock' not in text
    west.update(door_location=east['door_location'])
    packet = sources.build_document(req, job, 'estimate', complete_details(scope=''))
    assert 'hinges' not in packet['editor']['work'] and any('quantity' in issue for issue in packet['missing_fields'])


@pytest.mark.parametrize('stated', [
    '1 hour 30 minutes, 2 techs', 'one hour and thirty minutes for two technicians',
    '2 techs for 1h 30m', 'an hour and a half with 2 guys', '90 min crew',
])
def test_mixed_duration_survives_dictation_and_board(invoice, stated):
    req, job = invoice
    proposal = dict(form_kind='recommendation', recommendations='Adjust the closer.',
                    time_required=return_labor('Worked 3 hours yesterday. Allow '+stated+'.'))
    forms = [proposal, dict(proposal, time_required='1.5 hours crew')]
    assert proposed_lines(req, forms)['labor'] == dict(hours=1.5, crew=True)
    editor, _ = board.build(req, dict(job, recommendation_forms=forms), 'estimate')
    assert [i['qty'] for i in editor['items'] if i['code']=='CREW'] == [1.5]


@pytest.mark.parametrize('stated', [
    '2 hours for 2 people or 1 hour crew', '1–2 hours, 2 techs', '3 hours',
    '1.5 hours with two techs and a helper', '1 hour per door, two techs',
    '1h 30m + 30m crew', '2 hours, 1 tech unless electrician is needed', '2 hours for 3 techs',
    '1 hour for the single exit', '2 hours for two techs per floor',
])
def test_never_price_a_partial_or_uncertain_allowance(stated):
    for form in (dict(time_required=stated), dict(tech_notes='Allow '+stated+'.')):
        assert proposed_labor([form])[0] is None


def test_manual_duration_suggestion_requires_staffing_before_board_can_price_it(invoice):
    req, job = invoice
    forms = [dict(form_kind='recommendation', recommendations='Adjust the closer.', time_required='1 hour')]
    suggested = proposed_lines(req, forms)
    assert suggested['labor']==dict(hours=1, crew=False) and suggested['warnings']
    editor, issues = board.build(req, dict(job, recommendation_forms=forms), 'estimate')
    assert not editor['items'] and any('Confirm proposed labor' in item for item in issues)


def test_return_plan_can_come_from_a_recommendation():
    plan, _ = proposed_labor([dict(recommendations='Adjust the closer. Allow 1 hour and forty five minutes, crew.')])
    assert plan == dict(hours=1.75, crew=True)


def test_distinct_openings_or_conflicts_cannot_collapse_into_one_labor_charge():
    a = dict(time_required='1.5 hours single tech', door_id='east')
    for other in (dict(a, door_id='west'), dict(a, time_required='90 minutes crew'), dict(a,time_required='45 min single tech')):
        plan, check = proposed_labor([a, other])
        assert check and not plan


@pytest.mark.parametrize('kind', ['invoice','estimate'])
def test_long_scope_terms_and_item_descriptions_continue_without_lost_lines_or_rebilled_rows(tmp_path, monkeypatch, kind):
    monkeypatch.setenv('DOORKS_DATA_DIR', str(tmp_path))
    store = DocumentsStore(tmp_path)
    long_text = 'Z'*305+'END'
    terms = '\n'.join(f'Term-{n:02}: payment milestone.' for n in range(72))
    desc = '\n'.join(f'Line-{n:03}: inspect hardware.' for n in range(120))
    work = 'Entry service\n\n'+long_text+'\n\nTrip 1 · 2026-12-16\nAdjusted the north entry.'
    pages = render(store, kind, dict(customer='Example Facility', work=work, terms=terms, items=[
        dict(code='SVC', description=desc, qty=3, rate=20, taxable=False)]))
    text = '\n'.join(pages)
    assert len(pages)>=4 and text.count('$20.00')==1 and sum('(continued)' in p and 'Line-' in p for p in pages)>=2
    assert re.findall('Line-([0-9]+)', text) == [f'{n:03}' for n in range(120)]
    assert re.findall('Term-([0-9]+)', text) == [f'{n:02}' for n in range(72)]
    assert long_text in ''.join(text.split())
    assert all('Trip 1' not in page or 'Adjusted the north entry.' in page for page in pages)
