from datetime import date
import pytest
from fastapi import HTTPException
from app.routers import pds_scheduling as scheduling
from app.services import pds_week_planner as planner
from app.services.pds_invoice_description import _fact_key
from test_pds_conversation_615 import ctx


def test_review_moves_week_atomically_and_preserves_original(ctx,monkeypatch):
    req,_=ctx
    monkeypatch.setattr(planner,'office_today',lambda:date(2026,12,13))
    store=req.app.state.calendar_store
    for i in range(3):
        store.create_job(dict(customer=f'New {i}',date='2026-12-10',kind='dispatch',status='Dispatch',description='Roll-up door repair'))
    plan=scheduling.week_proposal(req,True)
    assert plan['start']==date(2026,12,14) and len(plan['rows'])==3
    assert all(not store.get_job(r['job']).get('assigned_employee_ids') for r in plan['rows'])
    choices=[dict(job=r['job'],staff=r['staff'],day=r['day']) for r in plan['rows']]
    choices[-1]['day']=choices[0]['day']
    def save():
        return scheduling.save_week_proposal(req,plan['start'],scheduling.WeekApproval(revision=plan['revision'],rows=choices))
    with pytest.raises(HTTPException,match='capacity'):save()
    assert all(not store.get_job(r['job']).get('assigned_employee_ids') for r in choices)
    choices[-1]['day']='2026-12-18'
    assert save()=={'scheduled':3}
    changed=store.get_job(choices[-1]['job'])
    h=changed['week_planner_history'][0]
    assert changed['status']=='Scheduled' and h['approved']['day']=='2026-12-18' and h['proposed']['day']!='2026-12-18'
    with pytest.raises(HTTPException,match='changed'):save()
    req.state.auth_role='tech'
    with pytest.raises(HTTPException):scheduling.week_proposal(req,True)


def test_preserve_distinct_field_evidence():
    assert _fact_key('The closer was replaced.')==_fact_key('We replaced the closer.')
    for different in ['The closer was not replaced.','We replaced two closers.','We replaced the rear closer.']:
        assert _fact_key(different)!=_fact_key('We replaced the closer.')


def test_linked_estimate_hours_and_absence(ctx,monkeypatch):
    req,_=ctx
    monkeypatch.setattr(planner,'office_today',lambda:date(2026,12,13))
    state=req.app.state
    job=state.calendar_store.create_job(dict(customer='Site',date='2026-12-10',kind='dispatch',status='Dispatch'))
    state.calendar_store.update_job(job['id'],dict(estimate_number='RE00098'))
    monkeypatch.setattr(state.documents_store,'list_indexed_documents',lambda:[dict(type='estimate',number='RE00098',
        job_id=job['id'],items=[dict(code='CREW',description='Crew labor',qty=7)])])
    state.timeoff_store.create_item(dict(employee_name='Drew Hill',start_date='2026-12-14',end_date='2026-12-14',status='Approved'))
    row=scheduling.week_proposal(req,True)['rows'][0]
    assert row['hours']==7 and row['day']=='2026-12-15' and len(row['staff'])==2
