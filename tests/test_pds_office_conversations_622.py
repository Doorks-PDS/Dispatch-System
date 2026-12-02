import pytest

from app.routers import doorks_assistant as chat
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


def test_missing_customer_persists_through_date_correction(dispatch):
    req, other, medical = dispatch
    req.app.state.calendar_store.update_job(medical['id'], {'date':'2026-12-03','scheduled_date':'2026-12-03','stop_order':'1'})
    c = Conversation(req)
    assert 'isn’t listed' in c.send(EMAILS[0])
    assert 'Irvine' not in c.send('yes')
    answer=c.send('Thursday instead')
    assert '0826-114' in answer and 'Thursday' in answer and 'Irvine' not in answer


def test_changed_slot_blocks_old_email_and_readdress_cancels_old_review(dispatch):
    req, other, medical = dispatch
    store=req.app.state.calendar_store
    store.update_job(medical['id'], {'stop_order':'1'})
    c=Conversation(req)
    assert 'first stop' in c.send(EMAILS[0])
    store.update_job(medical['id'], {'stop_order':'2'})
    assert 'changed' in c.send('yes')
    store.update_job(medical['id'], {'stop_order':'1'})
    assert 'first stop' in c.send(EMAILS[0])
    answer=c.send(EMAILS[0].replace('Tri-City','Missing Clinic'))
    assert 'Missing Clinic' in answer and 'confirm' not in answer and '0826-114' not in answer


def test_open_last_spoken_estimate(dispatch):
    req, _, _ = dispatch
    c=Conversation(req)
    c.send('Create a new estimate for Alexandria Properties at 10075 Barnes Canyon Road to repair the closer.')
    reply=chat.chat(c.payload('Open estimate'),req)
    assert reply['reopen_estimate'] and reply['standalone_estimate']['address']=='10075 Barnes Canyon Road'


def test_term_clarification_and_scope_revision(dispatch):
    req, _, _ = dispatch
    c=Conversation(req)
    result=c.send('Create a new estimate for Atlas at 7 Fir Lane to re-secure a clothes drawer ripped out of a wood door.')
    assert 'door closer or a drawer' in result
    assert 're-secure a door closer' in c.send('door closer').lower()
    assert '7 Fir Lane' in c.send('Change the scope to furnish and install two closers')
    card=chat.chat(c.payload('Open estimate'),req)['standalone_estimate']
    assert card=={'customer':'Atlas','address':'7 Fir Lane','scope':'furnish and install two closers'}


def test_schedule_with_crew_without_changing_stop(dispatch):
    req,_,_=dispatch
    c=Conversation(req)
    assert 'Steven Carpenter and Alfredo Lemus' in c.send('Schedule the Irvine Company job tomorrow with Steve and Alfredo.')
