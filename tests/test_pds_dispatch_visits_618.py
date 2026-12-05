from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.routers import pds_scheduling as api
from app.services.calendar_store import CalendarStore
from app.services.pds_visit_slot import primary_visit
from app.services.pds_crew_reminders import itineraries
from test_pds_office_workflows_617 import setup


@pytest.fixture
def records(tmp_path, monkeypatch):
    monkeypatch.setenv('DOORKS_DATA_DIR',str(tmp_path))
    req,_,_=setup(tmp_path)
    store=req.app.state.calendar_store=CalendarStore(tmp_path)
    job=store.create_job({'customer':'Visit test','date':'2026-12-01'})
    return req, store, job


def save(req, job, key, **fields):
    return api.save_visit(job['id'],key,api.VisitChange(**fields),req)['job']


def test_visits_move_independently_across_month_with_different_staff(records):
    req,store,j=records
    j=save(req,j,'primary',expected=primary_visit(j),date='2026-12-01',employee_ids=['Drew'],order=1)
    assert j['status']=='Scheduled'
    store.update_job(j['id'],{'status':'Complete/Quote'})
    ident=uuid4().hex
    def create():
        return save(req,j,ident,date='2027-01-04',employee_ids=['Jason'],order=2)
    with ThreadPoolExecutor(2) as pool:
        results=[f.result() for f in [pool.submit(create),pool.submit(create)]]
    j=results[-1]
    assert len(j['schedule_visits'])==1 and j['status']=='Complete/Quote'
    assert len(store.query_jobs())==1
    assert not store.query_jobs(date='2027-01-04')
    assert [r['visit_id'] for r in store.query_jobs(date_from='2027-01-01',date_to='2027-01-31',include_visits=True)]==[ident]
    week=api.office_week(req,'2027-01-04')['jobs']
    assert [(v['id'],v['assigned_names'],v['visit_label']) for v in week]==[(j['id'],['Jason'],'Second job')]
    assert list(itineraries(req,'2026-12-01'))==['Drew'] and list(itineraries(req,'2027-01-04'))==['Jason']
    old=j['schedule_visits'][0]
    j=save(req,j,ident,date='2027-01-05',expected=old)
    assert j['date']=='2026-12-01' and not itineraries(req,'2027-01-04')
    assert j['schedule_visits'][0]['employee_ids']==['Jason']
    with pytest.raises(HTTPException,match='visit changed'):save(req,j,ident,date='2027-01-06',expected=old)
    with pytest.raises(HTTPException,match='already has a visit'):save(req,j,'primary',expected=primary_visit(j),date='2027-01-05')
    # Moving from Job Flow with only a job date also refreshes the published date.
    j=store.update_job(j['id'],{'date':'2026-12-03'})
    assert j['scheduled_date']=='2026-12-03' and list(itineraries(req,'2026-12-03'))==['Drew']
    req.state.auth_role='tech'
    req.state.auth_user={'id':'Jason','name':'Jason'}
    assert api.my_jobs(req,'2026-12-03')['count']==0
    assert api.my_jobs(req,'2027-01-05')['jobs'][0]['visit_id']==ident
    with pytest.raises(HTTPException) as err:save(req,j,ident,date='2027-01-06',expected=old)
    assert err.value.status_code==403


def test_calendar_only_save_no_crew_or_time_and_concurrent_visits(records):
    req,store,j=records
    j=save(req,j,'primary',expected=primary_visit(j),date='2026-12-02')
    assert j['status']=='Scheduled' and not j['assigned_employee_ids']
    def add(day):
        return save(req,j,uuid4().hex,date=day,employee_ids=['Drew','Jason'])
    with ThreadPoolExecutor(2) as pool:list(pool.map(add,['2026-12-03','2026-12-04']))
    assert len(store.get_job(j['id'])['schedule_visits'])==2
    assert len(store.query_jobs(include_visits=True))==3
    assert list(sorted(itineraries(req,'2026-12-04')))==['Drew','Jason']


def test_ticket_history_resolves_old_id_and_records_who_saved_a_visit(records):
    from app.services.job_history import display_jobs
    req, store, _ = records
    creator, old_editor, new_editor, missing = [uuid4().hex for _ in range(4)]
    accounts = [
        {'id': creator, 'name': 'Original Creator'},
        {'id': old_editor, 'name': 'Earlier Dispatcher', 'active': False},
        {'id': new_editor, 'name': 'Current Dispatcher'},
    ]
    req.app.state.users_store = SimpleNamespace(list_users=lambda: accounts)
    req.state.auth_user = accounts[-1]
    job = store.create_job({'date':'2026-12-01','created_by':creator,'last_modified_by':old_editor})
    displayed = display_jobs(req, [job])[0]
    assert (displayed['created_by_name'], displayed['last_modified_by_name']) == ('Original Creator', 'Earlier Dispatcher')
    assert store.get_job(job['id'])['last_modified_by_name'] == ''
    assert store.get_job(job['id'])['last_modified_at'] == job['last_modified_at']
    saved = save(req, job, 'primary', expected=primary_visit(job), date='2026-12-02')
    assert (saved['created_by_name'], saved['last_modified_by_name']) == ('Original Creator', 'Current Dispatcher')
    assert store.get_job(job['id'])['last_modified_by'] == new_editor
    assert store.get_job(job['id'])['created_at'] == job['created_at']
    accounts[-1]['name'] = 'Renamed Dispatcher'
    assert display_jobs(req, [store.get_job(job['id'])])[0]['last_modified_by_name'] == 'Current Dispatcher'
    store.update_job(job['id'], {'last_modified_by':missing})
    assert display_jobs(req, [store.get_job(job['id'])])[0]['last_modified_by_name'] == 'Name unavailable'
    req.app.state.employees_store = SimpleNamespace(list=lambda: [{'id':'profile','login_user_id':missing,'name':'Archived Employee'}])
    assert display_jobs(req, [store.get_job(job['id'])])[0]['last_modified_by_name'] == 'Archived Employee'
