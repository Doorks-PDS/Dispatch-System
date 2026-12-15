import asyncio
import csv
import io
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from types import SimpleNamespace
from uuid import uuid4
import pytest
from fastapi import HTTPException,Response,UploadFile
from app.routers import doorks_assistant as assistant, platform_layout as layout, pds_purchase_orders as po, pds_scheduling as schedule, receipts
from app.services import pds_approval_orders, pds_field_review, pds_operations_settings as settings, pds_receipt_register as register, pds_week_planner as planner, workspace_editor_chat as editor
from app.services.employees_store import EmployeesStore
from app.services.user_store import UsersStore
from test_pds_conversation_615 import ctx


def ask(req,text):
    return editor.handle(req,assistant.Message(message=text))


def test_concurrent_publish_restore_and_isolation(ctx):
    req,_=ctx
    nav=ask(req,'Create page called Closeout with Invoices and Estimates')['navigation'][0]
    payload=layout.Edit(page=nav['group'],revision=0,layout=nav['proposal'])
    def write(_):
        try:return layout.publish('pds',req,payload)['revision']
        except HTTPException as e:return e.status_code
    with ThreadPoolExecutor(4) as workers:
        assert sorted(workers.map(write,range(4)))==[1,409,409,409]
    assert layout.get_layout('pds',req,Response())['layout'][nav['group']]['boards'][0]['name']=='Closeout'
    assert layout.revert('pds',req,layout.Restore(revision=1,restore=0))['layout']=={}
    assert layout.revert('pds',req,layout.Restore(revision=2,restore=1))['layout'][nav['group']]['boards']
    assert len(layout.history('pds',req)['items'])==4
    with pytest.raises(HTTPException):layout.publish('sdc',req,payload)
    req.session['active_platform']='sdc'
    assert layout.get_layout('sdc',req,Response())['layout']=={}
    req.session['active_platform']='pds'
    req.state.auth_role='tech'
    assert ask(req,'Hide Invoices in the hub layout') is None
    assert layout.get_layout('pds',req,Response())['pages']=={}
    with pytest.raises(HTTPException):layout.revert('pds',req,layout.Restore(revision=3,restore=1))


def test_settings_draft_edit_and_rollback(ctx):
    req,_=ctx
    nav=ask(req,'Change travel buffer to 50 minutes')['navigation'][0]
    assert nav['proposal']==dict(revision=0,key='buffer_minutes',value=50)
    assert settings.read(req)['rules']['buffer_minutes']==30
    schedule.update_operations_settings(req,schedule.OperationsUpdate(revision=0,rules=settings.Rules(buffer_minutes=50)))
    with pytest.raises(HTTPException):settings.save(req,0,settings.Rules())
    schedule.revert_operations(req,schedule.Revert(revision=1,restore=0))
    assert schedule.preview_operations_revision(req,1)['data']['buffer_minutes']==50
    assert settings.read(req)['rules']['buffer_minutes']==30
    assert ask(req,'Show my draft board') is None


def test_staff_intake_recovers_interrupted_save_without_duplicate(ctx,monkeypatch):
    req,_=ctx
    state=req.app.state
    state.employees_store=EmployeesStore(state.data_dir)
    state.users_store=UsersStore(state.data_dir)
    from secrets import token_urlsafe
    payload=schedule.EmployeeIntake(request_id=uuid4(),username="test-crew",name="Crew Sample",role="tech",pin="9123",password=token_urlsafe(22))
    update=state.employees_store.update
    def fail(*args):raise OSError("Interrupted after login creation")
    monkeypatch.setattr(state.employees_store,'update',fail)
    with pytest.raises(OSError):schedule.provision_employee(req,payload)
    monkeypatch.setattr(state.employees_store,'update',update)
    saved=schedule.provision_employee(req,payload)
    assert saved==schedule.provision_employee(req,payload)
    assert len(state.employees_store.list())==len(state.users_store.list_users())==1
    employee=state.employees_store.list()[0]
    assert employee['login_user_id']==state.users_store.list_users()[0]['id']
    assert payload.password not in state.employees_store.path.read_text()
    req.state.auth_role='office'
    with pytest.raises(HTTPException):schedule.provision_employee(req,payload)


def test_field_receipt_upload_retry_export_and_reopen(ctx):
    req,_=ctx
    state=req.app.state
    job=state.calendar_store.list_jobs()[0]
    path,_=po._paths(req)
    po._write(path,[dict(id="po-a",po_number="PO-00120",job_id=job["id"],work_order=job["job_number"],customer=job["customer"])])
    req.headers={'X-Receipt-Request':str(uuid4())}
    req.session['accounting_pin_user']=req.state.auth_user['id']
    def upload(kind='Receipt',amount=15,notes=''):
        return asyncio.run(receipts.create_receipt(req,date='2026-12-14',employee='Installer',vendor='=1+1',amount=amount,
                document_type=kind,po_number='po-00120',job_number=job['job_number'],customer='',card_last4='',receipt_number='',
                notes=notes,category='Parts',stock_reference='',file=UploadFile(io.BytesIO(b'%PDF-QA'),filename='qa.pdf'),
                expense_lines='[{"description":"Part","amount":10,"category":"Materials"},{"description":"Discount","amount":-1}]',x_api_key=None))['item']
    record=upload()
    assert record['id']==upload()['id'] and record['job_id']==job['id'] and record['po_id']=='po-a'
    with pytest.raises(HTTPException,match='different details'):upload(notes='different')
    req.headers['X-Receipt-Request']=str(uuid4())
    slip=upload('Packing Slip',amount=120)
    assert slip['amount']==0 and slip['expense_lines']==[]
    rows=list(csv.DictReader(io.StringIO(receipts.export_expense_lines(req,None).body.decode())))
    assert [r['allocated_amount'] for r in rows]==['10.00','-1.00','6.00']
    assert all(r['id']==record['id'] and r['vendor']=="'=1+1" for r in rows)
    assert sum(float(r['allocated_amount']) for r in rows)==15
    assert set(r['id'] for r in receipts.list_receipts(req,None)['items'])=={record['id'],slip['id']}
    assert (receipts._paths(req)[0]/slip['stored_file']).read_bytes()==b'%PDF-QA'
    with pytest.raises(HTTPException):
        req.state.auth_role='tech'
        receipts.export_expense_lines(req,None)


@pytest.mark.parametrize('auto',[False,True])
def test_receiving_last_of_two_orders_controls_dispatch(ctx,auto):
    req,_=ctx
    store=req.app.state.calendar_store
    job=store.list_jobs()[0]
    store.update_job(job['id'],dict(status='Parts on Order'))
    settings.save(req,0,settings.Rules(release_received_jobs=auto))
    path,_=po._paths(req)
    po._write(path,[dict(id=k,po_number='PO-00'+k,job_id=job['id'],work_order=job['job_number'],customer=job['customer'],quantity=2,status='Ordered') for k in ('10','20')])
    def receive(k,n,key):
        return po.receive_po('pds',k,po.ReceiveInput(quantity=n,request_id=key,reference='Slip '+k),req)
    receive('10',2,'a')
    receive('20',1,'b')
    assert store.get_job(job['id'])['status']=='Parts on Order'
    receive('20',1,'c')
    assert receive('20',1,'c')['duplicate']
    with pytest.raises(HTTPException):receive('20',2,'c')
    assert store.get_job(job['id'])['status']==('Dispatch' if auto else 'Parts on Order')


def test_sales_lead_recommendation_routes_once_and_preserves_later_status(ctx):
    req,_=ctx
    store=req.app.state.calendar_store
    job=store.create_job(dict(kind='sales_lead',status='Sales Lead',date='2026-12-14',customer='Test site'))
    payload=dict(date='2026-12-14',technician_name='Sample Tech',time_in='08:00',time_out='09:00',door_type='Other',
                 form_kind='recommendation',recommendations='Replace guide',ready_to_quote=False)
    record=store.add_completion_form(job['id'],payload,command_id='field-recommendation')
    assert record['ready_to_quote'] and store.get_job(job['id'])['status']=='Quote'
    assert store.add_completion_form(job['id'],payload,command_id='field-recommendation')['id']==record['id']
    store.update_job(job['id'],dict(status='Quote Sent'))
    store.add_completion_form(job['id'],dict(payload,time_out='10:00'),command_id='field-followup')
    assert store.get_job(job['id'])['status']=='Quote Sent'


def test_photo_reads_same_visit_only_and_restricts_other_tech(ctx,monkeypatch):
    req,_=ctx
    store=req.app.state.calendar_store
    job=store.list_jobs()[0]
    form=store.add_completion_form(job['id'],dict(date='2026-12-14',time_in='08:00',time_out='09:00',technician_name='Example',door_type='Other',tech_notes='Top guide rubs'))
    store.add_completion_attachments(job['id'],form['id'],[('guide.jpg',b'example-photo')])
    called=[]
    monkeypatch.setattr(pds_field_review.jesus_vision,'read_image',lambda data,prompt:called.append((data,prompt)) or 'Visible upper guide')
    q=assistant.Message(message='Compare the photos with the notes',job_context=dict(job_id=job['id']))
    out=pds_field_review.chat(req,q)
    assert out['read_only'] and called[0][0]==b'example-photo' and 'Top guide rubs' in called[0][1]
    req.state.auth_role='tech'
    with pytest.raises(HTTPException):pds_field_review.chat(req,q)
    assert len(called)==1


def test_estimate_order_review_is_specific_and_checks_version(ctx,monkeypatch):
    req,_=ctx
    path,_=po._paths(req)
    orders=[]
    for ident,source in [('a',['job','RE00111',0]),('b',['job','RE00222',0]),('c',['other','RE00111',0])]:
        orders.append(dict(id=ident,job_id='job',status='Draft',line_items=json.dumps([dict(estimate_source=json.dumps(source))])))
    po._write(path,orders)
    snap=dict(record_id='a',number='PO-00120',to='supplier@example.test',cc='',vendor='Supply',lines=[['Track','1','2.00']],total='2.00',ship_to='Warehouse')
    monkeypatch.setattr(pds_approval_orders.mail,'_snapshot',lambda *args,**kw:dict(snap))
    result=pds_approval_orders.preview(req,'job','RE00111')
    assert len(result)==1 and result[0]['record_id']=='a'
    snap['total']='3.00'
    with pytest.raises(HTTPException,match='changed'):pds_approval_orders.deliver(req,result[0])
    settings.save(req,0,settings.Rules(offer_po_send=False))
    assert pds_approval_orders.preview(req,'job','RE00111')==[]


def test_crew_size_travel_large_first_hold_and_availability():
    days=['2026-12-14','2026-12-15','2026-12-16','2026-12-17','2026-12-18']
    jobs=[dict(id=str(i),kind='dispatch' if i<4 else 'sales_lead',status='Dispatch' if i<4 else 'Sales Lead',description=desc,address='100 Example, Orange, CA',date='') for i,desc in enumerate([
        '3 person installation · 5 hours','Available Thursday or Friday · 2 hours','small item','1 hour service','Measure','Minor lead'])]
    people=[dict(id=i,name=i,role='tech') for i in 'abcdef']
    profiles={'a':dict(can_lead_crew=True,dispatch_priority='first'),'b':dict(crew_preference='partner_required',partner_id='a')}
    plan=planner.propose(jobs,people,{},profiles,days,{d:set() for d in days})
    row=next(r for r in plan['rows'] if r['job']=='0')
    assert row['staff'][0]=='a' and 'b' in row['staff'] and len(row['staff'])==3 and row['stop']==1
    assert {r['job'] for r in plan['held']}=={'4','5'}
    assert next(r for r in plan['rows'] if r['job']=='1')['day'] in days[3:]
    assert all(r['staff'][0]!='b' for r in plan['rows'])


def test_week_restore_is_atomic_after_later_edits(ctx,monkeypatch):
    req,_=ctx
    monkeypatch.setattr(planner,'office_today',lambda:date(2026,12,13))
    store=req.app.state.calendar_store
    for i in range(2):
        store.create_job(dict(kind='dispatch',status='Dispatch',date='2026-12-11',customer=f'Week test {i}'))
    def approve():
        plan=schedule.week_proposal(req,True)
        picks=[dict(job=r['job'],staff=r['staff'],day=r['day']) for r in plan['rows']]
        schedule.save_week_proposal(req,plan['start'],schedule.WeekApproval(revision=plan['revision'],rows=picks))
        return schedule.scheduled_history(req)['items'][0]
    x=approve()
    assert schedule.undo_week(req,x['id'])=={'restored':2}
    assert all(store.get_job(v['job'])['status']=='Dispatch' for v in x['visits'])
    y=approve()
    store.update_job(y['visits'][1]['job'],dict(office_notes='Customer confirmed another time',description='Customer called'))
    with pytest.raises(HTTPException,match='changed'):schedule.undo_week(req,y['id'])
    assert all(store.get_job(v['job'])['status']=='Scheduled' for v in y['visits'])


def test_profile_versions_keep_original_and_reject_stale_save(ctx):
    req,_=ctx
    state=req.app.state
    state.employees_store=EmployeesStore(state.data_dir)
    emp=state.employees_store.create(dict(name='Crew Profile',role='tech'))
    base=dict(ratings={'Overall experience':8},preferences=['Door repair'],can_lead_crew=True,dispatch_priority='preferred')
    first=schedule.save_skills(emp['id'],schedule.Skills(revision=0,**base),req)
    assert first['revision']==1
    with pytest.raises(HTTPException,match='changed'):
        schedule.save_skills(emp['id'],schedule.Skills(revision=0,**base),req)
    restored=schedule.revert_crew(emp['id'],req,schedule.Revert(revision=1,restore=0))
    assert restored['profile']=={} and len(schedule.crew_history(emp['id'],req)['items'])==3
    assert schedule.crew_version(emp['id'],1,req)['data']['dispatch_priority']=='preferred'


def test_customer_approval_to_supplier_order_and_receiving_round_trip(ctx,monkeypatch):
    from app.routers import pds_moses_center as center
    from app.services import moses_pds_document_email as email,moses_po_delivery as vendor
    from app.services.document_approvals_store import DocumentApprovalsStore
    from test_estimate_replies_757 import received
    req,_=ctx
    state=req.app.state
    state.document_approvals_store=DocumentApprovalsStore(state.data_dir)
    req.state.auth_user['email']='test-office@example.test'
    for key,value in dict(MOSES_PDS_DOCUMENT_SEND_ENABLED='true',MOSES_PO_SEND_ENABLED='true',MOSES_EMAIL_PROVIDER='resend',RESEND_API_KEY='re_test_only').items():
        monkeypatch.setenv(key,value)
    monkeypatch.setattr('app.services.moses_email_transport.send_resend_attachment',lambda *a,**kw:'test-estimate')
    job=state.calendar_store.create_job(dict(kind='dispatch',status='Quote Sent',date='2026-12-14',customer='Sample site',address='1 Test Way',email='buyer@example.test'))
    doc=state.documents_store.create_pdf('estimate',dict(customer='Sample site',address='1 Test Way',job_id=job['id'],work='Replace one guide.',items=[dict(kind='part',code='G1',qty=1,rate=20,description='Guide')]))
    proposal=email.propose(req,'estimate',doc['number'],{'to':'buyer@example.test'})['proposal']
    assert email.decide(req,proposal['id'],True)['sent']
    case=received(req,doc['number'],'buyer@example.test')
    path,_=po._paths(req)
    order=dict(id='materials',po_number='PO-00123',vendor='Guide Supply',vendor_email='supplier@example.test',job_id=job['id'],
               work_order=job['job_number'],customer=job['customer'],quantity=1,total='10.00',status='Draft',ship_to='Warehouse',line_items=json.dumps([dict(description='Guide',rate='10.00',quantity=1,estimate_source=json.dumps([job['id'],doc['number'],0]))]))
    po._write(path,[order])
    plan=center.preview_estimate_approval(req,case['id'])
    assert len(plan['purchase_orders'])==1 and plan['purchase_orders'][0]['total']=='10.00'
    calls=[]
    monkeypatch.setattr(vendor,'_transmit',lambda snap,pdf:calls.append((snap,pdf)) or 'test-supplier')
    payload=center.ApprovalReview(version=case['version'],fingerprint=plan['fingerprint'],send_orders=['materials'])
    saved=center.record_estimate_approval(req,case['id'],payload)
    assert saved['approved_order_sends'][0]['delivery']=='Sent'
    assert calls[0][0]['to']=='supplier@example.test' and calls[0][1].startswith(b'%PDF')
    assert state.calendar_store.get_job(job['id'])['status']=='Parts on Order'
    assert center.send_approved_orders(req,case['id'])['approved_order_sends'][0]['delivery']=='Sent' and len(calls)==1
    po.receive_po('pds','materials',po.ReceiveInput(quantity=1,request_id='received',reference='Slip QA'),req)
    assert state.calendar_store.get_job(job['id'])['status']=='Dispatch'


def test_price_proposal_publish_conflict_and_restore(ctx):
    from app.routers import pricing
    from app.services.pricing_store import PricingStore
    req,_=ctx
    store=PricingStore(req.app.state.project_root)
    req.app.state.pricing_store=store
    original=pricing.get_pricing(req)
    nav=ask(req,'Change trip charge to $222.50')['navigation'][0]
    assert nav['proposal']==dict(revision=0,key='trip',value=222.5)
    assert store.load()['trip']==original['trip']
    payload=pricing.PricingUpdate(**{**original,'trip':222.5,'revision':0})
    assert pricing.update_pricing(payload,req)['revision']==1
    with pytest.raises(HTTPException) as stale:pricing.update_pricing(payload,req)
    assert stale.value.status_code==409
    assert ask(req,'Restore billing settings to version 0')['navigation'][0]['proposal']==dict(revision=1,restore=0)
    pricing.restore_pricing(req,schedule.Revert(revision=1,restore=0))
    assert store.load()['trip']==original['trip'] and store.versions()[-1]['revision']==2
    req.state.auth_role='office'
    with pytest.raises(HTTPException) as denied:pricing.update_pricing(payload,req)
    assert denied.value.status_code==403


def test_receipt_category_legacy_choices_and_reversible_rename(ctx):
    from app.routers import accounting
    req,_=ctx
    req.session['accounting_pin_user']=req.state.auth_user['id']
    receipts._categories_path(req).write_text('["Tools", "Fuel"]')
    assert accounting.add_expense_category(req,dict(previous='Tools',name='Shop tools',revision=0))['revision']==1
    with pytest.raises(HTTPException) as conflict:
        accounting.add_expense_category(req,dict(name='Travel',revision=0))
    assert conflict.value.status_code==409
    assert receipts.past_categories(req,0)['data']['categories']==['Tools','Fuel']
    assert receipts.revert_categories(req,schedule.Revert(revision=1,restore=0))['items']==['Tools','Fuel']
    assert [r['revision'] for r in receipts.category_history(req)['items']]==[2,1,0]


def test_moses_packing_slip_failure_and_tracking_retry(ctx,monkeypatch):
    from app.routers import pds_moses_center as center
    from test_moses_center_741 import row
    req,_=ctx
    req.session['accounting_pin_user']=req.state.auth_user['id']
    path,_=po._paths(req)
    path.write_text(json.dumps([dict(id='local',po_number='PO-00123',vendor='Supplier',total=50,status='Ordered')]))
    case=row(req,'tracking',subject='Shipped',body='Tracking #ABC12345678 PO-00123')
    with center.database(req) as db:
        db.execute('INSERT INTO files VALUES (?,?,?,?)',('slip-1',case['id'],'packing.pdf',b'%PDF-packing-slip'))
    payload=center.TrackingReview(version=case['version'],order_id='local',tracking='ABC12345678',slip_file_id='slip-1')
    with monkeypatch.context() as patch:
        def disk_failure(*args):raise OSError('Disk write interrupted')
        patch.setattr(receipts,'save_moses_receipt',disk_failure)
        with pytest.raises(OSError):center.record_tracking(req,case['id'],payload)
    assert 'tracking_number' not in json.loads(path.read_text())[0]
    updated=center.record_tracking(req,case['id'],payload)
    assert updated['packing_slip_id'] and json.loads(path.read_text())[0]['tracking_number']=='ABC12345678'
    base,index=receipts._paths(req)
    rows=receipts._load(index)
    assert len(rows)==1 and not rows[0]['amount'] and (base/rows[0]['stored_file']).read_bytes()==b'%PDF-packing-slip'


def test_old_customer_po_proof_cannot_be_reused_on_another_number(ctx):
    from app.routers import pds_moses_center as center
    from app.services.pds_quickbooks_bridge import desktop_references
    req,_=ctx
    job=dict(id='job1',po_number='PO-00007',customer_po_confirmed=True,customer_po_cases=['case1'])
    with center.database(req) as db:
        db.execute('INSERT INTO cases VALUES (?,?,?)',('case1','receipt',json.dumps(dict(state='Approved',job_id='job1',po_number='PO-00007'))))
    assert desktop_references(job,{},invoice=True,request=req)['customer_po']=='PO-00007'
    job['po_number']='PO-00009'
    assert desktop_references(job,{},invoice=True,request=req)['customer_po']==''
    assert desktop_references({'po_number':''},{'po_number':'OLD'},invoice=True)['customer_po']==''


def test_employee_chat_preview_resolves_active_names_and_requires_approval(ctx):
    req,_=ctx
    assert 'full name' in ask(req,'Review the crew profile for Drew')['answer']
    nav=ask(req,'Set Drew Hill dispatch priority to first')['navigation'][0]
    assert nav['person']=='d' and nav['proposal']==dict(revision=0,key='dispatch_priority',value='first')
    assert not schedule.read_skills('d',req)['profile'].get('dispatch_priority')
    pairing=ask(req,'Pair Drew Hill with Drew Jones')['navigation'][0]
    assert pairing['proposal']==dict(revision=0,key='partner_id',value='d2')
    assert ask(req,'Add expense category called Shop towels')['navigation'][0]['proposal']=={'name':'Shop towels'}
    req.state.auth_role='tech'
    assert ask(req,'Set Drew Hill dispatch priority to first') is None
