"""Ticket profiles resolve local directory IDs and avoid ambiguous lookalikes."""
import copy
from types import SimpleNamespace as NS

import pytest
from fastapi import HTTPException, Response
from app.routers.crm import ticket_profile


@pytest.fixture
def site():
    accounts=[dict(id='A',company_name='Client One',private='hidden'),dict(id='B',company_name='Client Two')]
    people=[dict(id='p1',customer_id='A',name='Sam',private='hidden'),
            dict(id='p2',customer_id='B',name='Sam',company_name='Client One'),
            dict(id='p3',name='Robin',company_name=' Client ONE ')]
    job=dict(id='job1',kind='dispatch',job_number='1126-15',contact='Sam',customer='Client One',
             customer_id='A',status='Scheduled',address='First Site',internal='hidden')
    jobs=[job,dict(job,id='job2',kind='sales_lead',job_number='120021',customer_id='',contact='Robin',status='Quote'),
          dict(job,id='job3',job_number='1126-16',customer_id='B',address='Second Site')]
    state=NS(auth_role='office',auth_user={'id':'person','role':'office'})
    app=NS(state=NS(crm_store=NS(ticket_phone_directory=lambda:(accounts,people)),
                    calendar_store=NS(report_jobs=lambda:jobs)))
    return NS(state=state,session={'active_platform':'pds'},app=app),jobs,accounts,people


def load(req):
    response=Response()
    result=ticket_profile('job1',req,response)
    assert response.headers['cache-control']=='private, no-store'
    return result


def test_job_to_customer_and_person_does_not_touch_records(site):
    req,jobs,accounts,people=site
    saved=copy.deepcopy([jobs,accounts,people])
    data=load(req)
    assert data["customer"]["company_name"]=="Client One"
    assert data['active_contact']=='p1'
    assert {p["id"] for p in data["contacts"]}=={"p1","p3"}
    assert [j['id'] for j in data["jobs"]]==['job1','job2']
    assert [j['contact_id'] for j in data["jobs"]]==['p1','p3']
    assert 'hidden' not in str(data)
    assert saved==[jobs,accounts,people]


@pytest.mark.parametrize('role',["hybrid","lead","tech","admin","",None])
def test_non_office_blocked_by_either_role(site,role):
    req,*_=site
    req.state.auth_role=role
    with pytest.raises(HTTPException) as error:
        load(req)
    assert error.value.status_code==403
    req.state.auth_role='office_admin'
    req.state.auth_user['role']=role or "tech"
    with pytest.raises(HTTPException) as error:
        load(req)
    assert error.value.status_code==403


@pytest.mark.parametrize('platform',['sdc','doorks','',None])
def test_isolation(site,platform):
    req,*_=site
    req.session['active_platform']=platform
    with pytest.raises(HTTPException) as error:
        load(req)
    assert error.value.status_code==403


@pytest.mark.parametrize('edit',[dict(platform='sdc'),dict(deleted_at='2026-12-18'),dict(archived=True),
                                 dict(status='Trash'),dict(kind='task')])
def test_deleted_or_off_platform(site,edit):
    req,jobs,accounts,people=site
    jobs[1].update(edit)
    assert len(load(req)['jobs'])==1
    jobs[0].update(edit)
    with pytest.raises(HTTPException) as error:
        load(req)
    assert error.value.status_code==404


def test_account_and_contact_collisions_do_not_mix_jobs(site):
    req,jobs,accounts,people=site
    accounts.append(dict(id='C',company_name='Client One'))
    people.append(dict(id='p4',name='Sam',customer_id='A'))
    data=load(req)
    assert len(data['jobs'])==1 and not data['active_contact']
    assert len(data['contacts'])==2
    jobs[0]['contact_id']='p4'
    assert load(req)['active_contact']=='p4'
    for value in ('p2','p3','missing'):
        jobs[0]['contact_id']=value
        assert not load(req)['active_contact']
    for customer in ('','stale','B'):
        jobs[0]['customer_id']=customer
        assert set(load(req))=={'reason'}


def test_unique_jobs_and_no_dead_links(site):
    req,jobs,accounts,people=site
    jobs.append(dict(jobs[0]))
    with pytest.raises(HTTPException) as error:
        load(req)
    assert error.value.status_code==404
    jobs.pop()
    jobs.extend(dict(jobs[0],id=f'one-{i}',job_number=f'example-{i}',address=f'{i} Sample Way',
                     status='Complete' if i%2 else 'Scheduled') for i in range(250))
    for i in range(100):
        jobs.append(dict(jobs[2],id=f'two-{i}',job_number=f'other-{i}'))
    records=load(req)['jobs']
    assert len(records)==252 and records[0]['id']=='job1'
    assert len({j['id'] for j in records})==252
    assert not any(r['id'].startswith('two-') for r in records)
