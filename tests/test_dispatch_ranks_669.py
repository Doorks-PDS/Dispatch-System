import pytest
from fastapi import HTTPException
from app.services import pds_dispatch_ranks as ranks
from test_pds_conversation_615 import ctx,Conversation


def test_competing_jobs_and_chat(ctx):
    req,_=ctx
    staff=req.app.state.employees_store.list()
    staff[0]['scheduling_profile']={'ratings':{'Automatic Door':10,'Roll Up':5}}
    staff[1]['role']='hybrid'
    jobs=[req.app.state.calendar_store.create_job({'customer':name,'description':desc,'date':'2026-12-07'})
          for name,desc in [('Auto site','Automatic sliding door is stuck'),('Dock site','RSD stuck')]]
    for j in jobs:ranks.save(req,j['id'],['d','d2'],[])
    ask=Conversation(req)
    assert 'date' in ask.send('Show me dispatch rankings').lower()
    ans=ask.send('2026-12-07')
    assert 'Auto site · Tech D.H.' in ans and 'Dock site · Hybrid D.J.' in ans,ans
    assert all(not req.app.state.calendar_store.get_job(j['id']).get('assigned_employee_ids') for j in jobs)
    with pytest.raises(HTTPException):ranks.save(req,jobs[0]['id'],['d2'],[])
    with pytest.raises(HTTPException):ranks.save(req,jobs[0]['id'],['j'],['d','d2'])
    booked=req.app.state.calendar_store.create_job({'customer':'Booked','date':'2026-12-07'})
    req.app.state.calendar_store.update_job(booked['id'],{'status':'Scheduled','assigned_employee_ids':['d']})
    req.app.state.timeoff_store.create_item({'employee_name':'Drew Jones','start_date':'2026-12-07','end_date':'2026-12-07','status':'Approved'})
    assert all(not row['choice'] for row in ranks.suggest(req,'2026-12-07'))
    req.state.auth_role='office'
    assert ranks.preferences(req,jobs[0]['id'])['ranked']==['d','d2']
    for role in ('tech','lead','hybrid'):
        req.state.auth_role=role
        with pytest.raises(HTTPException) as exc:ranks.preferences(req,jobs[0]['id'])
        assert exc.value.status_code==403
        with pytest.raises(HTTPException):ranks.suggest(req,'2026-12-07')


def test_job_scope_breaks_door_skill_tie_then_overall(ctx):
    req,_=ctx
    staff=req.app.state.employees_store.list()
    staff[0]['scheduling_profile']={'ratings':{'Overall experience':9,'Troubleshooting':3}}
    staff[1]['scheduling_profile']={'ratings':{'Overall experience':6,'Troubleshooting':9}}
    job=req.app.state.calendar_store.create_job({'customer':'Test','description':'Diagnose binding','date':'2026-12-07'})
    def suggestion():
        return next(row['choice']['label'] for row in ranks.suggest(req,'2026-12-07') if row['job_id']==job['id'])
    assert suggestion()==ranks.label(staff[1])
    req.app.state.calendar_store.update_job(job['id'],{'description':'Site visit'})
    assert suggestion()==ranks.label(staff[0])


def test_crew_and_office_privacy(ctx):
    req,job=ctx
    req.state.auth_role='office'
    ref=req.app.state.calendar_store.create_job({'customer':'Crew test','description':'Door service','date':'2026-12-07'})
    jid=ref['id']
    ranks.save(req,jid,['d'],[],3,1)
    suggestion=next(r for r in ranks.suggest(req,'2026-12-07') if r['job_id']==jid)
    assert suggestion['crew_size']==3 and suggestion['choice']['helpers']==['Drew Jones'] and suggestion['choice']['shortfall']==1
    assert not req.app.state.calendar_store.get_job(jid).get('assigned_employee_ids')
    with pytest.raises(HTTPException) as stale:ranks.save(req,jid,['d'],['d'],2,1)
    assert stale.value.status_code==409
    ranks.save(req,jid,[],['d'],1,3)
    ranks.initial(req,jid,dict(ranked=['d'],crew_size=3))
    assert ranks.preferences(req,jid)['crew_size']==1
    for role in ('tech','lead','hybrid'):
        req.state.auth_role=role
        with pytest.raises(HTTPException) as denied:ranks.save(req,jid,[],[],2,1)
        assert denied.value.status_code==403
