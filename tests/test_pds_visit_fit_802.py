"""PDS assessment pilot checks on isolated calendar, leave and staff snapshots."""
from datetime import date
import json
from types import SimpleNamespace

import pytest

from app.services import pds_visit_fit as visit
from app.services.timeoff_store import TimeOffStore

DAY = '2027-01-05'
TODAY = date(2026,12,17)
SITE = '123 Example Way, San Diego, CA 92101'


def write(path, data):
    path.write_text(json.dumps(data))


def choose(req, **changes):
    details = dict(day=DAY, time='10:00', address=SITE, scope='Automatic door assessment')
    return visit.fit(req, {**details, **changes}, today=TODAY)


@pytest.fixture
def desk(monkeypatch, tmp_path):
    monkeypatch.setenv('DOORKS_DATA_DIR', str(tmp_path))
    employees = [dict(id='specialist', login_user_id='u1', name='One Person', role='office'),
                 dict(id='field', login_user_id='u3', name='Field Tech', role='tech')]
    users = [dict(id=p['login_user_id'], role=p['role'], name=p['name']) for p in employees]
    users.append(dict(id='u2', name='Two Person', role='office_admin'))
    stores = SimpleNamespace(data_dir=tmp_path, timeoff_store=TimeOffStore(tmp_path))
    for key, data in [('employees', employees), ('users', users)]:
        path = tmp_path/(key+'.json')
        write(path, dict(items=data))
        setattr(stores, key+'_store', SimpleNamespace(path=path))
    stores.calendar_store = SimpleNamespace(path=tmp_path/'calendar_jobs.json')
    data = dict(document_routing=dict(enabled=True, rotation=['u2','specialist'],
                                     specialties={'Automatic Door':'specialist'}), jobs=[])
    write(stores.calendar_store.path, data)
    return SimpleNamespace(app=SimpleNamespace(state=stores)), data


def test_specialty_rotation_login_only_and_no_writes(desk, tmp_path):
    req, data = desk
    before = {p:(p.stat().st_mtime_ns,p.read_bytes()) for p in tmp_path.iterdir() if p.is_file()}
    assert choose(req)['id'] == 'specialist'
    assert choose(req,scope='Storefront door inspection')['id'] == 'u2'
    assert before == {p:(p.stat().st_mtime_ns,p.read_bytes()) for p in tmp_path.iterdir() if p.is_file()}
    data['document_routing_last'] = 'u2'
    write(req.app.state.calendar_store.path,data)
    assert choose(req,scope='Site assessment')['id'] == 'specialist'
    data['document_routing']['enabled'] = False
    write(req.app.state.calendar_store.path,data)
    with pytest.raises(ValueError,match='disabled'):
        choose(req)


@pytest.mark.parametrize('row', [
    dict(date=DAY, assigned_employee_ids=['specialist'], assignment_tentative=True),
    dict(date=DAY, assigned_lead_id='specialist'),
    dict(date=DAY, assigned_technician_ids=['u1']),
    dict(date=DAY, scheduled_date='2027-01-07', assigned_employee_ids=['specialist']),
    dict(date='2027-01-07', scheduled_date=DAY, planned_employee_ids=['specialist']),
    dict(scheduled_date=DAY, planned_employee_id='u1'),
    dict(schedule_visits=[dict(id='extra',date=DAY,employee_ids=['u1'],time='13:00')]),
])
def test_any_same_day_commitment_requires_another_estimator(desk,row):
    req, data = desk
    data['jobs'] = [dict(status='Scheduled', **row)]
    path = req.app.state.calendar_store.path
    write(path,data)
    assert choose(req)['id'] == 'u2'
    for correction in (dict(status='Cancelled'),dict(platform='sdc')):
        data['jobs'] = [{**row, **correction}]
        write(path,data)
        assert choose(req)['id'] == 'specialist'


def test_cannot_assign_inactive_or_field_and_nearby_is_only_an_office_hint(desk,tmp_path):
    req, data = desk
    people = json.loads((tmp_path/'users.json').read_text())
    people['items'][-1]['active'] = False
    write(tmp_path/'users.json',people)
    data['document_routing']['rotation'].append('field')
    data['jobs'] = [dict(date=DAY, assigned_employee_ids=['specialist'], scheduled_time='10:00'),
                    dict(date=DAY, assigned_employee_ids=['field'], address=SITE, scheduled_time='14:00')]
    write(req.app.state.calendar_store.path,data)
    with pytest.raises(ValueError,match='Field Tech.*duration and travel'):
        choose(req)
    data['jobs'][-1]['scheduled_time'] = '10:00'
    write(req.app.state.calendar_store.path,data)
    with pytest.raises(ValueError,match='No estimator has a clear day'):
        choose(req)


def test_pending_leave_recurring_task_and_holiday_card(desk,tmp_path):
    req, data = desk
    leave = req.app.state.timeoff_store.path
    write(leave,dict(items=[dict(employee_name=' ONE  Person ',start_date='2027-01-01',end_date=DAY,status='pending')]))
    assert choose(req)['id'] == 'u2'
    task = dict(date='2026-12-05',repeat_months=1,employee_id='u2',title='Office visit')
    tasks = tmp_path/'pds_calendar_tasks.json'
    write(tasks, dict(visit=task))
    with pytest.raises(ValueError,match='No estimator'):
        choose(req)
    write(tasks,dict(visit=dict(task,completed_dates={DAY:True})))
    assert choose(req)['id'] == 'u2'
    write(leave.with_name('time_cards.json'),dict(items=[dict(id='holiday-card',is_holiday=True,employee_id='u2',date=DAY)]))
    with pytest.raises(ValueError,match='No estimator'):
        choose(req)
    write(leave,dict(items=[dict(employee_id='u1', start_date=DAY, status='denied')]))
    assert choose(req)['id'] == 'specialist'
    tasks.write_text('invalid')
    with pytest.raises(ValueError,match='calendar'):
        choose(req)


@pytest.mark.parametrize('day',['2026-12-25','2027-01-01','2027-07-05','2027-09-06','2027-11-25','2027-05-31'])
def test_closure_dates(desk,day):
    with pytest.raises(ValueError,match='holiday'):
        choose(desk[0], day=day)


def test_supported_service_cities_and_matching_zip():
    for address in (SITE, SITE+'-1234', '123 Example St San Diego CA 92101',
                    '123 Example Way, Irvine, CA', '13 Example Dr, Los Angeles, CA 90001',
                    '34 Example Rd, Riverside, CA 92501', '34 Example Rd, San Bernardino, CA 92401'):
        assert visit.service_site(address)
    for address in ('', 'San Diego, CA 92101', SITE.replace('92101','92501'),
                    SITE.replace('CA','NV'), '13 Example Rd, Sacramento, CA 95814'):
        assert not visit.service_site(address)
