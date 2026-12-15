import csv
import io
import json
from decimal import Decimal
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.routers import pds_moses_center as center
from app.services import pds_payroll as pay
from app.services.pds_estimate_replies import reference
from app.services.timecards_store import TimeCardsStore
from test_moses_center_741 import decide
from test_pds_conversation_615 import ctx, Conversation
from test_pds_payroll_712 import card, calc


def intake(req, sender, subject, body, files=()):
    ident=center.store(req,center.Input(sender=sender,subject=subject,body=body),uuid4().hex,files=files,auto_route=True)
    return next(row for row in center.index(req)['items'] if row['id']==ident)


dispatch_subject='Dispatch from Facilities Example for 2951 Example Store'
dispatch_body="""Facilities Example dispatched a Work Order.
Click the links below to accept or decline the work order.
Accept<https://example.officetrax.com/work/accept>
Decline<https://example.officetrax.com/work/decline>
* Trade: Lock
* Priority: Tomorrow - 24 hour response
* NTE: 400.00 USD
* Service location: Example Store
123 Main St
* Problem description: Rear entrance lock sticks.
Tracking notifications are available in the provider portal.
"""


@pytest.mark.parametrize("existing",[False,True])
def test_provider_work_order_review_once(ctx,existing):
    req,job=ctx
    item=intake(req,'desk@example.test',dispatch_subject,dispatch_body)
    assert (item['kind'],item['lane'],item['routing_pending'],item['customer'])==('Service request','Reception',False,'Facilities Example')
    assert item['scope']=='Rear entrance lock sticks.' and item['address']=='123 Main St'
    assert '400' in item['note'] and 'Tomorrow' in item['note']
    saved=decide(req,item,'Save review',accepted_by_office=True)
    assert saved['office_accepted_at'] and not saved['acceptance']
    linked=decide(req,saved,'Approve job',link_work_job_id=job['id'] if existing else '')
    assert linked['job_number'] and (linked['job_id']==job['id'])==existing
    assert req.app.state.calendar_store.get_job(linked['job_id'])['office_notes'].count('400')==1
    with pytest.raises(HTTPException):decide(req,saved,'Approve job')


def test_customer_po_identity_and_signed_copy(ctx):
    req,job=ctx
    subject='PO 415 | 123 Main St | Priority - Rear entry closer'
    ext='Buyer <buyer@example.test>'
    a=intake(req,ext,subject,'Attached is our purchase order.\nCustomer: Example Co\nJobsite: 123 Main St\nScope of work: Rear entry closer')
    assert a['kind']=='Customer purchase order'
    staff='Office <office@prioritydoors.com>'
    b=intake(req,staff,'RE: '+subject,'Morning,\nAttached is the signed PO. Who is a good site contact?\nThanks,\nOffice Staff\nPhone: (555) 555-0123')
    assert b['thread_key']==a['thread_key']
    assert (b['customer'],b['contact'],b['site_contact'],b['phone'],b['scope'])==('Example Co','buyer@example.test','','','Rear entry closer')
    assert b['address']=='123 Main St' and not b['job_id']
    assert [m['direction'] for m in center.conversation(req,b['id'])['messages']]==['Received','Sent']
    first=center.approve_customer_po(req,a['id'],center.CustomerPO(version=a['version'],job_id=job['id'],po_number='415'))
    second=center.approve_customer_po(req,b['id'],center.CustomerPO(version=b['version'],po_number='415',scope=''))
    assert first['job_id']==second['job_id']==job['id']


def test_suppliers_questions_and_archive(ctx):
    req,_=ctx
    item=intake(req,'ship@example.test','Shipment notification','Shipped parts for work order 410. UPS tracking number 123456789012.')
    assert item['kind']=='Shipment'
    question=intake(req,'qa@example.test','Question','Can someone call me?')
    reviewed=decide(req,question,'Resolve')
    assert reviewed['state']=='Resolved' and decide(req,reviewed,'Reopen')['state']=='Review'


@pytest.mark.parametrize('extra,approval',[('Can we get this on the schedule for Monday please.',True),
    ('Please schedule this for Tuesday.',True),('Can we get this on the schedule for Monday if the price changes?',False),
    ('But hold off on work.',False),('If parts are available.',False)])
def test_explicit_approval_with_requested_day(ctx,extra,approval):
    req,_=ctx
    subject='Re: Estimate #RE00421 - Example Co'
    body='Approved RE00421\n'+extra+'\nSent from my iPhone'
    assert reference(subject,body)==('RE00421',approval)
    item=intake(req,'buyer@example.test',subject,body)
    assert (item['kind']=='Estimate approval')==approval
    if approval:
        assert not item['routing_pending']
        reply=center.suggested_reply(item,req)
        assert 'RE00421' in reply and 'availability' in reply


def roster(req):
    people=[dict(id=k,name=n,role='tech',login_user_id='login-'+k) for k,n in
            [('a','Aurelio Example Jr.'),('b','Caleb Example'),('c','Steven Example')]]
    req.app.state.employees_store.list=lambda:people
    return people


@pytest.mark.parametrize('text',['Caleb, Steve, and Aurelio are out today.',
    'Arelio Example Jr., Caleb Example, and Steven Example are out sick today.'])
def test_three_employee_callout(ctx,text):
    req,_=ctx
    people=roster(req)
    chat=Conversation(req)
    review=chat.send(text)
    assert all(p['name'] in review for p in people)
    assert not req.app.state.timeoff_store.list_items()
    assert 'recorded' in chat.send('yes').lower()
    assert {r['employee_id'] for r in req.app.state.timeoff_store.list_items()}=={'a','b','c'}


def test_missing_name_keeps_other_people(ctx):
    req,_=ctx
    roster(req)
    chat=Conversation(req)
    assert 'Unknown' in chat.send('Caleb, Steve, and Unknown are out sick today.')
    reviewed=chat.send('Aurelio Example Jr.')
    assert all(name in reviewed for name in ['Caleb Example','Steven Example','Aurelio Example Jr.'])
    assert not req.app.state.timeoff_store.list_items()


@pytest.mark.parametrize('end,hours',[('13:15',Decimal('5.25')),('13:30',Decimal('5.5'))])
def test_weekend_shift_rate_can_revert(tmp_path,end,hours):
    store=TimeCardsStore(tmp_path)
    c=card(date='2026-12-12',end_time=end)
    store.path.write_text(json.dumps({'items':[c]}))
    actor={'id':'supervisor'}
    store.set_pay_basis(c['id'],'overtime','|',actor)
    row=store.payroll_items()[0]
    totals=calc([row])['totals']
    assert (totals['worked'],totals['regular'],totals['ot'],totals['gross'])==(hours,0,hours,30*hours)
    with pytest.raises(HTTPException):store.set_pay_basis(c['id'],'standard','|',actor)
    store.set_pay_basis(c['id'],'standard',row['pay_basis_version']+'|'+row['updated_at'],actor)
    assert calc(store.payroll_items())['totals']['regular']==hours


def test_premium_preserves_double_time_and_other_shift():
    earlier=card(id='A',start_time='06:00',end_time='09:00')
    later=card(id='B',start_time='09:00',end_time='19:00',pay_basis='overtime')
    t=calc([later,earlier])['totals']
    assert (t['regular'],t['ot'],t['dt'],t['worked'])==(3,9,1,13)


def test_sick_payroll_and_exports(ctx):
    req,_=ctx
    store=req.app.state.timeoff_store
    sick,_=store.record_sick('b','Taylor','2026-12-09','2026-12-09','supervisor',approved=True)
    person=calc([],leave=[sick])
    assert person['totals']['worked']==person['totals']['pto']==0 and person['totals']['sick_days']==1
    store.set_sick_pto(sick['id'],4,sick['updated_at'],'supervisor')
    updated=store.list_items()[0]
    assert updated['pto_history'][0]['previous']==0
    with pytest.raises(HTTPException):store.set_sick_pto(sick['id'],8,sick['updated_at'],'supervisor')
    c=card(id='pto',date='2026-12-09',start_time='',end_time='',use_pto=True,pto_hours=4)
    person=calc([c],leave=[updated])
    assert person['totals']['pto']==person['totals']['used']==4
    for who in ('Taylor',None):
        output=pay.export(dict(start='2026-12-01',end='2027-01-15',people=[person],totals=person['totals']),who)
        rows=list(csv.reader(io.StringIO(output.lstrip('\ufeff'))))
        assert sum('Out sick' in row for row in rows)==1 and '4 PTO hours requested' in output


def test_manual_job_with_customer_po_is_offered_for_link(ctx):
    req,job=ctx
    req.app.state.calendar_store.update_job(job['id'],{'po_number':'513'})
    item=intake(req,'buyer@example.test','PO 513 | 123 Main St | Rear door closer',
                'Attached is our purchase order.\nCustomer: Example Co\nJobsite: 123 Main St\nScope of work: Replace closer.')
    with pytest.raises(HTTPException,match=job['job_number']):
        center.approve_customer_po(req,item['id'],center.CustomerPO(version=item['version'],po_number='513'))
    saved=center.approve_customer_po(req,item['id'],center.CustomerPO(version=item['version'],po_number='513',job_id=job['id']))
    assert saved['job_id']==job['id']


def test_repair_existing_unreviewed_provider_case(ctx):
    req,_=ctx
    item=intake(req,'desk@example.test',dispatch_subject,dispatch_body)
    with center.database(req) as db:
        raw=json.loads(db.execute('SELECT data FROM cases WHERE id=?',(item['id'],)).fetchone()[0])
        db.execute("DELETE FROM intake_updates WHERE name='work-intake-778'")
        raw.update(kind='Shipment',lane='Parts & shipping',scope=dispatch_body,routing_pending=True)
        db.execute('UPDATE cases SET data=? WHERE id=?',(json.dumps(raw),item['id']))
    fixed=next(r for r in center.index(req)['items'] if r['id']==item['id'])
    assert (fixed['kind'],fixed['scope'],fixed['version'])==('Service request','Rear entrance lock sticks.',raw['version']+1)
    assert next(r for r in center.index(req)['items'] if r['id']==item['id'])['version']==fixed['version']


def test_scope_keeps_location_specs_and_distinct_work():
    from app.services.pds_dispatch_scope import concise_scope
    summary='Replace the existing door closer on the rear kitchen 4x9 foot hollow metal door at Example Cafe. Furnish and install one heavy-duty surface-mounted door closer. Remove old closer and install new unit. Adjust closing speed and latching, test door and ensure proper operation.'
    assert concise_scope(summary)=='Replace the door closer on the rear kitchen 4x9 foot hollow metal door at Example Cafe with one heavy-duty surface-mounted door closer. Adjust closing speed and latching, then test operation.'
    distinct='Replace the closer at the kitchen. Install a closer at the lobby. Retain existing arm if compatible.'
    assert concise_scope(distinct)==distinct


@pytest.mark.parametrize('upload',[True,False])
def test_new_dispatch_labeled_po_without_ai(ctx,upload,monkeypatch):
    import asyncio
    from starlette.datastructures import UploadFile
    from app.routers import dispatch_ai
    from test_dispatch_files_708 import pdf
    req,_=ctx
    req.scope={'session':req.session}
    monkeypatch.delenv('OPENAI_API_KEY',raising=False)
    lines=['Purchase order #615','Issued by: Example Co','Jobsite: 204 Example Ave','Estimate number: RE00615',
           'Work requested: Replace the existing closer at the rear door. Install one heavy-duty closer.',
           'NTE: $400','Site instructions: Call before arrival']
    file=UploadFile(io.BytesIO(pdf(lines)),filename='customer.pdf') if upload else None
    result=asyncio.run(dispatch_ai.extract(req,file,'' if upload else '\n'.join(lines),None))
    assert result['fields']=={'customer':'Example Co','address':'204 Example Ave','po_number':'615',
        'estimate_number':'RE00615','job_notes':'Replace the closer at the rear door with one heavy-duty closer.',
        'office_notes':'NTE: $400\nSite instructions: Call before arrival','date':''}


def test_split_shift_pay_matrix():
    """Compare split-shift summaries and per-card lines against a quarter-hour ledger."""
    from itertools import product
    def clock(quarter):
        minutes=5*60+quarter*15
        return f'{minutes//60:02}:{minutes%60:02}'
    for first,second,premium1,premium2 in product(range(1,33),range(1,33),(False,True),(False,True)):
        src=[card(id=str(i),start_time=clock(begin),end_time=clock(end),pay_basis='overtime' if premium else 'standard')
             for i,(begin,end,premium) in enumerate([(0,first,premium1),(first,first+second,premium2)])]
        expected={'regular':0,'ot':0,'dt':0}
        for unit in range(first+second):
            category='dt' if unit>=48 else 'ot' if unit>=32 or (premium1 if unit<first else premium2) else 'regular'
            expected[category]+=Decimal('.25')
        result=calc(src,start='2026-12-07',end='2026-12-07')
        day=result['days'][0]
        assert {k:day[k] for k in expected}==expected,(first,second,premium1,premium2)
        assert sum(c['pay_detail']['gross'] for c in day['cards'])==day['gross']
