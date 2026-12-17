"""A private research report can guide copy without becoming its audience."""
import pytest

from app.services import atlas_campaign_research as research, atlas_campaigns as desk
from app.services import office_email_writing as writing


@pytest.fixture
def report(tmp_path, monkeypatch):
    rows = [dict(company=f'Example {n}', fit='Runs field crews', email='', source=f'https://demo{n}.test')
            for n in range(8)]
    rows.append(dict(company='West Coast Demo, LLC', fit='Field service. Contact sales@example.test',
                     email='sales@example.test', source='https://example.test'))
    monkeypatch.setattr(research, 'search', lambda *_: rows)
    monkeypatch.setattr(desk, 'provider', lambda *a, **kw: pytest.fail('Delivery is separate from research.'))
    return research.run(tmp_path, research.save_brief(tmp_path, 'Independent door shops', 'Manual'))['id']


@pytest.mark.parametrize('text', [
    'Tell WEST COAST DEMO that parts arrived.',
    'Write sales@example.test after the visit.',
    'Visit WWW.EXAMPLE.TEST for parts.',
    'The completion notes trigger a purchase order.',
    'Repair ' * 84,
])
def test_demo_preserves_door_workflow_without_passing_unsafe_or_truncated_text(tmp_path, report, monkeypatch, text):
    def generate(workspace, instructions, facts, fields):
        assert 'sales@example.test' not in str(facts)
        return dict(walkthrough=text, question='What needs a return visit?')
    monkeypatch.setattr(writing, 'generate', generate)
    demo = desk.company_demo(tmp_path, report, 8, '')
    assert demo['offer'] == 'Door service software'
    assert not demo['generated'] and 'two visits' in demo['walkthrough']
    assert not desk.summary(tmp_path)['drafts']


@pytest.mark.parametrize('field,output', [
    ('subject', 'West Coast Demo uses this workflow'),
    ('body', 'Follow up at sales@example.test.'),
    ('subject', 'Visit HTTPS://example.test'),
])
def test_compose_checks_all_companies_even_beyond_model_sample(tmp_path, report, monkeypatch, field, output):
    def generate(workspace, instructions, facts, fields):
        assert len(facts['market_examples']) == 8
        return {**dict(subject='Dispatch', body='Show an example.'), field: output}
    monkeypatch.setattr(writing, 'generate', generate)
    copy = desk.compose(tmp_path, 'Door service software', report_id=report)
    assert not copy['generated'] and output not in str(copy)


def test_generic_field_operator_is_not_automatically_a_door_company(tmp_path, monkeypatch):
    monkeypatch.setattr(research, 'search', lambda *_: [
        dict(company='Example', fit='Crane operators', email='', source='https://example.test')])
    monkeypatch.setattr(writing, 'generate', lambda *_: None)
    report = research.run(tmp_path, research.save_brief(tmp_path, 'Local field contractors', 'Manual'))
    assert desk.company_demo(tmp_path, report['id'], 0, '')['offer'] == 'Business integrations'
