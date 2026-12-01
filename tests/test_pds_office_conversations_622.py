from datetime import date

import pytest

from app.routers import doorks_assistant as chat
from app.services import moses_schedule_lookup as lookup, pds_schedule_notifications as notices
from test_pds_conversation_615 import Conversation, ctx
from test_moses_schedule_lookup_620 import dispatch


def test_estimate_preserves_whole_dictation(dispatch):
    req, _, _ = dispatch
    prompt = ("Create a new estimate for the Custer Alexandria properties. The address: "
              "10075 Barnes Canyon Road, San Diego, California, to re-secure damaged surface mounting closer.")
    result = chat.chat(Conversation(req).payload(prompt), req)
    assert result['standalone_estimate'] == {
        'customer': 'Alexandria properties', 'address': '10075 Barnes Canyon Road, San Diego, California',
        'scope': 're-secure damaged surface mounting closer'}


@pytest.mark.parametrize('crew', ['Steve in Alfredo.', 'Steve Carpenter and Alfredo Limas.',
                                  'Steve and Alfredo.', 'Steven and Alfredo are the two techs'])
def test_spoken_crew_followups(dispatch, crew):
    req, job, _ = dispatch
    c = Conversation(req)
    c.send("Schedule the Irvine Company job tomorrow as the first job.")
    preview = c.send(crew)
    assert all(s in preview for s in ['Steven Carpenter and Alfredo Lemus', '1126-67', 'First job', 'confirm']), preview
    assert not req.app.state.calendar_store.get_job(job['id']).get('assigned_employee_ids')


def test_crew_in_first_turn_and_ambiguous_first_name(dispatch):
    req, _, _ = dispatch
    prompt = "Can we schedule the Irvine company job for tomorrow, Stephen and Alfredo, their first job."
    assert 'Crew: Steven Carpenter and Alfredo Lemus' in Conversation(req).send(prompt)
    req.app.state.employees_store.list().append({'role':'tech','name':'Steven Brown','id':'sb'})
    result = Conversation(req).send(prompt)
    assert 'Steven Brown' in result and 'Steven Carpenter' in result and 'confirm' not in result


EMAILS = [
    "Can you send an email to Tri-City for tomorrow, letting them know that they're scheduled for the first job?",
    "Can you update the customer for Tri-City tomorrow and let them know that they're scheduled for the first job?",
    "Notify the contact for Tri-City tomorrow that they're on the schedule for tomorrow morning first job.",
]


@pytest.mark.parametrize('prompt', EMAILS)
def test_email_site_first_and_order_verified(dispatch, prompt):
    req, other, medical = dispatch
    store = req.app.state.calendar_store
    store.update_job(other['id'], {'stop_order':'1'})
    store.update_job(medical['id'], {'stop_order':'2'})
    result = Conversation(req).send(prompt)
    assert 'Second job' in result and 'Irvine' not in result and 'confirm' not in result, result
    store.update_job(medical['id'], {'stop_order':'1'})
    result = Conversation(req).send(prompt)
    assert '0826-114' in result and 'first stop' in result and 'confirm' in result, result
    store.update_job(medical['id'], {'date':'2026-12-03'})
    result = Conversation(req).send(prompt)
    assert 'Tri-City' in result and 'isn’t listed' in result and 'Irvine' not in result, result


def test_partial_site_with_two_visits_never_selects_order_from_body(dispatch):
    req, _, _ = dispatch
    req.app.state.calendar_store.create_job({'kind':'dispatch','customer':'Tri City Outpatient',
        'date':'2026-12-02','job_number':'1226-55','stop_order':'1','email':'site@example.test'})
    answer = Conversation(req).send(EMAILS[0])
    assert '1226-55' in answer and '0826-114' in answer and 'Irvine' not in answer
