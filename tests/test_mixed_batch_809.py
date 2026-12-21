"""Check the complete review of a mixed office batch, inspecting every simulated delivery."""
import re

import pytest
from fastapi import HTTPException

from app.services import pds_moses_batch as board, pds_billing_outbox as outbox
from test_billing_outbox_809 import ready, invoice, ctx, approve


def add_case(req, people, i):
    calendar = req.app.state.calendar_store
    estimate = i % 3 == 0
    title = f'Site {i:03} Holdings'
    address = f'{i}00 Example Street'
    people.append(dict(id=f'acct{i}',company_name=title,invoice_email=f'ap{i}@example.test',
                       email=f'general{i}@example.test'))
    job = calendar.create_job(dict(customer=title,kind='sales_lead' if estimate else 'dispatch',date=f'2026-12-{i:02}',
                                   address=address,job_number=f'1226-{i:02}'))
    calendar.update_job(job['id'],dict(status='Quote' if estimate else 'Complete',
                                       customer_id=people[-1]['id'],email=f'onsite{i}@example.test'))
    form = dict(technician_name='Field A',door_type='Storefront',date=f'2026-12-{i:02}',
                time_in='10:00',time_out='11:00')
    if estimate:
        form.update(form_kind='recommendation',time_required='2 hours single tech',
                    recommendations=f'Adjust the entry door closer at suite {i:03} and test closing speed.')
    else:
        form.update(form_kind='completion',parts_used='None',
                    tech_notes=f'Adjusted the closer at suite {i:03} and checked the door for proper operation.')
    calendar.add_completion_form(job['id'],form)
    recipient = f'onsite{i}@example.test' if estimate else f'ap{i}@example.test'
    return job['id'], (title, recipient, 'estimate' if estimate else 'invoice')


def test_twenty_separate_pdfs_with_mixed_recipients_and_late_changes(ready,monkeypatch):
    req, job, people, captured = ready
    monkeypatch.setattr(board,'qb_link',lambda *_:None)
    expected = {job['id']:(job['customer'],'ap@example.test','invoice')}
    expected.update(add_case(req,people,i) for i in range(2,21))
    for row in board.rows(req):
        if not row['draft']:
            board.prepare(req,row['kind'],row['job_id'],row['revision'])
    # Freeze a single board view. Opening one PDF must not invalidate the next.
    batch = []
    for row in board.rows(req):
        jid = row['job_id']
        name, to, kind = expected[jid]
        assert row['kind']==kind
        preview = outbox.review(req,kind,jid,row['number'],row['revision'])
        assert (preview['customer'],preview['to'])==(name,[to])
        batch.append(preview)
    assert len(batch)==len({p['number'] for p in batch})==20
    assert not captured
    # Two changes after review must block only the affected deliveries.
    changed = next(p for p in batch if p['customer']=='Site 005 Holdings')
    canceled = next(p for p in batch if p['customer']=='Site 009 Holdings')
    people[4]['invoice_email']='updated@example.test'
    req.app.state.calendar_store.update_job(canceled['job_id'],dict(status='Cancelled'))
    for p in batch:
        if p in (changed,canceled):
            with pytest.raises(HTTPException):
                approve(req,p)
            continue
        assert approve(req,p)['sent']
        msg, filename, pdf, key = captured[-1]
        assert filename==p['filename'] and p['number'] in pdf
        assert msg['to']==p['to'][0] and p['customer'] in pdf
        assert not re.search(r'(?:onsite|general|ap)\d+@example\.test',str(msg.get('cc')))
        assert all(other['customer'] not in pdf for other in batch if other != p)
    for p in batch:
        with pytest.raises(HTTPException):
            approve(req,p)
    assert len(captured)==len({item[3] for item in captured})==18
