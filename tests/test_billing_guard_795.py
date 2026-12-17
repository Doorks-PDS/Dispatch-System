"""Exercise customer replies without live accounts, provider requests or messages."""
import json

import pytest

from app.routers import pds_moses_center as center
from app.services import pds_estimate_replies as replies
from test_pds_conversation_615 import ctx


ESTIMATE = 'Re: Estimate RE00174'
SITE = 'Re: PO 1234 | 500 Sample Dr | Priority - rear entrance closer'


def intake(body, subject=ESTIMATE, files=()):
    data = center.Input(subject=subject, body=body, sender='buyer@example.test')
    return {**data.model_dump(), **center.classify(data, '', files)}


@pytest.mark.parametrize('separator', [
    'Sent: Monday', '-----Forwarded message-----', 'Begin forwarded message:',
    '-----Original message-----', 'On Monday the office wrote:', '> Quoted reply',
])
@pytest.mark.parametrize('explicit', [False, True])
def test_only_the_current_customer_can_supply_billing_po(separator, explicit):
    body = 'Approved RE00174.'
    if explicit:
        body += ' Please invoice against PO #12345. Please schedule this for Tuesday.'
    body += '\n' + separator + '\nPlease invoice against PO77777.\nPlease schedule this for Monday.'
    row = intake(body)
    assert row['kind'] == 'Estimate approval'
    assert row['po_number'] == replies.requested_billing_po(body) == ('PO12345' if explicit else '')
    draft = center.suggested_reply(row)
    assert 'PO77777' not in draft and 'Monday' not in draft
    if explicit:
        assert 'PO12345' in draft and 'Tuesday' in draft


@pytest.mark.parametrize('extra', [
    'Invoice against PO123 or PO456.',
    'Please invoice against PO123. Invoice against PO456.',
    'Please invoice against PO123 only if the price holds.',
    'Do not invoice against PO123.',
    'Please invoice against PO123. Wait until we confirm.',
    'Thanks,\nPlease invoice against PO123.',
])
def test_ambiguous_or_conditional_instructions_require_review(extra):
    assert intake('Approved.\n' + extra)['kind'] == 'Estimate correspondence'


@pytest.mark.parametrize('body', [
    'Can you confirm the fully executed copy is attached?',
    'The fully executed copy is attached. Please disregard.',
    'Is there a signed copy?\n-----Forwarded message-----\nThe fully executed copy is attached.',
])
def test_signed_po_is_not_assumed_from_a_question_or_an_older_message(body):
    assert intake(body, SITE, ['signed.pdf'])['kind'] == 'Purchase order correspondence'


def test_signed_copy_goes_straight_to_po_review_with_address_and_scope(ctx, monkeypatch):
    req, _ = ctx
    before = req.app.state.calendar_store.list_jobs()
    monkeypatch.setattr(center, 'read_attachment', lambda *_: ('Signed copy', ''))
    data = center.Input(subject=SITE, sender='buyer@example.test', body='The fully executed copy is attached, thanks!')
    ident = center.store(req, data, 'signed-demo', files=[('signed.pdf', b'test')], auto_route=True)
    with center.database(req) as db:
        row = json.loads(db.execute('SELECT data FROM cases WHERE id=?', (ident,)).fetchone()[0])
    assert row['kind'] == 'Customer purchase order' and row['po_number'] == '1234'
    assert not row['routing_pending'] and row['state'] == 'Review'
    assert (row['address'], row['scope']) == ('500 Sample Dr', 'rear entrance closer')
    assert row['contact'] == 'buyer@example.test'
    assert 'signed purchase order' in center.suggested_reply(row)
    assert req.app.state.calendar_store.list_jobs() == before


def test_conditional_will_call_after_a_blank_line():
    assert intake('All set for will call.\n\nHold until payment.', 'Re: PO #1234')['kind'] != 'Will-call pickup'
    assert intake('All set for will call.', 'Re: PO #1234')['kind'] == 'Will-call pickup'
