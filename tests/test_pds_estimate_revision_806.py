"""Line-by-line proposal interpretation, independent of model availability."""
import pytest

from app.services.pds_estimate_revision import plan, revision_request


@pytest.mark.parametrize('part', ['ADC-123', 'hinges', 'upper guide rollers', 'CX4', 'L-01'])
@pytest.mark.parametrize('quantity,n', [('2',2), ('three',3), ('five',5), ('12',12)])
@pytest.mark.parametrize('clause,operation', [
    ('add {n} {p}', 'add'), ('add {n} more {p}', 'add'), ('remove {n} {p}', 'subtract'),
    ('take off the {n} {p}', 'subtract'), ('increase the quantity of {p} by {n}', 'increase'),
    ('decrease {p} by {n}', 'subtract'), ('set {p} quantity to {n}', 'set'),
    ('increase {p} to {n}', 'set'), ('multiply {p} by {n}', 'multiply'),
    ('change {p} from one to {n}', 'set'), ('lower the {p} count to {n}', 'set'),
])
def test_quantity_intent_across_editor_and_mail(part,quantity,n,clause,operation):
    text = clause.format(n=quantity,p=part)
    for ask in (f'Revise estimate RE1200: {text}.', f'Please {text} on the quote.', f'Can you {text} on proposal #RE1200?'):
        assert revision_request(ask), ask
        parsed = plan(ask)
        assert not parsed['review'], (ask,parsed)
        op, = parsed['operations']
        assert (op['action'],op['quantity'],op['part']) == (operation,n,part)
        assert op['prior'] == (1 if 'from one' in text else None)


@pytest.mark.parametrize('bad', [
    'Add a closer and maybe remove a hinge', 'Do not change the hinge quantity to two.',
    'Add two horns or three horns', 'Remove all parts except the stopper',
    'Remove all parts. Only if the owner approves.', 'Add one H3 and double H3.',
    'Multiply the hinges by zero', 'Add 1.5 C100', 'Add 1/2 hinge', 'Remove -1 C100',
    'Increase C100 from three to two', 'Decrease C100 from 1 to 3',
    'Increase C100 by 10% and add a lock', 'Change C100 by 2', 'Multiply C100 to 4',
    'Set C100 to zero', 'Add 1000 C100', 'Double everything', 'Remove all',
    'Set labor to 2 hours and reduce labor by 30 minutes', 'Add two hours and a hinge',
    'Add two hinges and send it.', 'Approved, add two hinges.', 'Add 2 C100 and charge $80.',
    'RE1000: Add two rollers to RE2000', 'Add two rollers as needed', 'Add a hinge and leave out',
    'Add 2-3 C100', 'Remove 0 C100', 'Add C100 and reduce C100 by 2',
])
def test_unclear_or_unsafe_has_no_partial_preview(bad):
    result = plan(bad)
    assert result['review'] and not result['operations'] and result['hours'] is None
    assert not result['add'] and not result['remove'] and not result['all_parts']


def test_multiple_parts_partial_removal_and_labor_are_independent():
    request = ('Revise quote RE9900. Remove 1 C-90 and add 2 X-10 and 3 top hinges, '
               'double the rollers, and set labor to one and a half hours.')
    result = plan(request)
    assert result['reference'] == 'RE9900' and result['hours'] == 1.5
    assert [(r['action'],r['part'],r['quantity']) for r in result['operations']] == [
        ('subtract','C-90',1), ('add','X-10',2), ('add','top hinges',3), ('multiply','rollers',2)]


def test_swap_and_old_thread_do_not_confuse_source_and_destination():
    result = plan('Replace C100 with (2x) C200.\nOn Tuesday, Pat wrote:\nRemove all parts and add X100.')
    assert not result['review'] and not result['all_parts']
    assert result['remove']=='C100' and result['add']=='C200' and result['quantity']==2
    assert [op['action'] for op in result['operations']] == ['remove','add']


@pytest.mark.parametrize('text', [
    'Please create an estimate to replace the closer.', 'Please quote to replace the door.',
    'Can you provide a quote to add a closer?', 'Can I get an update on estimate RE1200?',
    'Approved.\n> Revise proposal RE300: double the rollers.', 'Approve estimate RE333.',
    'Add three hinges to the van.', 'Please send the estimate.',
])
def test_other_requests_are_not_revisions(text):
    assert not revision_request(text)


def test_mixed_approval_needs_revision_review():
    text='Re: Estimate RE903\nApproved if you remove the hinges.'
    assert revision_request(text) and plan(text)['review']


@pytest.mark.parametrize('before,after', [
    ('one hinge', '2 hinges'), ('2x LX-101 operators', '2x LX-102 operators'),
    ('two left hinges', 'two right hinges'), ('48 inches', '48 feet'),
    ('two closers and four pivots', 'four closers and two pivots'),
    ('one sensor only if needed', 'one sensor'), ('did not latch', 'did latch'),
    ('two sensors and a motor', 'two sensors'), ('1/2 inch threshold', '1/4 inch threshold'),
])
def test_protected_details_reject_unverified_changes(before, after):
    from app.services.pds_scope_evidence import protected_details
    assert protected_details(before) != protected_details(after)


def test_equivalent_counts_do_not_block_clearer_copy():
    from app.services.pds_scope_evidence import protected_details
    assert protected_details('Replaced two left hinges.') == protected_details('Technicians replaced (2x) left hinges.')


def test_model_cannot_change_quantity_in_quote(monkeypatch):
    from app.routers import documents
    data = dict(completion_forms=[dict(door_location='North', recommendations='Replace two H-101 hinges.')])
    outputs = iter(['We are proposing to replace three H-101 hinges.', 'YES'])
    monkeypatch.setattr(documents, 'call_openai_text', lambda *args:next(outputs))
    assert not documents._ai_document_description(data)


def test_invoice_never_swaps_work_between_openings_even_when_audit_would_pass(monkeypatch):
    import httpx
    import json
    from app.services.pds_invoice_wording import polished_copy
    source = {'openings':[dict(opening=opening,completed_work=['Installed '+n+' hinges.'])
                          for opening,n in [('West','two'),('East','four')]]}
    answers=iter([{'paragraphs':[dict(opening='West',work='Installed four hinges.'),
                                dict(opening='East',work='Installed two hinges.')]},
                  {'supported':True,'complete':True}])
    def fake(*args, **kwargs):
        body={'output':[{'content':[{'type':'output_text','text':json.dumps(next(answers))}]}]}
        return httpx.Response(200, request=httpx.Request('POST','https://mock.example.test'), json=body)
    monkeypatch.setattr(httpx, 'post', fake)
    monkeypatch.setenv('OPENAI_API_KEY','offline-fixture')
    result = polished_copy(source,[{'notes':'Fictional crew record for this test. '*4}], 'Original')
    assert result==('Original',False)


@pytest.mark.parametrize('text,reference', [
    ('Revise estimate #00806 and add 2 hinges', 'RE00806'),
    ('Remove a hinge from quote number 1200 and double the rollers', 'RE1200'),
    ('Update proposal EST-2200 and add a closer', 'EST-2200'),
])
def test_numbered_instructions_keep_the_estimate_reference(text,reference):
    parsed=plan(text)
    assert parsed['reference']==reference and not parsed['review']
    if text.startswith('Remove a hinge'):
        assert parsed['operations'][0]['action']=='subtract'
