"""Exercise the office HTTP routes through Resend serialization with a local capture."""
import io
import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.routers import pds_schedule_notifications as api, pds_calendar_tasks as errands
from app.services import moses_email_transport as mail
from test_pds_office_workflows_617 import setup


DAY = '2026-12-01'
BASE = '/pds-schedule-notifications/staff/'
RECEPTION = 'reception@prioritydoors.com'


@pytest.fixture
def office(tmp_path, monkeypatch):
    req, jobs, employees = setup(tmp_path)
    for name in ['Caleb', 'Steve', 'Alfredo', 'Aurelio']:
        employee = dict(id=name, name=name, role='tech', email=name.lower()+'@example.test')
        employees.append(employee)
        req.app.state.users_store.list_users().append(dict(employee, active=True))
    app = FastAPI()
    for key, value in vars(req.app.state).items():
        setattr(app.state, key, value)
    @app.middleware('http')
    async def identify(request, next_handler):
        request.state.auth_role='office'
        request.state.auth_user=req.state.auth_user
        request.scope['session']={'active_platform':'pds'}
        return await next_handler(request)
    app.include_router(api.router)
    for key, value in dict(PDS_SCHEDULE_EMAIL_SEND_ENABLED='true', MOSES_EMAIL_PROVIDER='resend',
                           RESEND_API_KEY='re_local_capture', MOSES_DOCUMENTS_FROM='office@example.test').items():
        monkeypatch.setenv(key, value)
    envelopes=[]
    def accept(request, timeout):
        envelopes.append(json.loads(request.data))
        response=io.BytesIO(json.dumps({'id':'captured-'+str(len(envelopes))}).encode())
        response.status=202
        return response
    monkeypatch.setattr(mail,'urlopen',accept)
    def send():
        with TestClient(app) as client:
            payload=dict(day=DAY, channels=['email'])
            preview=client.post(BASE+'reminder-preview', json=payload)
            preview.raise_for_status()
            ready=preview.json()
            result=client.post(BASE+'remind',json={**payload,'fingerprint':ready['fingerprint'],
                'approved_deliveries':[[r['person_id'],'email'] for r in ready['results'] if r['status']=='Ready']})
            result.raise_for_status()
            return result.json()['results']
    return SimpleNamespace(req=req,jobs=jobs,employees=employees,send=send,envelopes=envelopes)


@pytest.mark.parametrize('size',range(1,7))
def test_shared_first_every_assignee_and_personal_second_stops(office,size):
    names=[e['id'] for e in office.employees[:size]]
    a,b=office.jobs
    a.update(assigned_employee_ids=names, assigned_lead_id=names[0], stop_order=1)
    b.update(assigned_employee_ids=[names[0]],stop_order=2)
    assert all(r['status']=='Submitted' for r in office.send())
    by_to={m['to'][0]:m for m in office.envelopes}
    assert len(by_to)==len(office.envelopes)==size
    for name in names:
        address=name.lower()+'@example.test'
        body=by_to[address]
        assert body['to']==[address] and body['cc']==[RECEPTION]
        assert 'First job\nStore A' in body['text']
        assert ('Second job\nStore B' in body['text']) == (name==names[0])
    assert all(r['status']=='Already submitted' for r in office.send())
    assert len(office.envelopes)==size


def test_solo_pickup_then_shared_visit_different_personal_stop_numbers(office):
    first,shared=office.jobs
    first['assignment_tentative']=True
    shared.update(assigned_employee_ids=['Caleb','Steve'],stop_order=2,scheduled_time='09:30',
                  technician_notes={'Caleb':'Use badge 7'})
    task=dict(id='pickup',employee_id='Steve',title='Collect the closer',date=DAY,done=False,
              stop_order=1,notes='Ask at will call.')
    errands.path_for(office.req).write_text(json.dumps({'pickup':task}))
    office.send()
    by_to={m['to'][0]:m['text'] for m in office.envelopes}
    assert set(by_to)=={'steve@example.test','caleb@example.test'}
    steve,caleb=by_to['steve@example.test'],by_to['caleb@example.test']
    assert steve.index('Stop 1 · Task')<steve.index('Second job · 9:30 AM')
    assert 'Collect the closer' in steve and 'Use badge' not in steve
    assert 'First job · 9:30 AM' in caleb and 'Use badge 7' in caleb and 'will call' not in caleb


def test_missing_reception_duplicate_error_does_not_mask_rest_of_crew(office):
    office.jobs[0].update(assigned_employee_ids=['Drew','Jason','Caleb','Steve','Alfredo','Aurelio'])
    for directory in (office.employees,office.req.app.state.users_store.list_users()):
        for row in directory:
            row['email']={'Drew':'','Jason':RECEPTION,'Caleb':'shared@example.test','Steve':'shared@example.test'}.get(row['id'],row['email'])
    states={r['person_id']:r['status'] for r in office.send()}
    assert states['Drew']=='Missing staff contact' and 'Reception address' in states['Jason']
    assert states['Caleb']==states['Steve']=='Shared staff contact — review'
    assert [m['to'] for m in office.envelopes]==[['alfredo@example.test'],['aurelio@example.test']]


def test_reception_placeholder_uses_the_assigned_technicians_linked_login(office):
    drew = office.employees[0]
    login = office.req.app.state.users_store.list_users()[0]
    drew.update(email=RECEPTION, login_user_id='linked-drew')
    login.update(id='linked-drew', email='drew.field@example.test')
    office.send()
    message = next(m for m in office.envelopes if 'Store A' in m['text'])
    assert message['to'] == ['drew.field@example.test']
    assert message['cc'] == [RECEPTION]


def test_reception_placeholder_never_uses_a_name_only_login_match(office):
    office.employees[0]['email'] = RECEPTION
    office.req.app.state.users_store.list_users()[0].update(id='another-login', email='someone@example.test')
    states = {r['person_id']: r['status'] for r in office.send()}
    assert 'Reception address' in states['Drew']
    assert [m['to'] for m in office.envelopes] == [['jason@example.test']]


def test_following_solo_stop_keeps_personal_order_after_crews_join(office):
    pickup,shared=office.jobs
    pickup.update(assigned_employee_ids=['Steve'], stop_order=1)
    shared.update(assigned_employee_ids=['Steve','Caleb'],stop_order=2)
    office.jobs.append(dict(shared,id='third',customer='Solo site',job_number='c',
                            assigned_employee_ids=['Caleb'],stop_order=3,scheduled_time='14:00'))
    office.send()
    text={m['to'][0]:m['text'] for m in office.envelopes}
    assert 'First job\nStore B' in text['caleb@example.test']
    assert 'Second job · 2:00 PM\nSolo site' in text['caleb@example.test']
    assert 'Second job\nStore B' in text['steve@example.test']
    assert 'Solo site' not in text['steve@example.test']
