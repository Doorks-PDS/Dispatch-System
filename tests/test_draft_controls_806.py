"""Exercise admin proposals, old saves and isolated, unsent replies in both workspaces."""
from types import SimpleNamespace as NS

from fastapi import HTTPException, Response
from pydantic import ValidationError
import pytest

from app.routers import platform_layout as api
from app.services import office_preferences as prefs, workspace_editor_chat as chat, workspace_revisions
from app.services import pds_dispatch_reply as dispatch, sdc_inquiry_review as atlas
from test_office_preferences_805 import office
from test_office_review_773 import inquiry
from test_pds_reply_drafts_801 import receive, save
from test_pds_conversation_615 import ctx


def ask(req, message, last=''):
    return chat.handle(req, NS(message=message, history=[dict(role='assistant', content=last)]))


def apply(req, platform, revision=0, **values):
    return api.preference_edit(platform, req, api.PreferenceEdit(revision=revision, values=values))


@pytest.mark.parametrize("message,query", [
    ("Find settings for email greeting", "email greeting"),
    ("Where do I change my billing settings?", "billing"),
    ("How can I change the accounting settings?", "accounting"),
    ("Search settings for greeting", "greeting"),
])
def test_settings_index(office, message, query):
    req, p = office
    action, = ask(req, message)['navigation']
    assert action == dict(target='settings_search', query=query, label='Find a setting')
    assert api.preference_read(p, req, Response())['revision'] == 0
    req.state.auth_role = 'office'
    assert ask(req, message) is None


@pytest.mark.parametrize('message,key,value', [
    ('Set the draft greeting to Hello', 'greeting', 'Hello'),
    ('Change our reply closing to Thanks', 'closing', 'Thanks'),
    ('Use “Thank you” as our sign-off', 'closing', 'Thank you'),
    ('Set request wording to Can you', 'request_phrase', 'Can you'),
    ('Ask the customer for availability first', 'ask_availability', True),
])
def test_preview_and_history(office, message, key, value):
    req, p = office
    proposed = ask(req, message)['navigation'][0]['proposal']
    assert proposed['values'][key] == value
    assert api.preference_read(p, req, Response())['values'] == prefs.DEFAULTS
    api.preference_edit(p, req, api.PreferenceEdit(**proposed))
    result = ask(req, 'Undo draft settings')['navigation'][0]['proposal']
    assert result == dict(revision=1, restore=0)
    assert api.preference_read(p, req, Response())['values'][key] == value
    assert api.preference_restore(p, req, api.Restore(**result))['values'] == prefs.DEFAULTS
    with pytest.raises(HTTPException) as conflict:
        api.preference_restore(p, req, api.Restore(**result))
    assert conflict.value.status_code == 409


def test_context_and_scope(office):
    req, platform = office
    first = ask(req, 'Set greeting to Hi')
    action = ask(req, 'Actually make that Hello', first['answer'])['navigation'][0]
    assert action['proposal']['values']['greeting'] == 'Hello'
    assert ask(req, 'Make that Hello') is None
    combo = ask(req, 'Set greeting to Hello, closing to Thanks and request wording to Can you')
    values = combo['navigation'][0]['proposal']['values']
    assert (values['greeting'], values['closing'], values['request_phrase']) == ('Hello', 'Thanks', 'Can you')
    assert ask(req, 'Set greeting to Hi and greeting to Hello') is None
    assert ask(req, 'Set greeting to Hello and send an invoice') is None
    assert ask(req, 'The customer wants to use Hello as their greeting') is None
    assert ask(req, 'Change the greeting to hello@example.test') is None
    other = 'pds' if platform == 'sdc' else 'sdc'
    assert not prefs.propose(req, other, 'Set greeting to Hi', [])
    with pytest.raises(HTTPException) as denied:
        apply(req, other, closing='Thanks')
    assert denied.value.status_code == 403
    req.session['active_platform'] = other
    assert ask(req, 'Actually make that Hello', first['answer']) is None
    req.state.auth_user = None
    assert ask(req, 'Set greeting to Hey') is None
    with pytest.raises(HTTPException):
        apply(req, other, greeting='Hey')


def test_older_editor_preserves_wording_and_migrates_history(office):
    req, p = office
    old = dict(lead_days=5, prefers_mornings=False, adapt_style=False)
    workspace_revisions.store(req, prefs.SECTION, 0, old, prefs.DEFAULTS)
    assert api.preference_version(p, req, 1)['data'] == dict(prefs.DEFAULTS, **old)
    apply(req, p, 1, greeting='Hi', request_phrase='Can you')
    saved = apply(req, p, 2, **old)
    assert saved['values']['greeting'] == 'Hi'
    assert saved['values']['request_phrase'] == 'Can you'
    assert prefs.draft_wording(req, p, 'Hello Jay,\n\nCould you confirm the address?') == 'Hi Jay,\n\nCan you confirm the address?'
    restored = api.preference_restore(p, req, api.Restore(revision=3, restore=1))
    assert restored['values'] == dict(prefs.DEFAULTS, **old)


@pytest.mark.parametrize('option', [
    dict(greeting='<invalid>'), dict(closing='Booked for Friday'), dict(request_phrase='Confirm payment'),
    dict(ask_availability='true'), dict(auto_reply=True), dict(auto_schedule=True),
])
def test_options_are_closed(option):
    with pytest.raises(ValidationError):
        api.PreferenceEdit(revision=0, values=option)


def test_customer_specific_constraints_win(office):
    req, p = office
    apply(req, p, greeting='Hey', closing='Thanks', request_phrase='Can you', ask_availability=True)
    if p == 'sdc':
        def question(message):
            return atlas.preview(req, inquiry('Re: Visit update', message))['body']
        assert question('Can we schedule a visit?').startswith('Hey,\n\n')
        assert question('Can we schedule a visit?').endswith('Thanks,\nSaddleback Design Co.')
        assert 'Can you share a couple of days' in question('Can we schedule a visit?')
    else:
        def question(message):
            return dispatch.service_reply(req, dict(scope=message))
        assert 'quickest' in question('Emergency. Cannot secure the entrance.')
        assert 'share a couple of days' in question('Please fix the door latch.')
    requested = question('Can we schedule for Monday afternoon?')
    assert 'Monday afternoon' in requested and 'share a couple' not in requested


def test_moses_saved_draft_has_only_one_signature(ctx):
    req, _ = ctx
    apply(req, 'pds', greeting='Hello', closing='Thanks', request_phrase='Can you', ask_availability=True)
    row = receive(req, 'Re: Schedule a visit', 'Could we reschedule?')
    draft = save(req, row)['body']
    assert draft.startswith('Hello,\n\n')
    assert 'Can you share a couple of days' in draft
    assert draft.count('Thanks,\n') == 1 and draft.count('Priority Door Systems') == 1
