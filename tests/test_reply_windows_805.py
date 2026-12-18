"""Offline customer follow-ups through the real reply builders. No mailbox or calendar writes."""
import re
from datetime import datetime
from itertools import product
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from app.services import (office_email_writing as writing, office_preferences as preferences,
                          pds_dispatch_reply as dispatch, pds_reply_drafts as moses, sdc_inquiry_review as atlas)
from test_office_review_773 import inquiry, orders
from test_sdc_atlas_inbox_772 import req
from test_pds_conversation_615 import ctx
from test_pds_reply_drafts_801 import receive, save


def replies(body, subject='Re: Visit update'):
    row = inquiry(subject, body)
    cue, draft = moses.contextual(dict(row, kind='Schedule inquiry'))
    other = atlas.preview(None, row)
    assert cue and cue['topic'] == 'schedule', body
    assert other['intent'] in ('Schedule request', 'Schedule change'), body
    assert not other['order_id']
    return draft, other['body']


def test_1120_current_customer_windows_each_center():
    days = 'Monday Tuesday Wednesday Thursday Friday Saturday Sunday'.split()
    windows = ['', ' morning', ' afternoon', ' evening', ' at 9:30 am']
    requests = ['Can we schedule for {}?', '{} works for us.', 'Please reschedule from {old} to {}.', 'How about {}?']
    history = ['> ', 'On Monday, Sam wrote:\n', '-----Original Message-----\n',
               'From: Office <office@example.test>\n', 'Begin forwarded message:\n',
               'On Thu, Jan 1, 2026 at 3:00 PM Office wrote:\n', ' > ', '-----Forwarded Message-----\n']
    count = 0
    for day, window, request, quote in product(days, windows, requests, history):
        old = days[(days.index(day) + 1) % len(days)]
        text = request.format(day + window, old=old) + '\n' + quote + f'We’re booked for {old} at 4:15 PM. Approval 0071.'
        for answer in replies(text):
            assert (day + window).casefold() in answer.casefold(), (text, answer)
            assert old not in answer and '4:15' not in answer and '0071' not in answer
            assert not re.search(r'booked|approved|confirmed|will be there|see you|we can come',answer,re.I)
            assert not re.findall(r'\d+',answer) or window == ' at 9:30 am'
        count += 1
    assert count == 1120


@pytest.mark.parametrize('body', ['Can we reschedule?', 'Any openings?', 'When can you come out?',
                                  'Could you put us on the calendar?', 'Can we schedule a visit?'])
def test_ask_for_an_open_window_without_committing(monkeypatch, body):
    for answer in replies(body):
        assert 'a morning a few days out' in answer and '?' in answer
        assert not re.search(r'\d|today|tomorrow|booked|confirmed', answer)
    monkeypatch.setattr(preferences, 'scheduling', lambda req, platform: {
        'lead_days': 7 if platform == 'sdc' else 4, 'prefers_mornings': platform == 'sdc'})
    pds, sdc = replies(body)
    assert 'a time about 4 days out' in pds and 'morning' not in pds
    assert 'a morning about a week out' in sdc


@pytest.mark.parametrize('body', [
    'Could you schedule for after 3 pm?', 'Can we schedule next week?', 'Can we schedule for 10/28?',
    'Can we reschedule? Afternoons only.', 'Can we reschedule? We are closed Monday.',
    'Please schedule any day except Monday.', 'Can we schedule for Monday after 2?',
    'Could you reschedule from Monday to 12/18?', 'Can we schedule before Monday?',
])
def test_never_replace_customer_constraints_with_default_or_old_slot(body):
    for answer in replies(body):
        assert 'morning' not in answer and 'Monday' not in answer


def test_competing_thread_topics_and_order_references(orders):
    for subject in ['Re: Order status SD-77', 'Re: Quote', 'Re: Delivery update']:
        row = inquiry(subject, 'Could we move our delivery from Friday to Thursday afternoon?\n'
                      '> Your shipment is here. Please confirm order SD-77.')
        draft = atlas.preview(orders, row)
        assert draft['intent'] == 'Schedule change'
        assert 'Thursday afternoon' in draft['body'] and 'Friday' not in draft['body']
        assert 'OWN-12345' not in draft['body']
    for body in ['Can you deliver to Alaska?', 'Do you have availability for oak doors?',
                 'Could you update my delivery address?', 'Do you have any door openings?',
                 'When will my shipment arrive?', 'Please cancel our appointment.',
                 'Could we use oak instead of pine?', 'Please update our terms to Net 45 instead of Net 30.']:
        draft = atlas.preview(orders, inquiry('Re: Question', body))
        assert not draft['intent'].startswith('Schedule'), (body, draft)


def test_initial_service_response_checks_ahead_and_respects_customer(ctx, monkeypatch):
    request, _ = ctx
    monkeypatch.setattr('app.routers.pds_scheduling.visit_roster', lambda _: [dict(role='tech', id='t1', name='Worker')])
    request.app.state.calendar_store = SimpleNamespace(list_jobs=lambda: [])
    request.app.state.timeoff_store = SimpleNamespace(list_items=lambda **kwargs: [])
    when = datetime(2026, 12, 11, 9, tzinfo=ZoneInfo('America/Los_Angeles'))
    assert 'morning early next week' in dispatch.service_window(request, when, lead_days=3, prefers_mornings=True)
    assert 'morning' not in dispatch.service_window(request, when, lead_days=14, prefers_mornings=False)
    assert 'Tuesday afternoon' in dispatch.service_reply(request, dict(scope='Can you come by on Tuesday afternoon?'))
    assert 'quickest' in dispatch.service_reply(request, dict(scope='Emergency, cannot secure the door.'))
    assert 'morning' not in dispatch.service_reply(request, dict(scope='Afternoons only.'))


def test_real_moses_draft_stays_local(ctx):
    request, _ = ctx
    row = receive(request, 'Re: Schedule a visit', 'Could we reschedule?\n> I can do Friday at 8 am.')
    draft = save(request, row)
    assert 'a morning a few days out' in draft['body'] and 'Friday' not in draft['body']


@pytest.mark.parametrize('risk', [
    'Would Friday afternoon work for you?', 'We’ll see you Friday morning.',
    'We can do Friday morning, right?', 'How about early Friday morning?',
    'Would Friday morning work for you? We’ll stop by.', 'How about Friday morning at noon?'])
def test_writing_cannot_change_a_tentative_window(monkeypatch, risk):
    monkeypatch.setattr(writing, 'generate', lambda *_: dict(body=risk))
    for platform in ['pds', 'sdc']:
        draft = 'Would Friday morning work for you?'
        assert writing.reply_copy(platform, inquiry('Window', 'Any openings?'), draft) == dict(body=draft, generated=False)
