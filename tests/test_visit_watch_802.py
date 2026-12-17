"""A single visit on signed mail, with a real local calendar and simulated mail transport."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4
import json

from fastapi import HTTPException
import pytest
from app.routers import pds_moses_center as center
from app.services import pds_visit_watch as watch, pds_business_mail as mail, pds_mail_threads
from test_pds_conversation_615 import ctx

CLIENT = "operations@example.test"
SUBJECT = "Inquiry about vendor registration"
INBOX = "moses@prioritydoors.com"
BODY = ("Yes, please schedule the site assessment on Tuesday at 10 am.\n"
        "Jobsite address: 123 Example Way, San Diego, CA 92101\nSite contact: Pat Example")
PARENT = "<fixture-message-with-unique-id@example.test>"
NOW = datetime(2027, 1, 1, 19, tzinfo=timezone.utc)


@pytest.fixture
def office(ctx, monkeypatch):
    req, _ = ctx
    state = req.app.state
    state.users_store = SimpleNamespace(list_users=lambda:[dict(id='u-j',name='Jason Office',active=True,role='office_admin')])
    cal = state.calendar_store
    data = json.loads(cal.path.read_text())
    data['document_routing'] = dict(enabled=True,rotation=['j'],specialties={})
    cal.path.write_text(json.dumps(data))
    monkeypatch.setenv('PDS_INBOUND_MOSES', INBOX)
    monkeypatch.setenv('MOSES_EMAIL_PROVIDER','resend')
    monkeypatch.setenv('RESEND_API_KEY','re_demo')
    monkeypatch.setattr(watch,'clock',lambda:NOW)
    monkeypatch.setattr(center,'now',lambda:NOW.isoformat())
    monkeypatch.setattr(watch,'sent_reference',lambda sent:watch.digest(PARENT))
    ident = center.store(req, center.Input(sender='staff@prioritydoors.com',subject='Fw: '+SUBJECT,
        body='From: Sample <'+CLIENT+'>\nSubject: '+SUBJECT+'\n\nPlease inspect our automatic door.'),str(uuid4()),mail=dict(mail_to=[INBOX]))
    sent = dict(id='a'*32,case_id=ident,to=[CLIENT],cc=['staff@prioritydoors.com'],subject='Re: '+SUBJECT,
                status='submitted',sent_text='Please send your site and time for the assessment.',
                body='Please send your site and time for the assessment.',attachments=[],provider_id='fixture',
                updated_at=NOW.isoformat(),reply_to=INBOX,**{'from':INBOX})
    path=mail.path_for(req,sent['id'])
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(sent))
    with center.database(req) as db:
        row=watch._read(db,ident)
        row.update(reply_id=sent['id'],reply_owner='u-j',scope='Inspect automatic door.',customer='Example',
                   kind='Estimate request',contact=CLIENT,acceptance=False,original_sender=CLIENT,
                   vendor_onboarding={'items':['Review payment terms']},address='')
        db.execute('UPDATE cases SET data=? WHERE id=?',(json.dumps(row),ident))
    calls=[]
    monkeypatch.setattr(watch.transport,'send_resend',lambda message,**kw:calls.append((message,kw)) or 'testreceipt')
    return req,ident,calls


def subscribe(office,**kw):
    req, ident, calls=office
    options=dict(start=date(2027,1,4),end=date(2027,1,7),half_day=True,version=1,enable=True,confirm=True)
    return center.configure_visit(req,ident, center.VisitPermission(**{**options,**kw}))


def reply(office,monkeypatch,**changes):
    req,ident,calls=office
    email={'to':[INBOX],'from':CLIENT,'subject':'Re: '+SUBJECT,'text':BODY,
           'authentication':{'dmarc':'pass'},'headers':{'In-Reply-To':PARENT},
           'message_id':'<customer@example.test>','created_at':(NOW+timedelta(seconds=1)).isoformat(),**changes}
    monkeypatch.setattr(center,'provider',lambda path:email)
    event = dict(type="email.received", data=dict(email_id=str(uuid4()), to=[INBOX]))
    result=center.receive(req,event)
    assert center.receive(req,event)['tracked']
    with center.database(req) as db:
        return watch._read(db,result['id'])


def test_once(office,monkeypatch):
    req,ident,calls=office
    assert center.index(req)['items'][0]['visit_option']['target']==CLIENT
    assert subscribe(office)['state']=='watching'
    assert not calls
    row=reply(office,monkeypatch)
    assert row.get('confirmation')=='accepted',row.get('visit_note')
    job=req.app.state.calendar_store.get_job(row['job_id'])
    assert job['kind']=='sales_lead' and job['status']=='Scheduled' and not job['approved']
    assert job['contact']=='Pat Example' and job['assigned_employee_ids']==['j']
    assert job['scheduled_date']=='2027-01-05' and job['scheduled_time']=='10:00'
    message,key=calls[0]
    assert message['to']==[CLIENT] and message['cc']==['staff@prioritydoors.com']
    assert '10:00 AM Pacific' in message['text'] and 'terms' not in message['text']
    assert message['thread_headers']['In-Reply-To']=='<customer@example.test>'
    with center.database(req) as db:
        parent=watch._read(db,ident)
        assert parent['state']=='Review' and parent['vendor_onboarding'] and parent['job_id']==job['id']
        assert any(m.get('body')==message['text'] for m in pds_mail_threads.timeline(req,db,parent))
        from app.services.pds_morning_activity import completed
        assert completed(db,NOW-timedelta(hours=1),NOW)['groups'][0]['label']=='Estimating visit'
    assert not reply(office,monkeypatch).get('auto_visit')
    assert len(calls)==1


@pytest.mark.parametrize('bad',[
    {'headers':{'In-Reply-To':'<unrelated@example.test>'}},
    {'authentication':{'dmarc':'fail'}}, {'reply_to':['unknown@example.test']},
    {'headers':{'Auto-Submitted':'auto-replied','In-Reply-To':PARENT}},
    {'text':'Approved.'}, {'text':BODY.replace('Tuesday','Thursday').replace('10 am','1 pm')},
    {'html': '<p>No approval</p>'}, {'created_at':(NOW-timedelta(minutes=5)).isoformat()},
    {'text':BODY+'\nWe need Net 45.'},{'text':BODY+'\nIf that works.'},
    {'from':'fake@example.test'}, {'subject':'Re: Different topic'},
])
def test_holds(office,monkeypatch,bad):
    req,ident,calls=office
    subscribe(office)
    row=reply(office,monkeypatch,**bad)
    assert not row.get('auto_visit') and not calls
    assert len(req.app.state.calendar_store.list_jobs())==1


def test_staff_and_control(office,monkeypatch):
    req,ident,calls=office
    req.state.auth_role='tech'
    with pytest.raises(HTTPException): subscribe(office)
    req.state.auth_role='office_admin'
    with pytest.raises(HTTPException): subscribe(office,confirm=False)
    subscribe(office)
    with pytest.raises(HTTPException): subscribe(office)
    subscribe(office,version=2,enable=False)
    assert not reply(office,monkeypatch).get('auto_visit') and not calls


def test_close_and_delivery(office,monkeypatch):
    req,ident,calls=office
    subscribe(office)
    def uncertain(message,**kw):
        calls.append(message)
        raise TimeoutError()
    monkeypatch.setattr(watch.transport,'send_resend',uncertain)
    row=reply(office,monkeypatch)
    assert row['state']=='Review' and row['job_id'] and row['confirmation']=='check'
    assert not reply(office,monkeypatch).get('auto_visit') and len(calls)==1
    assert len(req.app.state.calendar_store.list_jobs())==2


def test_duplicate_matching_replies(office,monkeypatch):
    req,ident,calls=office
    subscribe(office)
    with ThreadPoolExecutor(2) as executor:
        rows=list(executor.map(lambda i:reply(office,monkeypatch),range(2)))
    assert sum(bool(r.get('auto_visit')) for r in rows)==len(calls)==1
    assert len(req.app.state.calendar_store.list_jobs())==2


@pytest.mark.parametrize('parent,auth,quote,book', [
    (True, {}, False, False), (True, {}, True, True), (False, {}, True, False),
    (False, {'dmarc':'pass'}, False, False), (False, {'dmarc':'pass'}, True, True)])
def test_thread_evidence(office, monkeypatch, parent, auth, quote, book):
    if not parent:
        monkeypatch.setattr(watch, 'sent_reference', lambda sent:'')
    subscribe(office)
    text=BODY + ('\nOn Monday Moses wrote:\n> Please send your site and time for the assessment.' if quote else '')
    row=reply(office, monkeypatch, authentication=auth, text=text)
    assert bool(row.get('auto_visit')) == book, row.get('visit_note')
    assert len(office[2]) == int(book)


def test_message_id_requires_provider_recipient_and_subject(monkeypatch):
    obj=dict(id='receipt',subject=SUBJECT,to=[CLIENT],message_id=PARENT[1:-1])
    monkeypatch.setenv('RESEND_API_KEY','fixture')
    monkeypatch.setattr(watch.requests, 'get', lambda *a,**kw: SimpleNamespace(status_code=200,json=lambda:obj))
    sent=dict(provider_id='receipt',to=[CLIENT],subject=SUBJECT)
    assert watch.sent_reference(sent)==watch.digest(PARENT)
    obj['to']=['stranger@example.test']
    assert not watch.sent_reference(sent)
