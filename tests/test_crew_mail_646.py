"""Exercise the office HTTP routes through Resend serialization with a local capture."""
import hashlib
import io
import json
import re
from contextlib import closing
from html import unescape
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.routers import pds_schedule_notifications as api, pds_calendar_tasks as errands
from app.services import moses_email_transport as mail, pds_crew_reminders as crew
from test_pds_office_workflows_617 import setup


DAY = '2026-12-01'
BASE = '/pds-schedule-notifications/staff/'
RECEPTION = 'reception@prioritydoors.com'


def headings(html):
    """Return each green banner's readable label and individually underlined names."""
    labels = []
    for cell in re.findall(r'<td bgcolor="#e5f6ed" ([^>]+)>(.*?)</td>', html, re.S):
        style, content = cell
        assert 'background-color:#e5f6ed' in style and 'border:1px solid' in style
        names = re.findall(r'<u [^>]*text-decoration:underline[^>]*>([^<]+)</u>', content)
        plain = re.sub('<[^>]+>', '', content.replace('<br>', ' · '))
        labels.append((unescape(plain), [unescape(name) for name in names]))
    return labels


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
        label = body['text'].split('\nStore A')[0].splitlines()[-1]
        partners = sorted(set(names) - {name})
        if partners:
            assert label.startswith('First job · Working with ')
            assert label.split('Working with ')[1].replace(' and ', ', ').split(', ') == partners
        else:
            assert label == 'First job' and 'Working with' not in body['html']
        expected = [(label, partners)]
        if name == names[0]:
            expected.append(('Second job', []))
        assert headings(body['html']) == expected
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
    assert 'First job · Working with Steve\nStore B' in text['caleb@example.test']
    assert 'Second job · 2:00 PM\nSolo site' in text['caleb@example.test']
    assert 'Second job · Working with Caleb\nStore B' in text['steve@example.test']
    assert 'Solo site' not in text['steve@example.test']


def test_email_names_are_per_visit_even_when_only_one_recipient_is_selected(office):
    job = office.jobs[0]
    job.update(assigned_employee_ids=['Drew', 'Steve'], assigned_lead_id='Steve',
               assigned_technician_ids=['Drew'], planned_employee_ids=['Alfredo'],
               stop_order=1, scheduled_time='07:30', technician_notes={'Steve': 'Private instructions'},
               schedule_visits=[dict(id='return', date='2026-12-02', employee_ids=['Drew', 'Caleb'])])
    def deliver(day):
        args = dict(recipient_ids=['Drew'])
        preview = crew.run(office.req, day, ['email'], preview=True, **args)
        crew.run(office.req, day, ['email'], send=True, expected=preview['fingerprint'], **args)
        sent = office.envelopes[-1]
        assert sent['to'] == ['drew@example.test'] and sent['cc'] == [RECEPTION]
        assert sent['text'] == preview['results'][0]['text'] + '\n\nThank you,\nPriority Door Systems'
        return sent
    original = deliver(DAY)
    followup = deliver('2026-12-02')
    assert 'First job · 7:30 AM · Working with Steve\nStore A' in original['text']
    assert 'Time open · Working with Caleb\nStore A' in followup['text']
    assert headings(original['html']) == [('First job · 7:30 AM · Working with Steve', ['Steve'])]
    assert headings(followup['html']) == [('Time open · Working with Caleb', ['Caleb'])]
    for fmt in ('text', 'html'):
        assert 'Caleb' not in original[fmt] and 'Steve' not in followup[fmt]
        assert 'Alfredo' not in original[fmt] + followup[fmt]
        assert 'Private instructions' not in original[fmt] + followup[fmt]
    assert len(office.envelopes) == 2


def test_team_labels_disambiguate_first_names_and_deduplicate_logins(office):
    drew, jason, caleb, steve, *_ = office.employees
    drew.update(name='Drew Lane', login_user_id='login-drew')
    jason.update(name="Sam O'Neil")
    caleb.update(name='Sam <West>')
    steve.update(name='Steve Jones', login_user_id='login-steve')
    users = office.req.app.state.users_store.list_users()
    users[0]['id'] = 'login-drew'
    users[3]['id'] = 'login-steve'
    office.jobs[0].update(assigned_employee_ids=['Drew', 'login-drew', 'Jason', 'Caleb', 'Steve', 'unknown-id'],
                          assigned_lead_id='login-steve')
    crew.run(office.req, DAY, ['email'], recipient_ids=['Drew'], send=True)
    [sent] = office.envelopes
    assert "Time open · Working with Sam <West>, Sam O'Neil and Steve\nStore A" in sent['text']
    assert headings(sent['html']) == [("Time open · Working with Sam <West>, Sam O'Neil and Steve",
                                       ["Sam <West>", "Sam O'Neil", "Steve"])]
    assert 'Sam &lt;West&gt;' in sent['html'] and 'Sam O&#x27;Neil' in sent['html']
    assert '<West>' not in sent['html']
    assert 'unknown-id' not in str(sent) and 'login-' not in str(sent)


def test_highlights_follow_each_stop_when_partners_change(office):
    first, second = office.jobs
    first.update(assigned_employee_ids=['Drew','Caleb'], stop_order=1)
    second.update(assigned_employee_ids=['Drew','Steve','Alfredo'], stop_order=2, scheduled_time='12:30')
    office.jobs.append(dict(second, id='third', customer='Final stop', job_number='c',
                            assigned_employee_ids=['Drew'], stop_order=None, scheduled_time=''))
    crew.run(office.req, DAY, ['email'], recipient_ids=['Drew'], send=True, quick_message='Bring gloves.')
    [sent] = office.envelopes
    assert headings(sent['html']) == [
        ('First job · Working with Caleb', ['Caleb']),
        ('Second job · 12:30 PM · Working with Alfredo and Steve', ['Alfredo', 'Steve']),
        ('Time open', []),
    ]
    assert sent['html'].index('Bring gloves.') < sent['html'].index('First job')
    assert sent['html'].index('Store A') < sent['html'].index('Second job') < sent['html'].index('Store B')
    assert sent['html'].index('Store B') < sent['html'].index('Time open') < sent['html'].index('Final stop')


def test_no_header_or_stale_crew_when_schedule_cleared():
    payload = crew.schedule_email(DAY, 'Technician', [])
    assert headings(payload['html']) == []
    assert 'No assigned stops.' in payload['html'] and 'No assigned stops.' in payload['text']


def test_crew_change_refreshes_only_the_changed_email_and_rejects_old_preview(office, monkeypatch):
    monkeypatch.setattr(crew, 'channel_ready', lambda *args: '')
    sent = []
    monkeypatch.setattr(crew, 'submit', lambda *args: sent.append(args) or 'local-id')
    def run(**kw):
        return crew.run(office.req, DAY, ['email', 'sms'], recipient_ids=['Drew'], **kw)
    before = run(send=True)
    assert len(sent) == 2
    office.jobs[0]['assigned_employee_ids'] = ['Drew', 'Steve']
    with pytest.raises(HTTPException) as stale:
        run(send=True, expected=before['fingerprint'])
    assert stale.value.status_code == 409 and len(sent) == 2
    for partners, label in [(['Steve'], 'Steve'), (['Caleb'], 'Caleb'), ([], '')]:
        office.jobs[0]['assigned_employee_ids'] = ['Drew', *partners]
        assert {r['channel']:r['status'] for r in run(send=True)['results']} == {
            'sms':'Already submitted', 'email':'Submitted'}
        assert sent[-1][0] == 'email'
        if label:
            assert 'Working with ' + label in sent[-1][3]['text']
        else:
            assert 'Working with' not in sent[-1][3]['text']
        assert all(r['status']=='Already submitted' for r in run(send=True)['results'])
    assert len(sent) == 5


def test_prior_schedule_and_note_receipts_still_block_repeat_emails(office):
    office.jobs[0].update(assigned_employee_ids=['Drew', 'Steve'], stop_order=1)
    line = 'First job · Store A · Store A site · #a'
    prior = ['Drew', 'drew@example.test', [line], f'Priority Door Systems · {DAY}\n{line}']
    base = hashlib.sha256(json.dumps(prior, ensure_ascii=False).encode()).hexdigest()
    note = 'Meet at the shop'
    signature = base + ':' + hashlib.sha256(note.encode()).hexdigest()
    with closing(crew.database(office.req)) as db, db:
        db.execute("INSERT INTO reminders(day,person,channel,signature,status,provider_id) "
                   "VALUES(?, 'Drew', 'email', ?, 'submitted', 'old-receipt')", (DAY, signature))
    def send(message):
        result = crew.run(office.req, DAY, ['email'], recipient_ids=['Drew'], quick_message=message, send=True)
        return result['results'][0]['status']
    assert send('') == send(note) == 'Already submitted'
    assert send('Bring the closer') == 'Submitted'
    assert send(note) == 'Already submitted'
    assert len(office.envelopes) == 1
