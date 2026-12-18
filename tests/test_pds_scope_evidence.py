"""Fictional multi-technician reports through the real description generators."""
from copy import deepcopy

import pytest

from app.routers import documents
from test_pds_invoice_description_603 import http_client


PARTS = ('closer', 'guide roller', 'hinge', 'pivot', 'seal', 'lockset',
         'sensor', 'operator', 'strike', 'sweep')
COUNTS = ('one', 'two', 'three', 'four')


def reports(part, count, technicians):
    counts = [COUNTS[count-1], f'{count}x', f'({count}x)', f'{count} ×']
    for i in range(technicians):
        item = f"{counts[(count+i) % len(counts)]} {part}{'s' if count > 1 else ''}"
        yield dict(id=f'form-{i}', door_location='West entry', technician_name=f'Crew {i}',
                   tech_notes=f'Installed {item}. Tested the door.',
                   recommendations=('Recommend replacing ', 'Replace ', 'I recommend replacing ',
                                    'We recommend replacing ')[i]+item+'.')


@pytest.mark.parametrize('part', PARTS)
@pytest.mark.parametrize('count', (1, 2, 3, 4))
@pytest.mark.parametrize('technicians', (1, 2, 3, 4))
@pytest.mark.parametrize('kind', ('estimate', 'invoice'))
def test_corroborated_actions_appear_once_per_opening(kind, technicians, count, part):
    data = dict(doc_type=kind, completion_forms=list(reports(part, count, technicians)))
    before = deepcopy(data)
    text = documents.generate_description_from_data(data).lower()
    assert data == before
    assert text.count(part) == 1 and 'west entry' in text
    if kind == 'invoice':
        assert 'installed' in text and 'replace' not in text and text.count('tested') == 1
    else:
        assert 'proposing to replace' in text and 'installed' not in text and 'tested' not in text


@pytest.mark.parametrize('part', PARTS)
@pytest.mark.parametrize('count', (1, 2, 3, 4))
@pytest.mark.parametrize('technicians', (2, 3, 4))
def test_discrepancy_not_resolved_by_majority_vote(part, count, technicians):
    forms = list(reports(part, count, technicians))
    other = (count % 4) + 1
    forms[-1]['recommendations'] = f'Replace {other} {part}s. Test the latch.'
    review = []
    text = documents.generate_description_from_data(dict(completion_forms=forms), office_review=review)
    assert 'test the latch' in text and part not in text and 'quantity' not in text
    assert len(review) == 1 and 'West entry' in review[0] and 'quantity' in review[0]
    assert str(count) in review[0] and str(other) in review[0]


@pytest.mark.parametrize('part', PARTS)
@pytest.mark.parametrize('count', (1, 2, 3, 4))
def test_identically_named_distinct_openings_do_not_conflict(count, part):
    forms = list(reports(part, count, 2))
    forms[0]['door_id'] = 'A-1'
    forms[1].update(door_id='B-2', recommendations=f'Replace five {part}s.')
    review = []
    text = documents.generate_description_from_data(dict(completion_forms=forms), office_review=review)
    assert not review and text.count(part) == 2 and 'A-1' in text and 'B-2' in text


@pytest.mark.parametrize('conflict,reason', [
    ('Adjust the closer.', 'repair or replacement'),
    ('Replace 2x CX-100 closers.', 'quantity'),
    ('Replace one CX-200 closer.', 'model'),
    ('Do not replace the closer.', 'restriction'),
    ('We wouldn’t recommend replacing the closer.', 'restriction'),
])
def test_unresolved_selection_not_sent_to_model_or_priced(http_client, monkeypatch, conflict, reason):
    from app.services import pds_document_brief
    monkeypatch.setattr(documents, 'call_openai_text', lambda *_: pytest.fail('model must not resolve field conflicts'))
    monkeypatch.setattr(pds_document_brief, 'proposed_lines', lambda *_: {'parts': [{'qty': 1}], 'labor': {'hours': 2}})
    forms = [dict(id='1', door_location='Lobby', recommendations='Replace one CX-100 closer.'),
             dict(id='2', door_location='Lobby', recommendations=conflict),
             dict(id='3', door_location='West', recommendations='Replace the lock.')]
    http_client.job['completion_forms'] = forms
    response = http_client.post('/documents/auto-description', json={
        'job_id': 'job-1', 'doc_type': 'estimate', 'completion_forms': [{'id': '1'}, {'id': '2'}],
        'include_suggested_lines': True})
    assert response.status_code == 200
    body = response.json()
    assert not body['description'] and not body['ai_used']
    assert 'Lobby' in body['office_review'][0] and reason in body['office_review'][0]
    assert not body['proposed_lines']['parts'] and not body['proposed_lines']['labor']


@pytest.mark.parametrize('source', ('tech_notes', 'recommendations'))
def test_same_report_pronoun_and_job_context(source):
    forms = [{source: 'The hinge was bent.'}, {source: 'The latch was damaged.'},
             {source: 'The sensor was broken.'},
             {source: 'Found the door closer was leaking. Recommend replacing it.'}]
    text = documents.generate_description_from_data(dict(
        job_description='Sensor fails at reception. Private callback 555-0100.', completion_forms=forms))
    assert 'replace the door closer' in text and 'sensor was broken' in text
    assert 'hinge' not in text and 'latch' not in text and '555' not in text


def test_conditional_actions_handing_dimensions_and_trip_boundaries_survive():
    forms = [
        dict(door_location='Dock', recommendations='Replace the left closer. Inspect the 2 x 4 frame.',
             form_date='2026-03-10', tech_notes='Installed two hinges.'),
        dict(door_location='Dock', recommendations='Adjust the right closer. Replace the motor only if testing fails.',
             form_date='2026-03-11', tech_notes='Installed (2x) hinges.')]
    review = []
    text = documents.generate_description_from_data(dict(completion_forms=forms), office_review=review)
    assert not review and all(s in text for s in ('left closer', 'right closer', '2 x 4', 'only if testing fails'))
    invoice = documents.generate_description_from_data(dict(doc_type='invoice', completion_forms=forms))
    assert invoice.count('hinges') == 2 and 'motor' not in invoice


@pytest.mark.parametrize('extra,conflict', [
    ({}, True),
    ({'door_location': 'South'}, False),
    ({'form_date': '2026-03-11'}, False),
    ({'tech_notes': 'Tested two hinges.'}, False),
])
def test_invoice_quantity_warning_stays_private_and_visit_specific(http_client, monkeypatch, extra, conflict):
    monkeypatch.delenv('OPENAI_API_KEY', raising=False)
    form = dict(door_location='West', form_date='2026-03-10', tech_notes='Installed one hinge.')
    second = dict(form, tech_notes='Installed two hinges.')
    second.update(extra)
    response = http_client.post('/documents/auto-description', json={
        'doc_type': 'invoice', 'completion_forms': [form, second]})
    result = response.json()
    assert 'quantity' not in result['description'] and 'hinge' in result['description']
    assert bool(result['office_review']) == conflict
    if conflict:
        assert 'West' in result['office_review'][0] and 'quantity (1 or 2)' in result['office_review'][0]


def test_missing_installation_is_not_opposition_and_distinct_counts_can_be_compatible():
    forms = [dict(tech_notes='We did not replace the closer. Recommend replacing one closer.'),
             dict(recommendations='Test both doors. Test two closers.')]
    review = []
    draft = documents.generate_description_from_data(dict(completion_forms=forms), office_review=review)
    assert not review and 'replace one closer' in draft and 'Test two closers' in draft


def test_one_technician_may_specify_adjustment_after_replacement():
    forms = [dict(recommendations='Replace a closer. Adjust the closer.'),
             dict(tech_notes='I recommend replacing the closer.')]
    review = []
    result = documents.generate_description_from_data(dict(completion_forms=forms), office_review=review)
    assert not review and result.lower().count('replace') == 1 and 'Adjust the closer.' in result
