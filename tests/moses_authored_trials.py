"""Run the individually written conversation branches against local Moses chat."""
import argparse
from collections import Counter
import json
from pathlib import Path
import tempfile

import pytest

from moses_conversation_matrix import Dialogue, network_off, ctx
from app.services import pds_schedule_notifications as mail


def check(kind, first, second, directory, monkey, *, approve=False):
    req, _ = ctx.__wrapped__(directory, monkey)
    if kind=='crew':
        from test_pds_office_634 import make_schedule
        from test_moses_schedule_lookup_620 import dispatch
        scheduled=dispatch.__wrapped__((req,None),monkey)
        req,job,other,people,captured=make_schedule(scheduled,monkey)
        d=Dialogue(req,job['id'])
        prompt="Prepare tomorrow's email reminders. Richard "+first+". Alfredo "+second+"."
        preview=d.turn(prompt,'Richard')
        if 'Which stop' in preview['answer']:
            assert job['job_number'] in preview['answer']
            preview=d.turn('1','Alfredo')
        assert preview['task_decision']['approve']=='Yes, save notes'
        result=d.turn('yes','Visit notes saved')
        received={r['employee']:r['text'].lower() for r in result['crew_previews']}
        assert first.lower() in received['Richard Ebert'] and second.lower() in received['Alfredo Lemus']
        assert second.lower() not in received['Richard Ebert'] and first.lower() not in received['Alfredo Lemus']
        d.turn('Cancel this task.','Canceled')
        assert not captured
        return len(d.transcript)
    store = req.app.state.calendar_store
    job = store.list_jobs()[0]
    if kind in ('completion','recommendation'):
        req.state.auth_role='tech'
        req.state.auth_user={'name':'Drew Hill','id':'u-d'}
        if kind=='recommendation':
            job=store.create_job(dict(kind='sales_lead',customer='Trial shop',date='2026-12-05',job_number='1226-38',
                                      assigned_employee_ids=['d'],address='215 Sample St'))
            store.update_job(job['id'],dict(assigned_employee_ids=['d'],status='Scheduled'))
    if kind=='invoice':
        store.update_job(job['id'],dict(status='Complete'))
    d=Dialogue(req,job['id'])
    before=store.list_jobs()
    if kind=='intake':
        d.turn('Create a new job for West Office.', 'address')
        d.turn(first,'service')
        d.turn(second,first,'West Office')
    elif kind in ('completion','recommendation'):
        d.turn('Start a '+kind+' form for job #'+job['job_number']+'.','door')
        d.turn('Storefront door.','time')
        d.turn('8 AM to 10 AM.','recommend' if kind=='recommendation' else 'do on site')
        d.turn(first,'part')
        d.turn(second,job['job_number'],first,'08:00')
    elif kind=='email':
        d.turn('Draft an email to the contact on this ticket.', 'tell the customer')
        if 'the attached scope' in second:
            d.turn(first+' '+second,'PDF')
            assert not mail.history(req,job['id'])['items']
            d.turn('Cancel this task.','Canceled')
            assert store.list_jobs()==before
            return len(d.transcript)
        d.turn(first+' '+second, 'qa@example.com')
        proposals=mail.history(req,job['id'])['items']
        assert len(proposals)==1 and proposals[0]['status']=='pending'
        assert first.lower().rstrip('.') in proposals[0]['message'].lower()
    elif kind=='invoice':
        d.turn('Draft an invoice for job #'+job['job_number']+'. Completed work: '+first+'. Labor hours: 2.',first)
        import re
        corrected=re.search(r'\d+(?:\.\d+)?',second).group()
        d.turn(second,first,corrected,'hour')
    elif kind=='callback':
        d.turn('For job #'+job['job_number']+', add to the job description that '+first+'.',first)
        d.turn('yes',first)
        assert first.casefold() in store.get_job(job['id'])['job_notes'].casefold()
        before=store.list_jobs()
        d.turn('For this job, add to the job description that '+second+'.', first,second)
    elif kind=='estimate':
        d.turn('Prepare an estimate for job #'+job['job_number']+'.','work')
        d.turn(first,'part')
        answer=d.turn(second)['answer'].lower()
        if 'catalog part number and quantity' in answer:
            d.turn('No parts.','technician')
        else:
            assert 'technician' in answer, answer
    else:
        raise ValueError(kind)
    if approve:
        assert store.list_jobs() == before
        d.turn('Confirm.')
        if kind == 'intake':
            new = [j for j in store.list_jobs() if j['customer'] == 'West Office']
            assert len(new) == 1 and new[0]['address'] == first
            assert second.casefold().rstrip('.') in new[0]['job_notes'].casefold()
        elif kind == 'callback':
            notes = store.get_job(job['id'])['job_notes'].casefold()
            assert first.casefold() in notes and second.casefold() in notes
        after = store.list_jobs()
        d.turn('Confirm.')
        assert store.list_jobs() == after
        return len(d.transcript)
    d.turn('Cancel this task.','Canceled')
    assert store.list_jobs()==before
    if kind=='email':
        assert mail.history(req,job['id'])['items'][0]['status']=='rejected'
    return len(d.transcript)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report',type=Path,required=True)
    args=parser.parse_args()
    rows=Path(__file__).with_name('moses_authored_cases.tsv').read_text().splitlines()
    assert len(rows)==len(set(rows)), 'Duplicate trial'
    rows=[row for row in rows if not row.startswith('voice\t')]
    network_off()
    successes=Counter();failures=[];turns=0
    for n,row in enumerate(rows,1):
        kind,a,b=row.split('\t')
        decisions = (False, True) if kind in {'intake','callback'} else (False,)
        for approve in decisions:
            branch = kind + ('_approve' if approve else '')
            try:
                with tempfile.TemporaryDirectory(prefix='moses-dialogue-') as root, pytest.MonkeyPatch.context() as m:
                    turns+=check(kind,a,b,Path(root),m,approve=approve)
                successes[branch]+=1
            except Exception as exc:
                failures.append(dict(line=n,kind=branch,reason=str(exc)[:400]))
    report=dict(cases=sum(successes.values())+len(failures),passed=dict(successes),passed_user_turns=turns,failures=failures)
    args.report.write_text(json.dumps(report,indent=2)+'\n')
    print(report['cases'],'branches;',sum(successes.values()),'passed;',len(failures),'failures.')
    raise SystemExit(1 if failures else 0)

if __name__=='__main__':
    main()
