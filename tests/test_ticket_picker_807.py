"""Choose a specific site without relying on a repeated account name."""
from types import SimpleNamespace as NS

import pytest
from fastapi import HTTPException

from app.routers import pds_moses_center as center
from app.services import pds_inquiry_jobs as picker, pds_business_mail as mail
from test_center_filing_790 import edit_case
from test_customer_po_756 import req, ticket
from test_moses_center_741 import row, decide
from test_pds_conversation_615 import ctx
from test_pds_reply_drafts_801 import receive


def test_same_sender_scope_and_company_need_a_site_choice():
    for i in range(250):
        sender=f'crew{i}@example.test'
        company=f'Example Facilities {i}'
        leads=[
            dict(id=f'site-{n}',kind='sales_lead',job_number=str(200000+i*2+n),customer=company,
                 email=sender,address=f'{i+34} Example Way, Unit {n}',contact=f'Site {n}',
                 job_notes=f'Front entrance {part}',description='  ',estimate_number=f'RE{i:04}{n}',
                 office_notes='private',invoice_email='private@example.test',status='Quote')
            for n,part in enumerate(('sweep','pivot'))
        ]
        other=[dict(leads[0],id='sdc',platform='sdc'),dict(leads[0],id='old',deleted_at='2026-12-05'),
               dict(leads[0],id='archive',archived=True)]
        order=leads if i%2 else list(reversed(leads))
        request=NS(app=NS(state=NS(calendar_store=NS(list_jobs=lambda:other+order))))
        query=dict(subject='Re: Front entrance pivot',customer=company,sender=sender)
        first,second=picker.matches(request,query)
        assert first['id']=='site-1' and not first['reference_match']
        assert first['description']=='Front entrance pivot' and first['contact']=='Site 1'
        assert first['address']!=second['address'] and first['kind']=='sales_lead'
        assert first['estimate_number']!=second['estimate_number']
        assert 'private' not in str(first)
        assert not picker.current_choice([first,second],first['id'],second['stamp'])
        assert not picker.current_choice([first,first],first['id'],first['stamp'])
        assert picker.current_choice([first,second],first['id'],first['stamp'])
        by_number,=picker.matches(request,dict(query,job_reference=second['job_number']))
        assert by_number['reference_match'] and by_number['id']=='site-0'


@pytest.mark.parametrize('change',[
    dict(address='12 Example Court'),dict(job_notes='new scope'),dict(contact='Other buyer'),
    dict(status='Parts on Order'),dict(po_number='New PO'),dict(estimate_number='RE00117')
])
def test_changed_ticket_requires_fresh_selection(ctx,change):
    request,job=ctx
    inquiry=receive(request,'Re: Job 1126-77','Do you have an update on our repair?')
    initial,=center.related_jobs(request,inquiry['id'])['items']
    request.app.state.calendar_store.update_job(job['id'],change)
    with pytest.raises(HTTPException) as stale:
        decide(request,inquiry,'Draft reply',reply_job_id=job['id'],ticket_stamp=initial['stamp'])
    assert stale.value.status_code==409
    fresh,=center.index(request)['items']
    assert not fresh.get('reply_id') and fresh['version']==inquiry['version']
    updated,=center.related_jobs(request,inquiry['id'])['items']
    manual=center.search_po_jobs(request,job['job_number'])['items'][0]
    assert updated['stamp']==manual['stamp']!=initial['stamp']
    linked=decide(request,fresh,'Draft reply',reply_job_id=job['id'],ticket_stamp=updated['stamp'])
    assert linked['reply_job_id']==job['id'] and 'ticket_stamp' not in linked
    assert mail.load(request,linked['reply_id'])['status']=='draft'
    # Subsequent edits submit the saved record, which already contains the chosen ID.
    assert decide(request,linked,'Save review')['reply_job_id']==job['id']


def test_draft_without_ticket_preserves_separate_manual_choice(ctx):
    request,job=ctx
    inquiry=receive(request,'Re: Job 1126-77','Do you have an update on our repair?')
    assigned=edit_case(request,inquiry,ticket_override=job['id'])
    draft=decide(request,assigned,'Draft reply',reply_job_id='')
    assert draft['ticket_override']==job['id'] and not draft['reply_job_id']


@pytest.mark.parametrize('detach',[True,False])
def test_explicit_reply_link_replaces_previous_choice(ctx,detach):
    request,job=ctx
    inquiry=receive(request,'Re: Job 1126-77','Do you have an update on our repair?')
    updated=edit_case(request,inquiry,**(dict(ticket_detached=True) if detach else dict(ticket_override='prior')))
    current,=center.related_jobs(request,inquiry['id'])['items']
    draft=decide(request,updated,'Draft reply',reply_job_id=job['id'],ticket_stamp=current['stamp'])
    assert draft['reply_job_id']==job['id'] and 'ticket_override' not in draft and 'ticket_detached' not in draft


def test_changed_ticket_blocks_work_order(ctx):
    request,job=ctx
    inquiry=edit_case(request,row(request),kind='Service request',routing_pending=False,address=job['address'])
    original,=center.related_jobs(request,inquiry['id'])['items']
    store=request.app.state.calendar_store
    store.update_job(job['id'],dict(description='Other part at same building.'))
    with pytest.raises(HTTPException) as conflict:
        decide(request,inquiry,'Approve job',link_work_job_id=job['id'],ticket_stamp=original['stamp'])
    assert conflict.value.status_code==409 and not store.get_job(job['id']).get('work_order_cases')
    current,=center.related_jobs(request,inquiry['id'])['items']
    result=decide(request,inquiry,'Approve job',link_work_job_id=job['id'],ticket_stamp=current['stamp'])
    assert result['job_id']==job['id'] and inquiry['id'] in store.get_job(job['id'])['work_order_cases']


def test_po_link_rechecks_selected_ticket_before_applying(req):
    source=ticket(req)
    store=req.app.state.calendar_store
    job=store.create_job(dict(customer='Example Customer',address='123 Test Road',date='2026-12-10',
                               job_number='1226-11',status='Scheduled',contact='Requester'))
    chosen,=center.search_po_jobs(req,'Requester')['items']
    store.update_job(job['id'],{'address':'15 Different Way'})
    def apply(choice):
        return center.approve_customer_po(req,source['id'],center.CustomerPO(
            version=source['version'],job_id=job['id'],po_number=source['po_number'],ticket_stamp=choice['stamp']))
    with pytest.raises(HTTPException) as conflict:
        apply(chosen)
    assert conflict.value.status_code==409 and not store.get_job(job['id'])['po_number']
    latest,=center.search_po_jobs(req,'Different')['items']
    assert apply(latest)['job_id']==job['id']


def test_unreadable_legacy_visit_never_treated_as_appointment():
    job=dict(id='legacy',status='Scheduled',job_number='1226-32',schedule_visits=[dict(date='2099-12-10')])
    assert not picker.ticket_details(job)['scheduled_date']
    job['schedule_visits']=[dict(date='2099-99-99',id='v1',employee_ids=['a'])]
    assert not picker.ticket_details(job)['scheduled_date']
    job['schedule_visits']=[dict(date='2099-12-10',id='v1',employee_ids=['a'])]
    assert picker.ticket_details(job)['scheduled_date']=='2099-12-10'


def test_duplicate_internal_id_never_picks_an_arbitrary_location():
    a=dict(id='same',address='41 Example Way',job_number='1226-17',customer='Fixtures')
    b=dict(a,address='42 Example Way',job_number='1226-18')
    calendar=NS(list_jobs=lambda:[a,b])
    req=NS(app=NS(state=NS(calendar_store=calendar)))
    assert picker.matches(req,dict(customer='Fixtures',job_reference=a['job_number']))==[]
