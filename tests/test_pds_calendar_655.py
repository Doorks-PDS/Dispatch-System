from datetime import date
from types import SimpleNamespace
from uuid import uuid4
import json

from fastapi import HTTPException
import pytest

from app.routers import pds_calendar_tasks as tasks, pds_scheduling
from app.services import pds_invoice_removal as removal
from app.services.calendar_store import CalendarStore
from app.services.documents_store import DocumentsStore


@pytest.fixture
def ctx(tmp_path, monkeypatch):
    monkeypatch.setenv('DOORKS_DATA_DIR',str(tmp_path))
    users=[dict(id=key,name=key,role=role,active=(key!="Departed")) for key,role in
           [('A','office_admin'),('Tech','tech'),('Lead','lead'),('Hybrid','hybrid'),('Departed','tech')]]
    employees=[dict(id='legacy',name='Former employee',role='tech',status='Active'),
               dict(id='tech-record',name='Tech',role='tech',login_user_id='Tech'),
               dict(id='old',name='Departed',role='tech',login_user_id='Departed')]
    state=SimpleNamespace(data_dir=tmp_path,calendar_store=CalendarStore(tmp_path),documents_store=DocumentsStore(tmp_path),
                          users_store=SimpleNamespace(list_users=lambda:users),employees_store=SimpleNamespace(list=lambda:employees))
    return SimpleNamespace(app=SimpleNamespace(state=state),state=SimpleNamespace(auth_role='office_admin',auth_user=users[0]),session={'active_platform':'pds'})


def test_ticket_crew_roster(ctx):
    picked=pds_scheduling.assignable_staff(ctx,field_only=True)['staff']
    assert {p['id'] for p in picked}=={'tech-record','Lead','Hybrid'}
    assert 'A' in {p['id'] for p in pds_scheduling.assignable_staff(ctx)['staff']}
    store=ctx.app.state.calendar_store
    job=store.create_job(dict(kind='dispatch',date='2026-12-02',customer='Test site',status='Dispatch'))
    store.update_job(job["id"],{"assigned_employee_ids":["old","tech-record"]})
    result=pds_scheduling.assignable_staff(ctx,field_only=True,job_id=job["id"])
    assert result["previous_names"]=={"old":"Departed"}
    assert {p["id"] for p in result["staff"]}=={'tech-record','Lead','Hybrid'}


@pytest.mark.parametrize('repeat',[0,1])
def test_task_deletion_preserves_series_receipt_and_rejects_stale_edits(ctx,repeat):
    key=uuid4()
    payload=tasks.TaskEdit(id=key,date=date(2026,12,2),title='Collect hinges',repeat_months=repeat)
    row=tasks.save(payload,ctx)
    with pytest.raises(HTTPException,match='changed'):
        tasks.delete_task(key,0,ctx)
    ctx.state.auth_role='tech'
    with pytest.raises(HTTPException):
        tasks.delete_task(key,row['revision'],ctx)
    ctx.state.auth_role='office_admin'
    assert tasks.delete_task(key,row['revision'],ctx)['ok']
    assert tasks.delete_task(key,row['revision'],ctx)['ok']
    assert tasks.listing(ctx)['items']==[]
    with pytest.raises(HTTPException,match='deleted'):
        tasks.save(payload,ctx)
    with pytest.raises(HTTPException,match='unavailable'):
        tasks.complete(key,row['revision'],ctx)


@pytest.mark.parametrize('indexed',[False,True])
def test_exact_invoice_removal_and_retry(ctx,indexed):
    s=ctx.app.state
    docs=s.documents_store
    j=s.calendar_store.create_job(dict(kind='dispatch',job_number='ONE',customer='Building',date='2026-12-02',status='Dispatch'))
    j2=s.calendar_store.create_job(dict(kind='dispatch',job_number='TWO',customer='Building',date='2026-12-03',status='Dispatch'))
    for job in (j,j2):s.calendar_store.update_job(job['id'],{'invoice_number':'JS00002'})
    if indexed:
        idx=docs._load()
        idx['items'].append(dict(type='invoice',number='JS00002',filename='JS00002.pdf',job_id=j['id']))
        docs._save(idx)
    for filename in ['JS00002.pdf','JS00003.pdf']:(docs.dir/filename).write_bytes(b'%PDF-test')
    ledger=removal.qb._ledger_path(ctx)
    removal.qb._save(ledger,dict(version=1,items={'JS00002':{'state':'prepared_for_review'},'JS00003':{'state':'prepared_for_review'}}))
    assert removal.remove(ctx,'JS00002.pdf')['ok']
    assert removal.remove(ctx,'JS00002.pdf')['ok']
    assert [d['number'] for d in docs.list_documents()]==['JS00003']
    assert set(removal.qb._load(ledger)['items'])=={'JS00003'}
    assert docs._number_exists(docs._load(),'JS00002')
    assert s.calendar_store.get_job(j['id'])['invoice_number']==('' if indexed else 'JS00002')
    assert s.calendar_store.get_job(j2['id'])['invoice_number']=='JS00002'


@pytest.mark.parametrize('source,state',[('post','queued'),('post','issued'),('post','uncertain'),('post','created'),('check','matched'),('link','confirmed')])
def test_external_invoice_guard(ctx,source,state):
    filename='JS00002.pdf'
    pdf=ctx.app.state.documents_store.dir/filename
    pdf.write_bytes(b'%PDF-test')
    key='invoice:JS00002'
    if source=='post':path,rows=removal.posting.journal(ctx),{key:{'state':state}}
    elif source=='link':path,rows=removal.numbering._links_path(ctx),{key:{'txn':'existing'}}
    else:path,rows=removal.pds_qbwc._path(ctx),{'number_checks':{key:{'state':state}}}
    removal.qb._save(path,{'version':1,'items':rows})
    with pytest.raises(HTTPException) as error:removal.remove(ctx,filename)
    assert error.value.status_code==409 and pdf.is_file()


def test_changed_and_paid_invoice_remain_available(ctx):
    source=ctx.app.state.documents_store.dir/'JS00002.pdf'
    source.write_bytes(b'%PDF-old')
    with pytest.raises(HTTPException,match='changed'):
        removal.remove(ctx,source.name,'a different timestamp')
    ledger=ctx.app.state.data_dir/'accounting_ledger/pds/payments.json'
    ledger.parent.mkdir(parents=True,exist_ok=True)
    ledger.write_text(json.dumps([{'direction':'received','reference_id':'JS00002'}]))
    with pytest.raises(HTTPException,match='received payment'):
        removal.remove(ctx,source.name)
    assert source.is_file()


def test_catalog_pages_skip_only_visible_matches(tmp_path,monkeypatch):
    from app.routers import data
    from test_moses_551_generator_quick_add import request
    rows=[dict(id=str(i),part_number='Plate-'+str(i),price=25,supplier_rate=10,
               catalog_archived=i%5==0) for i in range(60)]
    rows.insert(5,dict(id='other',part_number='Surface closer'))
    catalog=tmp_path/'parts_catalog.json'
    catalog.write_text(json.dumps({'items':rows}))
    monkeypatch.setattr(data,'_parts_path',lambda r:catalog)
    req=request(tmp_path,'office')
    expected=[r['id'] for r in rows if r.get('part_number','').startswith('Plate') and not r.get('catalog_archived')]
    seen=[]
    for offset in (0,25,50):
        page=data.list_parts(req,None,q='plate',limit=25,offset=offset)['items']
        assert all(p['Price']==25 and p['supplier_rate']==10 for p in page)
        seen.extend(p['id'] for p in page)
    assert seen==expected


def test_invoice_owner_and_reference_do_not_overwrite_estimator_or_existing_owner(ctx):
    store=ctx.app.state.calendar_store
    row=store.create_job({'date':'2026-12-02','kind':'dispatch','job_number':'TEST-ONE','customer':'Local','quote_assigned_to':'Estimator'})
    store.assign_invoice_preparer(row['id'],'WRONG JOB','Wrong')
    assert not store.get_job(row['id']).get('invoice_assigned_to')
    store.assign_invoice_preparer(row['id'],'TEST-ONE','Billing office')
    store.assign_invoice_preparer(row['id'],'TEST-ONE','Other sender')
    saved=store.get_job(row['id'])
    assert saved['quote_assigned_to']=='Estimator' and saved['invoice_assigned_to']=='Billing office'


def test_imported_estimate_pdf_review_and_link(ctx):
    from reportlab.pdfgen.canvas import Canvas
    from app.services import pds_external_estimate as external
    from app.routers import document_vault as vault
    row=ctx.app.state.calendar_store.create_job({'date':'2026-12-02','kind':'dispatch','job_number':'TEST-552','customer':'Local'})
    folder,index=vault.paths(ctx,'pds')
    (folder/'attachments').mkdir()
    pdf=Canvas(str(folder/'attachments'/'fixture.pdf'))
    for y,values in [(720,['Item','Description','Qty','Rate','Amount']),(700,['CL','Adjust closer','2','175.00','350.00'])]:
        for x,value in zip([36,110,320,385,465],values):pdf.drawString(x,y,value)
    pdf.save()
    original=dict(id='import',source='external',library_scope='business',document_type='estimate',job_number='TEST-552',attachment='fixture.pdf',document_number='1552')
    vault.write(index,[original])
    read=external.preview(ctx,'import',row['id'])
    assert read['number']=='1552' and len(read['items'])==1
    assert read['items'][0]==dict(code='CL',description='Adjust closer',qty='2',rate='175.00',taxable=None)
    assert not ctx.app.state.documents_store.list_documents()
    assert vault.read(index)==[original]
    another=ctx.app.state.calendar_store.create_job({'date':'2026-12-02','kind':'dispatch','job_number':'OTHER','customer':'Local'})
    with pytest.raises(HTTPException,match='another job'):external.preview(ctx,'import',another['id'])
    ctx.session['active_platform']='sdc'
    with pytest.raises(HTTPException,match='Switch workspace'):external.preview(ctx,'import',row['id'])


def test_imported_scanned_or_missing_original_needs_manual_lines(ctx):
    from app.services import pds_external_estimate as external
    from app.routers import document_vault as vault
    row=ctx.app.state.calendar_store.create_job({'date':'2026-12-02','kind':'dispatch','job_number':'TEST-553','customer':'Local'})
    folder,index=vault.paths(ctx,'pds')
    vault.write(index,[dict(id='scan',source='external',library_scope='business',document_type='estimate',job_number='TEST-553',attachment='scan.jpg')])
    assert external.preview(ctx,'scan',row['id'])['items']==[]
    assert external.fields(dict(description='Part',rate='call vendor',qty=2))['rate'] is None
    assert external.fields(dict(description='No charge',rate=0,qty=1))['rate']=='0'


def test_printable_supplier_po_uses_saved_pdf_without_email_setup(ctx):
    from app.routers import pds_purchase_orders as po
    records,_=po._paths(ctx)
    records.write_text(json.dumps([dict(id='order1',po_number='PO-00655',vendor='Test',total=30,
        line_items=[dict(description='Mounting plate',qty=2,rate=15)])]))
    doc=po.order_pdf('order1',ctx)
    assert doc.body.startswith(b'%PDF') and doc.headers['content-disposition']=='inline; filename="PO-00655.pdf"'
    ctx.session['active_platform']='sdc'
    with pytest.raises(HTTPException):po.order_pdf('order1',ctx)


def test_native_invoice_from_imported_quote_keeps_line_prices_and_source_on_edit(ctx):
    from app.routers import documents,document_vault as vault
    ctx.app.state.require_key=lambda *args:'office_admin'
    store=ctx.app.state.calendar_store
    job=store.create_job(dict(date='2026-12-02',kind='dispatch',customer='Test building',job_number='TEST-555',quote_assigned_to='Estimator'))
    _,idx=vault.paths(ctx,'pds')
    vault.write(idx,[dict(id='qb-estimate',source='external',library_scope='business',document_type='estimate',job_number='TEST-555',document_number='E319')])
    payload=documents.DocCreate(job_id=job['id'],job_number='TEST-555',customer='Test building',work='Replaced the closer.',external_estimate_id='qb-estimate',completed_by='Billing',
        items=[dict(description='Closer',qty=2,rate=150,taxable=True)])
    saved=documents.create_invoice(ctx,payload,None)['doc']
    assert saved['number'].startswith('JS') and saved['external_estimate_number']=='E319' and saved['items']==payload.items
    assert store.get_job(job['id'])['invoice_assigned_to']=='Billing' and store.get_job(job['id'])['quote_assigned_to']=='Estimator'
    newer=payload.model_copy(update={'work':'Replaced and adjusted the closer.','type':'invoice'})
    assert documents.update_document(ctx,saved['filename'],newer,None)['doc']['external_estimate_id']=='qb-estimate'
    assert len(vault.read(idx))==1 and len(ctx.app.state.documents_store.list_documents())==1
