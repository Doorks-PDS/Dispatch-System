from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace as NS

import pytest
from fastapi import HTTPException

from app.routers import pds_scheduling as scheduler
from app.services import pds_crew_reminders as crew, pds_document_queue as queue
from app.services import pds_conversation_tasks as tasks, pds_timecard_dictation as voice
from app.services.pds_visit_slot import visit_slot


def setup(tmp_path):
    employees=[dict(id=name,name=name,title='staff',role='tech',email=f'{name}@example.test',phone=phone) for name,phone in [('Drew','6195550101'),('Jason','6195550102')]]
    users=[dict(e,login_user_id=e['id'],active=True) for e in employees]
    jobs=[dict(id=k,job_number=k,customer=customer,address=customer+' site',date='2026-12-01',status='Scheduled',
               assigned_employee_ids=[emp],assignment_tentative=False) for k,customer,emp in [('a','Store A','Drew'),('b','Store B','Jason')]]
    def update(key,changes):
        job=next(j for j in jobs if j['id']==key);job.update(changes);return job
    state=NS(data_dir=tmp_path,employees_store=NS(list=lambda:employees),users_store=NS(list_users=lambda:users),
             calendar_store=NS(list_jobs=lambda:jobs,get_job=lambda key:next((j for j in jobs if j['id']==key),None),update_job=update),
             documents_store=NS(list_documents=lambda:[]))
    return NS(session={'active_platform':'pds'},app=NS(state=state),state=NS(auth_role='office',auth_user={'id':'staff','name':'Staff'})),jobs,employees


@pytest.mark.parametrize('order,time,label',[(None,'','Time open'),(1,'','First job'),(2,'','Second job'),(3,'','Third job'),(12,'','Stop 12'),(None,'14:15','2:15 PM'),(2,'08:00','Second job · 8:00 AM')])
def test_publish_visit_with_optional_time_and_protect_from_unsent_plan(tmp_path,order,time,label):
    req,jobs,_=setup(tmp_path)
    result=scheduler.visit_plan('a',scheduler.VisitPlan(employee_ids=['Drew','Jason'],scheduled_date='2026-12-01',scheduled_time=time,stop_order=order,update_to_schedule=True),req)
    assert result['assignment_confirmed'] and jobs[0]['assigned_employee_ids']==['Drew','Jason']
    assert visit_slot(jobs[0])['visit_label']==label
    scheduler.visit_plan('a',scheduler.VisitPlan(employee_ids=['Jason'],scheduled_date='2026-12-02',scheduled_time='18:00',stop_order=5),req)
    req.state.auth_user={'id':'Drew','name':'Drew','email':'Drew@example.test'};req.state.auth_role='tech'
    job=next(j for j in scheduler.my_jobs(req)['jobs'] if j['id']=='a')
    assert job['scheduled_date']=='2026-12-01' and job['visit_label']==label
    assert label in crew.itineraries(req,'2026-12-01')['Drew'][0]


def test_idempotent_personal_notices_changed_assignment_and_opt_out(tmp_path,monkeypatch):
    req,jobs,_=setup(tmp_path)
    monkeypatch.setenv('PDS_SMS_SEND_ENABLED','true');monkeypatch.setenv('PDS_SCHEDULE_EMAIL_SEND_ENABLED','true')
    monkeypatch.setenv('TWILIO_ACCOUNT_SID','AC'+'0'*32);monkeypatch.setenv('TWILIO_AUTH_TOKEN','test');monkeypatch.setenv('PDS_TWILIO_NUMBER','+16195550199')
    monkeypatch.setattr(crew.moses_email_transport,'ready',lambda *_:None)
    monkeypatch.setattr(crew.pds_sms_consent,'can_send',lambda root,phone:phone.endswith('01'))
    sent=[]
    def submit(ch,dest,day,body):
        sent.append((ch,dest,body['text'] if ch=='email' else body));return 'mock-receipt'
    monkeypatch.setattr(crew,'submit',submit)
    def run():return crew.run(req,'2026-12-01',['sms','email'],send=True)['results']
    with ThreadPoolExecutor(2) as pool: results=list(pool.map(lambda _:run(),range(2)))
    assert len(sent)==3
    assert all(('Store A' in body and 'Store B' not in body) if dest.startswith('drew') or dest.endswith('01') else ('Store B' in body and 'Store A' not in body) for _,dest,body in sent)
    assert any(r['status']=='Text opt-in required' for rows in results for r in rows)
    assert not any(r['status']=='Submitted' for r in run())
    jobs[0]['assigned_employee_ids']=['Jason']
    run()
    assert any('No assigned stops' in item[2] for item in sent)
    assert 'Store A' in sent[-1][2] and 'Store B' in sent[-1][2]


def test_provider_uncertainty_and_changed_snapshot(tmp_path,monkeypatch):
    req,jobs,_=setup(tmp_path)
    monkeypatch.setattr(crew,'channel_ready',lambda *args:'')
    preview=crew.run(req,'2026-12-01',['email'])
    jobs[0]['address']='Updated site'
    with pytest.raises(HTTPException) as exc:
        crew.run(req,'2026-12-01',['email'],send=True,expected=preview['fingerprint'])
    assert exc.value.status_code==409
    def fail(*args):raise RuntimeError('Mock unknown receipt')
    monkeypatch.setattr(crew,'submit',fail)
    assert all(r['status']=='Check provider before resending' for r in crew.run(req,'2026-12-01',['email'],send=True)['results'])
    monkeypatch.setattr(crew,'submit',lambda *args:pytest.fail('uncertain send retried'))
    crew.run(req,'2026-12-01',['email'],send=True)


def test_conversational_reminder_keeps_channel_when_asking_date(tmp_path,monkeypatch):
    req,_,_=setup(tmp_path)
    t={'fields':{},'kind':'crew'}
    assert tasks.intent("Update everyone on their schedule today")=='crew'
    assert 'Which day' in crew.conversation(req,t,'Text the crew their schedule',False)
    monkeypatch.setattr(crew,'channel_ready',lambda *_:'')
    monkeypatch.setattr(crew,'submit',lambda *args:'mock-ok')
    assert 'Drew · sms' in crew.conversation(req,t,'2026-12-01',False)
    assert 'email' not in str(t['fields']['channels'])
    assert 'Submitted' in crew.conversation(req,t,'Go ahead',True)
    req.state.auth_role='tech'
    with pytest.raises(HTTPException) as exc:crew.run(req,'2026-12-01',['email'],send=True)
    assert exc.value.status_code==403


def test_active_bins_follow_jobflow_and_keep_unsent_billing_scope(tmp_path,monkeypatch):
    req,jobs,_=setup(tmp_path)
    j=jobs[0];j.update(status='Complete/Quote',completion_forms=[{'tech_notes':'Repaired hinges','recommendations':'Replace threshold','parts_required':'Threshold'}])
    monkeypatch.setattr(queue,'language_fields',lambda *_:{'a':'Replace the threshold.'})
    def rows():return {r['kind']:r for r in queue.board(req)['rows'] if r['job_id']=='a'}
    assert not rows()
    j['status'] = 'To Be Quoted'
    assert set(rows()) == {'estimate'}
    queue.board(req,'estimate')
    assert rows()['estimate']['bucket']=='Needs parts pricing' and rows()['estimate']['scope']=='Replace the threshold.'
    assert queue.board(req,'estimate')==queue.board(req)
    j['completion_forms'][0]['recommendations']='Replace closer'
    assert rows()['estimate']['bucket']=='To prepare'
    j.update(status='Quote Sent',sent_quote_number='RE00085',status_history=[{'from':'Complete/Quote','to':'Quote Sent'}])
    assert not rows()
    assert not queue.active_draft(j,{'document_type':'invoice','state':'pending_review'})
    j['status']='Complete'
    assert not rows()
    j['status']='To Be Invoiced'
    assert rows()['invoice']['bucket']=='To prepare'
    assert not queue.active_draft(j,{'state':'pending_review'})
    j['invoice_number']='JS00067'
    assert not rows()
    j.update(status='To Be Quoted',sent_quote_number='',invoice_number='')
    req.app.state.documents_store.list_documents=lambda:[{'type':'estimate','job_id':'a','number':'RE00085'}]
    assert rows()['estimate']['bucket']=='Saved document'
    req.state.auth_role='tech'
    with pytest.raises(HTTPException):queue.board(req,'estimate')


def test_split_verified_against_form_and_time_card_review(tmp_path,monkeypatch):
    req,jobs,_=setup(tmp_path)
    jobs[0]['completion_forms']=[{'id':'form','recommendations':'Replace closer. Repair threshold.'}]
    monkeypatch.setattr(tasks,'language_fields',lambda *args:{'rows':[{'index':0,'text':'Replace closer.'},{'index':0,'text':'Repair threshold.'}]})
    assert len(queue.split(req,'a',2)['rows'])==2
    monkeypatch.setattr(tasks,'language_fields',lambda *args:{'rows':[{'index':0,'text':'Invented'},{'index':0,'text':'Repair threshold.'}]})
    assert not queue.split(req,'a',2)['rows']
    monkeypatch.setattr(voice,'language_fields',lambda *_:{})
    assert voice.propose('Started at 7 AM, lunch from noon to 12:30 PM, finished at 3:30 PM.')==dict(start='07:00',end='15:30',lunch_start='12:00',lunch_end='12:30',lunch_taken='yes')
    assert voice.propose('Started at seven. No lunch.')=={'lunch_taken':'no'}


def test_invoice_queue_and_saved_scope_respect_current_job_and_concurrent_edits(tmp_path, monkeypatch):
    req, jobs, _ = setup(tmp_path)
    monkeypatch.setattr(queue, 'compose_batch', lambda *args: {})
    job = jobs[0]
    job.update(status='To Be Invoiced', completion_forms=[{'tech_notes': 'Installed closer.'}])
    packet = next(r for r in queue.board(req, 'invoice')['rows'] if r['kind'] == 'invoice')
    args = (req, 'invoice', job['id'], packet['digest'], packet['scope'])
    assert queue.save_scope(*args, 'Installed and checked closer.')['scope'] == 'Installed and checked closer.'
    with pytest.raises(HTTPException) as stale:
        queue.save_scope(*args, 'Second editor')
    assert stale.value.status_code == 409
    job['status'] = 'Quote Sent'
    assert all(r['kind'] != 'invoice' for r in queue.board(req, 'invoice')['rows'])
    with pytest.raises(HTTPException) as moved:
        queue.save_scope(*args, 'Outdated invoice')
    assert moved.value.status_code == 409


@pytest.mark.parametrize('sender, expected_cc', [
    ('', ['reception@prioritydoors.com']),
    ('dispatcher@example.test', ['reception@prioritydoors.com', 'dispatcher@example.test']),
    ('Reception@PriorityDoors.com', ['reception@prioritydoors.com']),
])
def test_schedule_email_copies_reception_and_formats_only_that_employees_stops(tmp_path, monkeypatch, sender, expected_cc):
    req, jobs, _ = setup(tmp_path)
    req.state.auth_user['email'] = sender
    jobs[0].update(stop_order=1, customer='Door & <Glass>', scheduled_date='2026-12-01')
    monkeypatch.setenv('MOSES_DOCUMENTS_FROM', 'dispatch@example.test')
    monkeypatch.setattr(crew, 'channel_ready', lambda *args: '')
    messages = []
    monkeypatch.setattr(crew.moses_email_transport, 'send_resend', lambda m: messages.append(m) or 'provider-id')
    crew.run(req, '2026-12-01', ['email'], send=True)
    assert len(messages) == 2
    assert all(m['cc'] == expected_cc for m in messages)
    drew = next(m for m in messages if m['to'] == 'drew@example.test')
    assert 'Drew' in drew['subject'] and 'First job</strong>' in drew['html']
    assert 'Door &amp; &lt;Glass&gt;' in drew['html'] and 'Door & <Glass>' in drew['text']
    assert 'Store B' not in drew['html'] and 'Store B' not in drew['text']
    jobs[0]['assigned_employee_ids'] = []
    crew.run(req, '2026-12-01', ['email'], send=True)
    assert len(messages) == 3 and 'No assigned stops' in messages[-1]['html']


def test_crew_email_provider_receives_html_text_and_reception_copy(monkeypatch):
    import io
    import json

    monkeypatch.setenv('MOSES_EMAIL_PROVIDER', 'resend')
    monkeypatch.setenv('RESEND_API_KEY', 're_test_local')
    monkeypatch.setenv('MOSES_DOCUMENTS_FROM', 'dispatch@example.test')
    requests = []

    def accept(request, timeout):
        requests.append(json.loads(request.data))
        reply = io.BytesIO(b'{"id":"local-receipt"}')
        reply.status = 200
        return reply

    monkeypatch.setattr(crew.moses_email_transport, 'urlopen', accept)
    stops = [crew.Stop('First job', 'Shop One', '1 Test St', '#42'),
             crew.Stop('Second job · 1:30 PM', 'Shop Two', '2 Test St', '#43')]
    message = crew.schedule_email('2026-12-02', 'Technician', stops)
    assert crew.submit('email', 'tech@example.test', '2026-12-02', message) == 'local-receipt'
    payload = requests[0]
    assert payload['cc'] == ['reception@prioritydoors.com']
    assert payload['to'] == ['tech@example.test']
    assert 'First job</strong>' in payload['html'] and 'Second job · 1:30 PM</strong>' in payload['html']
    assert 'First job\nShop One\n1 Test St\nJob #42' in payload['text']
    with pytest.raises(ValueError, match='technician email'):
        crew.submit('email', 'Reception@PriorityDoors.com', '2026-12-02', message)
    assert len(requests) == 1
