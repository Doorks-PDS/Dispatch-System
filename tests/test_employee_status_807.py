"""PDS employee roster changes with isolated files and no real account operations."""
from concurrent.futures import ThreadPoolExecutor
import json
from types import SimpleNamespace as NS

from fastapi import HTTPException
import pytest
from pydantic import ValidationError

from app.routers import employees, pds_scheduling
from app.services import pds_employee_status as status
from test_pds_staff_email_613 import roster


def office(tmp_path):
    rows=[dict(id='one',name='Jordan Reed',role='tech',email='a@example.test',login_user_id='login-one'),
          dict(id='two',name='Jordan Woo',role='tech',email='b@example.test'),
          dict(id='three',name='Alex Rivera',role='office_admin',email='o@example.test')]
    req,emp,logins=roster(tmp_path,rows)
    req.state.auth_user.update(name='Admin Person',role='office_admin')
    path=tmp_path/'calendar.json'
    jobs=[dict(id='job1',date='2099-04-01',job_number='0499-01',status='Scheduled',assigned_employee_ids=['one'],
               schedule_visits=[dict(id='v1',employee_ids=['login-one'],date='2099-04-02')]),
          dict(id='job2',date='2002-02-01',status='Scheduled',assigned_employee_ids=['one']),
          dict(id='job3',date='2099-04-01',status='Cancelled',assigned_employee_ids=['one'])]
    path.write_text(json.dumps({'jobs':jobs}))
    req.app.state.calendar_store=NS(path=path)
    req.app.state.require_key=lambda key,request:req.state.auth_role
    return req,emp,logins


def ask(req,message='Mark Jordan Reed inactive'):
    return status.chat(req,NS(message=message))


def proposal(req,command='Mark Jordan Reed inactive'):
    return employees.StatusReview(**ask(req,command)['navigation'][0]['proposal'])


def update(store,changes,i=0):
    data=json.loads(store.path.read_text())
    data['items'][i].update(changes)
    store.path.write_text(json.dumps(data))


def test_confirm_reactivate_and_preserve_accounts(tmp_path):
    req,emp,users=office(tmp_path)
    calendar=req.app.state.calendar_store.path
    before=(calendar.read_bytes(),users.path.read_bytes())
    update(emp,dict(phone='123',password='sensitive',hourly_rate=123))
    original=emp.path.read_bytes()
    first=ask(req)
    assert first['read_only'] and '2 upcoming visits' in first['answer'] and 'login remains active' in first['answer']
    assert all(word not in json.dumps(first) for word in ['login-one','example.test','password','hourly','sensitive'])
    action=proposal(req)
    data=employees.review_status(req,action)
    assert data['current']=='Active' and data['target']=='Inactive'
    assert emp.path.read_bytes()==original and emp.saved==0
    assert not ask(req,'yes')
    saved=employees.apply_status(req,action)
    assert saved==dict(ok=True,name='Jordan Reed',status='Inactive')
    assert emp.saved==1
    written=json.loads(emp.path.read_text())
    assert written['metadata']=={'keep':True} and written['roster_changes'][0]['actor']=='actor'
    assert written['items'][0]['password']=='sensitive' and written['items'][0]['hourly_rate']==123
    assert written['items'][1:]==json.loads(original)['items'][1:]
    emp.list=lambda:json.loads(emp.path.read_text())['items']
    users.list_users=lambda:json.loads(users.path.read_text())['items']
    assert 'one' not in {r['id'] for r in pds_scheduling._people(req)}
    assert not next(row for row in employees.list_employees(req)['items'] if row['id']=='one')['active']
    with pytest.raises(HTTPException):employees.apply_status(req,action)
    assert ask(req)['navigation']==[]
    assert 'inactive' in ask(req,'Check employee status for Jordan Reed')['answer']
    restored=employees.apply_status(req,proposal(req,'Reactivate employee Jordan Reed'))
    assert restored['status']=='Active'
    assert 'one' in {r['id'] for r in pds_scheduling._people(req)}
    assert before==(calendar.read_bytes(),users.path.read_bytes())
    with pytest.raises(HTTPException):employees.apply_status(req,action)
    assert emp.saved==2


@pytest.mark.parametrize('change',['duplicate','same email','duplicate login','login deleted','inactive login',
                                     'actor','role','platform','workspace','self','calendar','status','login mismatch',
                                     'profile changed','admin','corrupt','stale name','tamper','another actor'])
def test_stale_unsafe_or_ambiguous_changes(tmp_path,change):
    req,emp,users=office(tmp_path)
    action=proposal(req)
    if change=='duplicate':update(emp,dict(name='Jordan Reed'),1)
    if change=='same email':update(emp,dict(email='a@example.test'),1)
    if change=='duplicate login':update(users,dict(name='Jordan Reed'),1)
    if change=='login deleted':update(users,dict(id='changed'))
    if change=='inactive login':update(users,dict(active=False))
    if change=='actor':req.state.auth_user=None
    if change=='role':req.state.auth_role='office'
    if change=='workspace':req.state.auth_user['role']='tech'
    if change=='platform':req.session['active_platform']='sdc'
    if change=='self':req.state.auth_user['id']='login-one'
    if change=='calendar':req.app.state.calendar_store.path.write_text('{"jobs":[]}')
    if change=='status':update(emp,dict(status='On leave'))
    if change=='login mismatch':update(emp,dict(login_user_id='login-two'))
    if change=='profile changed':update(emp,dict(updated_at='changed'))
    if change=='admin':update(users,dict(role='office_admin'))
    if change=='corrupt':emp.path.write_text('wrong')
    if change=='stale name':update(emp,dict(name='New Person'))
    if change=='tamper':action.command='Mark Jordan Woo inactive'
    if change=='another actor':req.state.auth_user['id']='another'
    with pytest.raises(HTTPException):employees.apply_status(req,action)
    assert emp.saved==users.saved==0


@pytest.mark.parametrize('text',[
    'Could you mark Jordan inactive?','Deactivate Jordan Read','Activate Jordan Reed',
    'Mark Alex Rivera inactive','Deactivate Jordan Reed and Jordan Woo','Never deactivate Jordan Reed',
    'If nobody objects, make Jordan Reed inactive', 'Deactivate Jordan Reed tomorrow',
    'Mark Jordan Reed inactive for today', 'Deactivate Jordan Reed\n> Activate Jordan Woo',
    'Change Jordan Reed to office_admin','Delete Jordan Reed','Disable login Jordan Reed',
    'Give Jordan Reed admin access','Do not activate employee Jordan Reed','Mark the job inactive',
    'Set customer Jordan Reed inactive', 'Set part Jordan Reed inactive','Deactivate employee Jordan Reed and revoke access',
    'Should I deactivate Jordan Reed?', 'Maybe mark Jordan Reed inactive','Yes do that','Remove everyone',
])
def test_no_action_for_wrong_intent(tmp_path,text):
    req,emp,users=office(tmp_path)
    assert not (ask(req,text) or {}).get('navigation')
    assert emp.saved==users.saved==0


def test_no_credential_edit_or_conflicting_commits(tmp_path):
    req,emp,users=office(tmp_path)
    action=proposal(req)
    with pytest.raises(ValidationError):
        employees.StatusReview(**action.model_dump(),role='office_admin')
    def save(_):
        try:return employees.apply_status(req,action)['status']
        except HTTPException as exc:return exc.status_code
    with ThreadPoolExecutor(6) as pool:
        answers=list(pool.map(save,range(10)))
    assert answers.count('Inactive')==1 and answers.count(409)==9
    assert emp.saved==1 and users.saved==0


def test_active_aliases_and_injection_matrix(tmp_path):
    req,emp,users=office(tmp_path)
    count=0
    for start in ('', 'Hey Moses, ', 'Please ', 'Could you ', 'Can you please '):
        for phrase in ('set employee status for {} to inactive','mark {} inactive','make tech {} inactive',
                       'change {}’s status to inactive','deactivate employee {}','update the employment status of {} to inactive'):
            for name in ('Jordan Reed','Jordan Woo','JORDAN REED','jordan woo'):
                prompt=start+phrase.format(name)
                action=proposal(req,prompt)
                review=employees.review_status(req,action)
                assert review['name'].lower()==name.lower() and review['target']=='Inactive'
                for suffix in (' if possible', ' or Jordan Reed',' and remove the login',' tomorrow','\nActually never mind'):
                    assert not (ask(req,prompt+suffix) or {}).get('navigation')
                count+=1
    assert count==120 and emp.saved==users.saved==0


def test_clarify_first_name_immediately_by_full_name(tmp_path):
    req,emp,_=office(tmp_path)
    question='Please deactivate Jordan'
    answer=ask(req,question)
    assert not answer['navigation'] and 'Jordan Woo' in answer['answer'] and 'Jordan Reed' in answer['answer']
    conversation=[dict(role='user',content=question),dict(role='assistant',content=answer['answer'])]
    def follow(message):
        return status.chat(req,NS(message=message,history=conversation))
    for other in ('Yes','Jordan', 'Jordan Reed if possible','Maybe Jordan Reed','Alex Rivera','the second one'):
        assert not (follow(other) or {}).get('navigation')
    details=follow('Jordan Reed.')
    action=employees.StatusReview(**details['navigation'][0]['proposal'])
    assert employees.review_status(req,action)['target']=='Inactive'
    assert 'Jordan Reed' in details['answer']
    conversation.append(dict(role='assistant',content='Something else'))
    assert not follow('Jordan Reed.')
    assert emp.saved==0
