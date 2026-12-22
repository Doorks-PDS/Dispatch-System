"""A simulated delivery provider must receive only the schedule the office reviewed."""
from unittest.mock import Mock

import pytest
from fastapi import HTTPException

from app.services import pds_schedule_notifications as notifications
from test_pds_schedule_notifications import proposal, request


@pytest.fixture
def schedule(tmp_path,monkeypatch):
    req=request(tmp_path)
    store=req.app.state.calendar_store
    job=dict(store.get_job('job1'),status='Scheduled',date='2026-12-11',scheduled_time='08:00',
             address='Site A',schedule_visits=[dict(id='return1',date='2026-12-14',time='12:00')])
    store.get_job=lambda identifier:job if identifier==job['id'] else None
    monkeypatch.setenv('PDS_SCHEDULE_EMAIL_SEND_ENABLED','true')
    sender=Mock(return_value='simulated')
    monkeypatch.setattr(notifications,'ready',lambda address:None)
    monkeypatch.setattr('app.services.moses_email_transport.send_resend',sender)
    return req,job,sender


@pytest.mark.parametrize('change',[
    dict(date='2026-12-22'),dict(scheduled_time='09:00'),dict(published_visit_time='10:30'),
    dict(status='Cancelled'),dict(status='Canceled'),dict(customer='Different tenant'),
    dict(address='Site B'),dict(schedule_visits=[]),
    dict(schedule_visits=[dict(id='return1',date='2026-12-15',time='12:00')]),
])
def test_hold_stale_customer_visit(schedule,change):
    req,job,sender=schedule
    pid=proposal(req)['proposal']['id']
    job.update(change)
    with pytest.raises(HTTPException) as exc:notifications.decide(req,pid,True)
    assert exc.value.status_code==409
    sender.assert_not_called()
    assert notifications.history(req,job['id'])['items'][0]['status']=='stale'


def test_different_day_needs_fresh_review_but_staff_notes_do_not(schedule):
    req,job,sender=schedule
    original=proposal(req)['proposal']['id']
    job['date']='2026-12-22'
    fresh=proposal(req)['proposal']['id']
    assert fresh!=original
    assert proposal(req)['proposal']['id']==fresh
    with pytest.raises(HTTPException):notifications.decide(req,original,True)
    job['schedule_visits'][0]['crew_note']='Private field instructions'
    assert notifications.decide(req,fresh,True)['status']=='submitted'
    with pytest.raises(HTTPException):notifications.decide(req,fresh,True)
    sender.assert_called_once()
    assert 'Private field instructions' not in str(sender.call_args)


def test_appointment_uses_saved_visit_and_does_not_change_schedule(schedule):
    req,job,sender=schedule
    def prepare(day):
        return notifications.propose(req,'job1',job['email'],'appointment','Return visit',
                                     'Priority Door Systems: Return visit confirmed.',
                                     visit=dict(id='return1',date=day,time='12:00'))
    with pytest.raises(HTTPException) as exc:prepare('2026-12-13')
    assert exc.value.status_code==409
    assert prepare('2026-12-14')['approval_required']
    assert job['date']=='2026-12-11' and job['schedule_visits'][0]['date']=='2026-12-14'
    job['status']='Cancelled'
    with pytest.raises(HTTPException):prepare('2026-12-14')
    sender.assert_not_called()
