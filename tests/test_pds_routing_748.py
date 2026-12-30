"""Exercise the shared inbox, ticket links, tax review and crew descriptions."""
import json
from uuid import uuid4

from fastapi import HTTPException
import pytest

from app.routers import pds_moses_center as center
from app.routers.documents import generate_description_from_data
from app.services import pds_tax_cities as cities
from app.services.pricing_store import PricingStore
from test_moses_center_741 import ctx, decide
from test_pds_tracker_683 import BASE, client, confirmed, ready


@pytest.mark.parametrize(('action','status','day'), [
    ('Approve job','Dispatch',''),('Approve schedule','Scheduled','2026-12-14'),
    ('Approve parts order','Parts on Order',''),('Approve lead','Sales Lead',''),
])
def test_unified_requires_approval_for_work(ctx, monkeypatch, action, status, day):
    req,_=ctx
    req.state.auth_role='office_admin'
    req.session['active_platform']='pds'
    monkeypatch.setenv('PDS_INBOUND_MOSES','intake@example.test')
    monkeypatch.setattr(center,'provider',lambda _:dict(subject='Please schedule a visit',
                        text='Company: Test Co\nPlease send a tech to 12 Example Way.', **{'from':'office@example.test'}))
    event=dict(type='email.received',data=dict(email_id=str(uuid4()),to=None,received_for=['intake@example.test']))
    initial_jobs=req.app.state.calendar_store.list_jobs()
    center.receive(req,event)
    center.receive(req,event)
    row,=center.index(req)['items']
    assert center.open_inquiries(req)=={'total':1,'items':[{'id':row['id'],'subject':row['subject']}]}
    assert row['routing_pending'] and row['suggested_work']=='Schedule'
    with pytest.raises(HTTPException) as exc:
        decide(req,row,action,schedule_day=day or None)
    assert exc.value.status_code==409 and req.app.state.calendar_store.list_jobs()==initial_jobs
    routed=decide(req,row,'Approve routing')
    assert center.open_inquiries(req)=={'total':0,'items':[]}
    approved=decide(req,routed,action,schedule_day=day or None)
    job=req.app.state.calendar_store.get_job(approved['job_id'])
    assert (job['date'],job['status'])==(day,status)
    with pytest.raises(HTTPException):
        decide(req,routed,action,schedule_day=day or None)
    assert len(req.app.state.calendar_store.list_jobs())==len(initial_jobs)+1


def test_recommendations_on_unreviewed_older_delivery(ctx,monkeypatch):
    req,_=ctx
    req.state.auth_role='office_admin'
    req.session['active_platform']='pds'
    monkeypatch.setenv('PDS_INBOUND_MOSES','intake@example.test')
    for lane in ('RECEPTION','ACCOUNTING'):
        monkeypatch.delenv('PDS_INBOUND_'+lane,raising=False)
    case=center.Input(subject='FW: Test supplier bill 1001',sender='office@example.test',body='PO 00006')
    ident=center.store(req,case,str(uuid4()))
    with center.database(req) as db:
        old=json.loads(db.execute('SELECT data FROM cases WHERE id=?',(ident,)).fetchone()[0])
        old.pop('routing_pending')
        old.update(kind='Question',bill_number='',po_number='',lane='Reception')
        db.execute('UPDATE cases SET data=? WHERE id=?',(json.dumps(old),ident))
    row,=center.index(req)['items']
    assert (row['kind'],row['lane'],row['po_number'],row['bill_number'])==('Supplier bill','Accounting','00006','1001')
    assert row['routing_pending'] and center.index(req)['items']==[row]
    req.session['accounting_pin_user']=req.state.auth_user['id']
    with pytest.raises(HTTPException) as e:
        center.record_bill(req,ident,center.BillReview(version=row['version'],order_id='po',bill_number='1001',amount='11',bill_date='2026-12-10'))
    assert e.value.status_code==409
    moved=decide(req,row,'Approve routing',kind='Shipment')
    assert not moved['routing_pending'] and moved['history'][-1]['action']=='Routed to Parts & shipping'
    assert center.classify(case.model_copy(update={'subject':'Shipment confirmation · invoice #103'}),'')['kind']=='Shipment'


def test_native_ticket_customer_link(client,ready):
    number,_=confirmed(client,ready,'invoice')
    path=BASE+'/tracker/'+number+'/billing-customer'
    customer=ready[1]['id']
    assert client.get(BASE+'/tracker').json()['billing_customers']
    assert client.put(path,json={'customer_id':'missing'}).status_code==409
    assert client.put(path,json={'customer_id':customer}).is_success
    row=next(r for r in client.get(BASE+'/tracker').json()['invoices'] if r['number']==number)
    assert row['customer_id']==customer
    assert not client.put(BASE+'/tracker/JS00999/billing-customer',json={'customer_id':customer}).is_success


def test_jobsite_rates_and_zero_tax_review(tmp_path):
    store=PricingStore.__new__(PricingStore)
    store.path=tmp_path/'rates.json'
    store.path.write_text(json.dumps(dict(tax_cities=[dict(city='Custom',rate=9.0)])))
    rates={r['city']:r['rate'] for r in store.load()['tax_cities']}
    assert [rates[c] for c in ('Valley Center','Carlsbad','San Diego','Escondido','Custom')]==[7.75,7.75,7.75,8.75,9.]
    known={c.casefold():c for c in rates}
    for address,city in [('Tenant\n11 Example Ave\nsAn DieGo, 92101','San Diego'),('12 Test Rd Escondido','Escondido'),
                         ('Tenant, 15 Oak St, CARLSBAD, CA, 92008','Carlsbad'),('Valley Center','Valley Center')]:
        assert cities.city_for(address,known)==city
    base=dict(city='',address='',kind='Accounts receivable',number='123',customer='Customer',rate='',status='')
    for tax,expected in [('0.00','No tax recorded'),('1.00',cities.REVIEW),('',cities.REVIEW)]:
        row=dict(base,ar_billed_tax=tax)
        cities.classify(row,known,{})
        assert row['city']==expected and row['ar_billed_tax']==tax
        assert bool(row.get('city_review_id'))==(expected==cities.REVIEW)


def test_two_technicians_one_description():
    forms=[dict(door_id='D1',door_location=loc,door_type='Automatic Door',tech_notes=note,recommendations=scope,
                form_date='2026-12-03',time_in='08:00',time_out='10:00',technician_name=tech)
           for loc,note,scope,tech in [('Front office','Replaced the closer.','Replace the guide.','Tech A'),
                                       ('Lobby','Adjusted latch speed.','Replace the roller.','Tech B')]]
    for kind,one,two in [('invoice','closer','latch speed'),('estimate','guide','roller')]:
        text=generate_description_from_data(dict(doc_type=kind,completion_forms=forms))
        paragraphs=[p.lower() for p in text.split('\n\n') if one in p.lower() or two in p.lower()]
        assert len(paragraphs)==1 and all(fact in paragraphs[0] for fact in (one,two))


def test_estimate_editor_recovery_on_both_boards(ctx):
    from app.routers import pds_purchase_orders as editors
    from app.services.pds_document_routing import personal_board
    from app.services.pds_estimate_editor_drafts import board_rows
    req,job=ctx
    req.state.auth_role='office_admin'
    jobs={job['id']:job}
    context=json.dumps(['estimate',None,job['id'],None,None],separators=(',',':'))
    content=dict(type='estimate',values={'doc_customer':'Example Offices','doc_work':'Replace the closer.\n'*25+'Check the strike.'},
                 items=[dict(description='Closer',qty=2,rate=90)])
    saved=editors.save_editor_copy(context,editors.EditorCopy(content=content),req)
    def cards():
        return board_rows(req,jobs)
    own,=cards()
    assert own['context']==context and own['title']==content['values']['doc_work']
    board=dict(rows=[],other_drafts=[own])
    assert personal_board(req,board,[],jobs)['other_drafts']==[own]
    req.state.auth_user={'id':'second','name':'Second User'}
    shared,=cards()
    assert shared['created_by_id']==own['created_by_id'] and not shared['context']
    assert len(shared['title'])<=400 and shared['title'].endswith('…') and 'Check the strike.' not in shared['title']
    assert not personal_board(req,dict(rows=[],other_drafts=[shared]),[],jobs)['other_drafts']
    req.state.auth_user={'id':own['created_by_id'],'name':own['created_by']}
    path=editors._editor_path(req,context)
    path.write_text(json.dumps(dict(content=content,version=saved['version'])))
    legacy,=cards()
    assert legacy['id']==own['id'] and legacy['context']==context
    assert editors.get_editor_copy(legacy['context'],req)['content']['items']==content['items']
    editors.save_editor_copy(context,editors.EditorCopy(content=None,version=saved['version']),req)
    assert cards()==[]


def test_link_existing_bill_requires_review_and_preserves_bill(ctx,monkeypatch):
    from app.routers import accounting_ledger as ledger
    req,_=ctx
    req.state.auth_role='office_admin'
    req.session.update(active_platform='pds',accounting_pin_user=req.state.auth_user['id'])
    bill=dict(id='bill-1',bill_number='1001',po_number='00006')
    monkeypatch.setattr(ledger,'listing',lambda *args: {'items':[bill.copy()]})
    ident=center.store(req,center.Input(sender='vendor@example.test',subject='Supplier bill 1001',body='PO 00006'),'bill-test',auto_route=True)
    row,=center.index(req)['items']
    def link(case):
        return center.link_bill(req,ident,center.ExistingBill(version=case['version'],bill_id='bill-1'))
    with pytest.raises(HTTPException):link(row)
    routed=decide(req,row,'Approve routing')
    result=link(routed)
    assert (result['state'],result['bill_id'],result['po_number'])==('Approved','bill-1','00006')
    with pytest.raises(HTTPException):link(routed)


def test_attachment_prefills_approved_dispatch(ctx):
    req,_=ctx
    req.state.auth_role='office_admin'
    req.session['active_platform']='pds'
    case=center.Input(sender='office@example.test',subject='Work order',body='See attached work order.')
    text=b'Company: Example Co\nSite address: 12 Example Rd, Suite 10\nSite contact: Test Person\nPhone: 555-010-0100\nRequested work: Repair the rear closer\nPO: P1234'
    ident=center.store(req,case,'work-attachment',[('order.txt',text)],auto_route=True)
    row,=center.index(req)['items']
    assert row['routing_pending'] and row['id']==ident
    routed=decide(req,row,'Approve routing')
    approved=decide(req,routed,'Approve job')
    job=req.app.state.calendar_store.get_job(approved['job_id'])
    assert (job['customer'],job['description'],job['po_number'],job['phone'],job['contact'])==('Example Co','Repair the rear closer','P1234','555-010-0100','Test Person')
    assert job['address']=='12 Example Rd, Suite 10' and not job['date']
