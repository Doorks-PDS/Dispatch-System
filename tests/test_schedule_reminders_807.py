"""Exercise staffing revisions and personal reminders through a temporary PDS office."""
from datetime import datetime, timezone
from itertools import product
from uuid import uuid4

import pytest

from app.routers import doorks_assistant as chat, pds_staff_reminders as reminders
from app.services import pds_reminder_chat as personal
from test_moses_schedule_lookup_620 import dispatch
from test_pds_conversation_615 import Conversation, ctx
from test_pds_quick_reminders_624 import office, BASE, DAY, VISIT


@pytest.fixture
def team(dispatch,monkeypatch):
    req,work,other=dispatch
    office=req.app.state
    office.employees_store.list().extend(dict(name=name,role='tech',id=key,login_user_id=key) for key,name in (
        ('a','Avery North'),('b','Brooke West'),('c','Casey South'),('d3','Dana East')))
    ids=['a','b']
    store=office.calendar_store
    store.update_job(work['id'],dict(status='Scheduled',assigned_employee_ids=ids,crew_note='Rear entry',
                                     technician_notes={'a':'Check in','b':'Bring shims'},stop_order='1'))
    monkeypatch.setattr(reminders,'now',lambda: datetime(2026,12,1,17,tzinfo=timezone.utc))
    return req,store,work['id'],other['id']


@pytest.mark.parametrize('wording,final',[
    ('Replace Avery with Casey on job #1126-67 tomorrow',['c','b']),
    ('Please swap Avery North for Dana East on #1126-67',['d3','b']),
    ('Use Dana instead of Brooke on ticket 1126-67',['a','d3']),
    ('Can you add Dana to job #1126-67?',['a','b','d3']),
    ('Add Casey to the crew on ticket #1126-67 on Wednesday',['a','b','c']),
    ('Remove Avery from job 1126-67',['b']),
    ('Take Brooke off job 1126-67',['a']),
])
def test_confirmed_single_visit_change(team,wording,final):
    req,store,ident,other=team
    before=store.get_job(other)
    c=Conversation(req)
    review=c.send(wording)
    assert 'confirm' in review and '1126-67' in review and 'Demo St' in review,review
    assert store.get_job(ident)['assigned_employee_ids']==['a','b']
    yes=c.payload('yes')
    first=chat.chat(yes,req)
    assert 'Scheduled' in first['answer'],first
    assert chat.chat(yes,req)==first
    row=store.get_job(ident)
    assert row['assigned_employee_ids']==final and row['crew_note']=='Rear entry'
    assert row['technician_notes']=={k:v for k,v in {'a':'Check in','b':'Bring shims'}.items() if k in final}
    assert store.get_job(other)==before


def test_distinct_followups_and_cancel(team):
    req,store,ident,_=team
    c=Conversation(req)
    assert "confirm" in c.send('Replace Avery with Casey on job 1126-67')
    revised=c.send('Actually, use Dana instead')
    assert 'Dana East and Brooke West' in revised and 'Casey' not in revised
    assert 'Canceled' in c.send('cancel')
    assert store.get_job(ident)['assigned_employee_ids']==['a','b']
    c=Conversation(req)
    assert 'Which Drew' in c.send('Replace Avery with Drew on job 1126-67')
    assert 'Drew Hill and Brooke West' in c.send('Drew Hill')
    assert 'Scheduled' in c.send('yes')
    assert store.get_job(ident)['assigned_employee_ids']==['d','b']


@pytest.mark.parametrize('reason',['new crew','new note','time off','same slot','role','address','canceled','inactive','offline'])
def test_calendar_rechecked_before_applying(team,reason):
    req,store,ident,other=team
    c=Conversation(req)
    assert 'confirm' in c.send('Replace Avery with Casey on job 1126-67')
    if reason=='new crew':
        store.update_job(ident,dict(assigned_employee_ids=['b','a']))
    elif reason=='new note':
        store.update_job(ident,dict(technician_notes={'a':'Changed'}))
    elif reason=='time off':
        req.app.state.timeoff_store.record_sick('c','Casey South','2026-12-02','2026-12-02','office')
    elif reason=='same slot':
        store.update_job(other,dict(assigned_employee_ids=['c'],status='Scheduled',stop_order='1'))
    elif reason=='offline':
        req.app.state.timeoff_store=None
    elif reason=='role':
        req.state.auth_role='tech'
    elif reason=='address':
        store.update_job(ident,dict(address="Other address"))
    elif reason=='canceled':
        store.update_job(ident,dict(status="Cancelled"))
    else:
        next(p for p in req.app.state.employees_store.list() if p['id']=='c')['active']=False
    before=store.get_job(ident)
    assert 'Scheduled Casey' not in c.send('yes')
    assert store.get_job(ident)==before


def test_two_visits_choose_one_by_date(team):
    req,store,ident,_=team
    visit=dict(id=str(uuid4()),employee_ids=['b','a'],date='2026-12-04',time='09:00',order='2')
    store.update_job(ident,dict(schedule_visits=[visit]))
    c=Conversation(req)
    assert 'Which visit' in c.send('Take Avery off job 1126-67')
    assert 'Which visit' in c.send('yes')
    proposal=c.send('Friday')
    assert '9:00 AM' in proposal and '2026-12-04' in proposal
    assert 'Scheduled Brooke West' in c.send('confirm')
    saved=store.get_job(ident)
    assert saved['assigned_employee_ids']==['a','b']
    assert saved['schedule_visits']==[{**visit,'employee_ids':['b']}]


def ask(req,c,message):
    return chat._reviewed_chat(c.payload(message),req)['answer']


def test_personal_times_and_replay(team):
    req,*_=team
    c=Conversation(req)
    assert "What time" in ask(req,c,"Remind Avery to submit receipts tomorrow")
    last=c.payload('At noon')
    first=chat._reviewed_chat(last,req)
    assert '12:00 PM Pacific' in first['answer'],first
    assert chat._reviewed_chat(last,req)==first
    row,=reminders.assignments(req)['items']
    assert row['recipient_id']=='a' and row['title']=='submit receipts'
    assert row['due']=='2026-12-02T20:00:00+00:00'
    req.state.auth_role='tech'
    assert 'yourself' in ask(req,c,'Remind Dana to send the forms')
    assert not reminders.due(req)['items']
    req.state.auth_user={'id':'a','name':'Avery North'}
    assert len(reminders.assignments(req)['items'])==1


def test_past_time_ask_again(team):
    req,*_=team
    c=Conversation(req)
    assert 'passed' in ask(req,c,'Remind me to call back today at 6am')
    assert not reminders.assignments(req)['items']
    answer=ask(req,c,'Day after tomorrow at 8 AM')
    assert 'Dec 03' in answer and '08:00 AM' in answer and 'call back' in answer


def test_reminder_synthetic_times(team):
    req,*_=team
    # 864 wall clocks around noon, midnight, calendar shifts and 24-hour inputs.
    for offset,day in enumerate(('tomorrow','day after tomorrow','Friday')):
        expected=['2026-12-02','2026-12-03','2026-12-04'][offset]
        for hour in range(24):
            for minute in (0,5,15,30):
                for spelling in (f'at {hour:02}:{minute:02}',f'{hour%12 or 12}:{minute:02} {"pm" if hour>=12 else "am"}',
                                 f'at {hour%12 or 12}:{minute:02} {"P.M." if hour>=12 else "A.M."}'):
                    fields={}
                    assert personal.timing('visit customer '+day+' '+spelling,fields,reminders.now())=='visit customer'
                    assert fields==dict(day=expected,clock=f'{hour:02}:{minute:02}')


@pytest.mark.parametrize('name',['Avery','me','Brooke','Dana'])
def test_no_accidental_reminders(team,name):
    req,*_=team
    prompts=['tomorrow or Thursday at noon','tomorrow at 8 or 9am','in 2 hours at noon',
             'tomorrow at 25:30','tomorrow at 0pm','tomorrow at 8pm Eastern','this evening or tomorrow at noon',
             'at next login tomorrow at 8am','on 2026-02-30 at noon','at noon or midnight',
             'at 8am and again at noon','in 90 minutes or in 2 hours','next week at noon','on 12/8 at noon',
             'every week or monthly at 4pm','next month','tomorrow before noon','in 10 mins','this weekend']
    for task in ('load the truck','review the paperwork','call the customer','stop by the shop'):
        for suffix in prompts:
            message=f'Remind {name} to {task} {suffix}'
            result=ask(req,Conversation(req),message)
            assert 'Reminder set' not in result,(message,result)
    assert not reminders.assignments(req)['items']


def test_active_reminders(team):
    req,*_=team
    ids={'Avery':'a','Brooke':'b','Dana':'d3','Casey':'c'}
    for name,recipient in ids.items():
        for hour in range(1,13):
            for index,task in enumerate(('Collect parts','Check in','Upload photos','Call supplier')):
                message=f'Please remind {name} to {task} tomorrow at {hour}:{index*15:02} PM'
                c=Conversation(req)
                result=ask(req,c,message)
                assert 'Reminder set' in result and task in result and name in result
    rows=reminders.assignments(req)['items']
    assert len(rows)==192 and len({(row['due'],row['recipient_id']) for row in rows})==192
    assert all(row['recipient_id'] in ids.values() and row['due']>reminders.stamp(reminders.now()) for row in rows)


def test_staffing_transcripts(team):
    req,store,ident,_=team
    # All decisions use the chat path. Cancel every other preview. Verify the staff list after each turn.
    for i in range(120):
        current,target=('Avery','Casey') if i%4<2 else ('Casey','Avery')
        phrase=[f'Replace {current} with {target}',f'Swap {current} for {target}',f'Use {target} instead of {current}'][i%3]
        title=['job','ticket','visit','dispatch'][i%4]
        date=[' tomorrow',' on Wednesday',' on 2026-12-02','', ' on December 2'][i%5]
        intro=['Please ','Hey Moses, ','Could you ',''][i%4]
        c=Conversation(req)
        review=c.send(f'{intro}{phrase} on {title} #1126-67{date}.')
        assert 'confirm' in review and 'Brooke West' in review,review
        current_id='a' if current=='Avery' else 'c'
        assert store.get_job(ident)['assigned_employee_ids']==[current_id,'b']
        answer=c.send('yes' if i%2 else 'cancel')
        expected=('c' if current_id=='a' else 'a') if i%2 else current_id
        assert store.get_job(ident)['assigned_employee_ids']==[expected,'b'],answer


def test_clarify_alternative_times(team):
    req,*_=team
    c=Conversation(req)
    assert "Which time" in ask(req,c,"Remind Avery to check the truck tomorrow at 8 AM or 9 AM")
    assert not reminders.assignments(req)['items']
    assert "09:00 AM" in ask(req,c,"Actually, 9 AM")
    row,=reminders.assignments(req)['items']
    assert row['title']=='check the truck' and row['recipient_id']=='a'
    assert row['due']=='2026-12-02T17:00:00+00:00'


def test_office_dispatch_reminder_retries(office):
    client,req,jobs,submitted=office
    actions=['Load rollers','Bring batteries','Call the office','Upload receipts','Meet outside','Pick up parts',
             'Use the north gate','Check the latch']
    staff=[['Drew'],['Jason'],['Jason','Drew']]
    media=[['email'],['sms'],['email','sms']]
    for i,(action,ids,channels) in enumerate(product(actions,staff,media)):
        msg=f'{action} for stop {i+1}.'
        payload=dict(day=DAY,channels=channels,recipient_ids=ids,quick_message=msg,**VISIT)
        count=len(submitted)
        preview=client.post(BASE+'reminder-preview',json=payload).json()
        assert count==len(submitted)
        assert {(r['person_id'],r['channel']) for r in preview['results']}==set(product(ids,channels))
        payload['fingerprint']=preview['fingerprint']
        for _ in range(2):
            assert client.post(BASE+'remind',json=payload).status_code==200
            assert len(submitted)==count+len(ids)*len(channels)
        for channel,dest,day,body in submitted[count:]:
            text=body['text'] if channel=='email' else body
            assert msg in text and (('Call dispatch.' in text) != ('Check the loading dock.' in text))
    assert len(submitted)==128
