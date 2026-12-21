from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from fastapi import Response
from app.routers import calendar, pds_moses_center as center, pds_office_reports
from app.services import pds_business_mail as mail, pds_dispatch_reply, pds_mail_threads
from test_moses_center_741 import decide
from test_pds_business_mail_630 import office
from test_pds_conversation_615 import ctx


@pytest.mark.parametrize(('kind','role'), [('dispatch','office'),('sales_lead','office_admin')])
def test_saved_date_changes_reporting_period(ctx,kind,role,monkeypatch):
    req,_=ctx
    req.state.auth_role=role
    store=req.app.state.calendar_store
    job=store.create_job(dict(kind=kind,customer='Test site',date='2026-11-01'))
    saved=store.add_completion_form(job['id'],dict(form_date='2026-12-31',technician_name='Test Tech',door_type='Roll Up',
        time_in='07:00',time_out='09:00',recommendations='Adjust guide',tech_notes='Checked guide'))
    new=calendar.update_completion(req,job['id'],saved['id'],calendar.CompletionUpdate(date='2027-01-02'))['form']
    assert new['created_at']==saved['created_at'] and new['date']=='2027-01-02'
    assert store.get_job(job['id'])['completion_forms'][0]['date']=='2027-01-02'
    assert store.get_job(job['id'])['date']==job['date']
    req.state.auth_role='office_admin'
    from report_pin_fixture import unlock_reports
    unlock_reports(req, monkeypatch)
    req.app.state.timecards_store=SimpleNamespace(list=lambda **kw:[])
    def ids(month):
        return [f['id'] for j in pds_office_reports.rollup_month(req,Response(),month)['jobs'] for f in j['completion_forms']]
    assert saved['id'] not in ids('2026-12') and ids('2027-01').count(saved['id'])==1
    again=calendar.update_completion(req,job['id'],saved['id'],calendar.CompletionUpdate(tech_notes='Updated'))['form']
    assert again['date']==new['date']


def test_forward_reply_uses_original_thread_and_preserves_edits(office):
    req,out=office
    req.state.auth_user['email']='reviewer@example.test'
    body=('From: Customer, Sam <customer@example.test>\nSent: Friday morning\nTo: reception@prioritydoors.com\n'
          'Cc: Coworker, Alex <alex@example.test>; Other <other@example.test>\nBcc: private@example.test\n'
          'Subject: Front Door!\n\nThe bottom latch is broken.\nCc: noise@example.test')
    ident=center.store(req,center.Input(sender='reviewer@example.test',subject='FW: Re: Fwd: Front Door!',body=body),'unique',
        mail=dict(mail_to=['moses@prioritydoors.com'],mail_cc=['forward-only@example.test']))
    row=center.index(req)['items'][0]
    ticket=decide(req,row,'Draft reply')
    assert not ticket['owner']
    draft=mail.load(req,ticket['reply_id'])
    assert draft['to']==['customer@example.test'] and draft['subject']=='Re: Front Door!'
    expected={'alex@example.test','other@example.test','reviewer@example.test','reception@prioritydoors.com'}
    assert set(draft['cc'])==expected
    text='I’ll check on the latch and get back to you.'
    def save(draft,cc):
        return mail.save(req,draft['id'],mail.Draft(version=draft['version'],to=draft['to'][0],cc=cc,subject=draft['subject'],body=text))
    draft=save(draft,'one@example.test')
    assert mail.load(req,draft['id'])['cc']==['one@example.test']
    assert set(center.original_recipients(req,ident)['cc'])==expected
    draft=save(draft,'')
    assert draft['cc']==[] and text in draft['body']
    assert center.index(req)['items'][0]['reply_status']=='draft'
    assert mail.submit(req,draft['id'],draft['version'])['status']=='submitted'
    assert not out[0].get('cc') and text in out[0]['text']


def test_direct_envelope_and_quoted_ids():
    row=dict(sender='client@example.test',contact='client@example.test',subject='Re: Re: West gate',body='Hello',
             **pds_mail_threads.envelope(dict(to=['client@example.test','moses@prioritydoors.com'],headers={'Cc':'pm@example.test'})))
    assert pds_mail_threads.reply_defaults(row,'office@example.test')['cc']==['pm@example.test','reception@prioritydoors.com','office@example.test']
    row.update(subject='FW: West gate',sender='office@example.test',body='From: Client <client@example.test>\nMessage-ID: <original@example.test>\n\nHello',mail_id='<outer@example.test>')
    assert pds_mail_threads.reply_headers(row,['client@example.test'])['In-Reply-To']=='<original@example.test>'
    assert not pds_mail_threads.reply_headers(row,['someone@example.test'])


def test_schedule_window_checks_visits_leave_and_weekends(ctx,monkeypatch):
    req,_=ctx
    stamp=datetime(2026,12,11,9,tzinfo=ZoneInfo('America/Los_Angeles'))
    monkeypatch.setattr('app.routers.pds_scheduling.visit_roster',lambda r:[dict(role='tech',id='tech',name='Test Tech')])
    jobs=[dict(id='job',kind='dispatch',status='Scheduled',date='2026-12-11',assigned_employee_ids=['tech'])]
    req.app.state.calendar_store=SimpleNamespace(list_jobs=lambda:jobs)
    leave=[]
    req.app.state.timeoff_store=SimpleNamespace(list_items=lambda **kwargs:leave)
    window=lambda:pds_dispatch_reply.service_window(req,stamp)
    assert 'early next week' in window()
    leave.append(dict(start_date='2026-12-14',end_date='2026-12-15',employee_id='tech'))
    assert 'middle of next week' in window()
    jobs[0]['schedule_visits']=[dict(id='v2',date='2026-12-16',employee_ids=[])]
    assert 'end of next week' in window()
    jobs.clear()
    assert 'today' in window()
    assert 'quickest' in pds_dispatch_reply.service_reply(req,dict(scope='Emergency: cannot secure the door.'))
