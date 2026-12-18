"""Durable office correspondence without accidental routing, job edits or accounting writes."""
from concurrent.futures import ThreadPoolExecutor
import json

from fastapi import HTTPException, Response
from pydantic import ValidationError
import pytest

from app.routers import pds_moses_center as center
from app.services import pds_inquiry_jobs as jobs, pds_ticket_mail as mail
from test_pds_conversation_615 import ctx


PO='pds_purchase_orders/records.json'
BILLS='accounting_ledger/pds/bills.json'
RECEIPTS='receipts/receipts.json'


def save(req,path,rows):
    target=req.app.state.data_dir/path
    target.parent.mkdir(parents=True,exist_ok=True)
    target.write_text(json.dumps(rows))
    return target


def message(ident='inbox',**fields):
    return dict(dict(id=ident,version=1,state='Review',kind='Question',channel='Email',scope='Check the storefront',
        subject='Which entrance?',body='Private customer details',sender='desk@office.test',
        original_sender='buyer@client.test',created='2026-12-10',lane='Reception',
        files=[dict(id='source',name='private-attachment.pdf')],history=[]),**fields)


def put(req,*rows):
    with center.database(req) as db:
        db.executemany('INSERT OR REPLACE INTO cases VALUES (?,?,?)',
                       [(r['id'],'mail-'+r['id'],json.dumps(r)) for r in rows])


def case(req,ident='inbox'):
    with center.database(req) as db:
        return json.loads(db.execute('SELECT data FROM cases WHERE id=?',(ident,)).fetchone()[0])


def inspect(req,action,*args):
    response=Response()
    result=action(req,response,*args)
    assert response.headers['cache-control']=='private, no-store'
    return result


def listing(req,job):
    return inspect(req,mail.ticket_mail,job['id'])


def link(req,job=None,version=1,ident='inbox'):
    request=mail.Selection(version=version,detach=True) if not job else mail.Selection(
        version=version,job_id=job['id'],stamp=jobs.ticket_details(job)['stamp'])
    return inspect(req,mail.change,ident,request)


def blocked(status,func,*args):
    with pytest.raises(HTTPException) as caught:
        func(*args)
    assert caught.value.status_code==status


@pytest.fixture
def sites(ctx):
    req,old=ctx
    cal=req.app.state.calendar_store
    a=cal.get_job(old['id'])
    b=cal.create_job(dict(kind='sales_lead',customer=a['customer'],status='Quote',
                          address='99 Example Way',date='2026-12-09',
                          description='Repair the north storefront.',office_notes='Internal details.'))
    put(req,message(reply_job_id=a['id']))
    return req,a,b


def test_prior_draft_only_link_opens_original_without_copying_private_details(sites):
    req,a,b=sites
    original=message(reply_job_id=b['id'],reply_id='draft-one',inbox_folder='Reviewed',
                     office_notes='Internal details.',amount=810.95,body='Sensitive message text.')
    put(req,original)
    assert listing(req,a)['total']==0
    inbox=listing(req,b)
    assert inbox['total']==len(inbox['items'])==1
    mail_item,=inbox['items']
    assert mail_item['id']=='inbox' and mail_item['reply'] and mail_item['via']=='Reply ticket'
    assert mail_item['sender']==original['original_sender'] and mail_item['state']=='Reviewed'
    details=inspect(req,mail.association,'inbox')
    ticket,=details['tickets']
    assert ticket['id']==b['id'] and ticket['address']==b['address']
    assert ticket['description']==b['description'] and ticket['kind']=='sales_lead'
    for private in ('810.95','private-attachment.pdf','Internal details.','Sensitive message text.'):
        assert private not in json.dumps([inbox,details])
    assert inspect(req,mail.source,b['id'],'inbox')['item']['body']==original['body']
    assert case(req)==original


def test_manual_link_swap_and_remove_leave_draft_and_posting_alone(sites):
    req,a,b=sites
    before=message(reply_job_id=a['id'],reply_id='draft-one',reply_owner=req.state.auth_user['id'],
                   state='Approved',order_id='order-one',bill_id='bill-one')
    put(req,before)
    path=save(req,PO,[dict(id='order-one',job_id=a['id'])])
    bill=save(req,BILLS,[dict(id='bill-one',po_id='order-one')])
    calendar=req.app.state.calendar_store.path
    snapshot=[f.read_bytes() for f in (path,bill,calendar)]
    action=link(req,b)
    assert action['version']==2 and action['has_reference'] and action['reply_warning']
    assert {j['id'] for j in action['tickets']}=={a['id'],b['id']}
    assert listing(req,b)['total']==1
    assert listing(req,a)['total']==1
    updated=case(req)
    assert updated['history'][-1]['previous_ticket']==a['id']
    assert updated['history'][-1]['ticket']==b['id']
    assert updated['ticket_override']==b['id']
    assert link(req,b,2)['version']==2
    blocked(409,link,req,None,1)
    assert case(req)==updated
    detached=link(req,None,2)
    assert detached['version']==3 and not detached['has_reference']
    assert listing(req,b)['total']==0 and listing(req,a)['total']==1
    blocked(409,inspect,req,mail.source,b['id'],'inbox')
    blocked(409,link,req,None,3)
    assert all(case(req)[k]==v for k,v in before.items() if k not in ('version','history'))
    assert link(req,b,3)['has_reference'] and listing(req,b)['total']==1
    assert [f.read_bytes() for f in (path,bill,calendar)]==snapshot


def test_independent_reference_cannot_remove_work(sites):
    req,a,b=sites
    put(req,message(job_id=a['id']))
    blocked(409,link,req,None)
    assert link(req,a)['version']==1
    assert len(link(req,b)['tickets'])==2
    assert link(req,None,2)['tickets'][0]['id']==a['id']
    assert case(req)['job_id']==a['id']
    assert listing(req,b)['total']==0 and listing(req,a)['total']==1


def test_race_between_office_decisions_has_one_winner(sites):
    req,a,b=sites
    put(req,message())
    def decide(record):
        try:
            return link(req,record)['version']
        except HTTPException as exc:
            return exc.status_code
    with ThreadPoolExecutor(2) as workers:
        assert sorted(workers.map(decide,[a,b]))==[2,409]
    assert len(case(req)['history'])==1
    assert listing(req,a)['total']+listing(req,b)['total']==1


@pytest.mark.parametrize('field', ['address','contact','customer','customer_id','description','estimate_number','job_number','status','po_number'])
def test_ticket_changed_after_preview(sites,field):
    req,a,b=sites
    store=req.app.state.calendar_store
    data=store._load()
    next(r for r in data['jobs'] if r['id']==b['id'])[field]='Revised'
    store._save(data)
    original=case(req)
    blocked(409,link,req,b)
    assert case(req)==original and listing(req,b)['total']==0


@pytest.mark.parametrize('issue',['tech','office','lead','hybrid','anonymous','wrong_role','sdc','doorks','missing'])
def test_admin_identity_and_platform_checked_on_every_entry(sites,issue):
    req,a,b=sites
    original=case(req)
    if issue in ('sdc','doorks'):
        req.session['active_platform']=issue
    elif issue=='wrong_role':
        req.state.auth_user['role']='tech'
    elif issue=='anonymous':
        req.state.auth_user=None
    elif issue=='missing':
        req.state.auth_user={}
    else:
        req.state.auth_role=issue
    blocked(403,listing,req,a)
    blocked(403,inspect,req,mail.source,a['id'],'inbox')
    blocked(403,inspect,req,mail.association,'inbox')
    blocked(403,link,req,b)
    assert case(req)==original


def test_only_reply_owner_can_repoint(sites):
    req,a,b=sites
    put(req,message(reply_id='draft',reply_owner='other-admin',reply_job_id=a['id']))
    original=case(req)
    blocked(409,link,req,b)
    blocked(409,link,req,None)
    assert case(req)==original


@pytest.mark.parametrize('data',[dict(state='Trash'),dict(state='Spam'),dict(kind='Spam'),
        dict(inbox_folder='Spam'),dict(inbox_folder='Trash'),dict(reply_example=True),dict(platform='sdc')])
def test_excluded_cases_are_not_jump_targets(sites,data):
    req,a,b=sites
    put(req,message(reply_job_id=a['id'],**data))
    assert listing(req,a)['total']==0
    blocked(404,inspect,req,mail.source,a['id'],'inbox')
    blocked(404,inspect,req,mail.association,'inbox')
    blocked(404,link,req,b)
    assert case(req)['version']==1


@pytest.mark.parametrize('issue',['missing','duplicate','deleted_at','platform','archived','trash'])
def test_missing_or_duplicate_ticket_is_not_followed(sites,issue):
    req,a,b=sites
    store=req.app.state.calendar_store
    data=store._load()
    row=next(j for j in data['jobs'] if j['id']==a['id'])
    if issue=='missing':
        data['jobs'].remove(row)
    elif issue=='duplicate':
        data['jobs'].append(dict(row))
    elif issue=='trash':
        row['status']='Trash'
    else:
        row[issue]='sdc' if issue=='platform' else True
    store._save(data)
    blocked(404,listing,req,a)
    blocked(409,inspect,req,mail.source,a['id'],'inbox')
    assert inspect(req,mail.association,'inbox')['missing']
    blocked(409,link,req,a)
    assert link(req,b)['tickets'][0]['id']==b['id']


def test_link_validation(sites):
    req,a,b=sites
    for args in ({},{'job_id':b['id']},{'detach':True,'job_id':a['id']},
                 {'detach':True,'stamp':'f'*64},{'stamp':'d'*64}):
        blocked(422,inspect,req,mail.change,'inbox',mail.Selection(version=1,**args))
    for data in ({'version':'1'}, {'version':0}, {'version':1,'actor':'admin'}, {'version':1,'stamp':'x'}):
        with pytest.raises(ValidationError):
            mail.Selection(**data)
    blocked(404,inspect,req,mail.association,'absent')
    blocked(404,inspect,req,mail.source,a['id'],'absent')
    # Import with an obsolete embedded key must never jump to a different message.
    put(req,message('other',job_id=b['id']))
    with center.database(req) as db:
        db.execute('UPDATE cases SET data=? WHERE id=?',
                   (json.dumps(message('other',job_id=a['id'])),'inbox'))
    assert not listing(req,a)['items'] and listing(req,b)['total']==1
    blocked(404,inspect,req,mail.association,'inbox')
    blocked(404,link,req,b)
    blocked(409,inspect,req,mail.source,a['id'],'other')


def test_approved_job_legacy_reads_never_backfill_or_overwrite(sites):
    req,a,b=sites
    calendar=req.app.state.calendar_store
    raw=calendar._load()
    old=next(r for r in raw['jobs'] if r['id']==a['id'])
    old.update(status='Complete',estimate_number='RE99800',approved=False,approved_at='')
    calendar._save(raw)
    before=calendar.path.read_bytes()
    assert listing(req,a)['total']==1
    assert inspect(req,mail.association,'inbox')['tickets'][0]['id']==a['id']
    assert inspect(req,mail.source,a['id'],'inbox')['item']['id']=='inbox'
    link(req,b)
    assert calendar.path.read_bytes()==before


def test_shipping_and_receipts_are_live_key_joins_without_duplicate_feed_items(sites):
    req,a,b=sites
    put(req,message('shipping',kind='Shipment',state='Approved',order_id='order-one'),
        message('slip',kind='Shipment',order_id='order-one',packing_slip_id='slip-one',job_id=a['id']),
        message('bill',kind='Supplier bill',bill_id='bill-one'),
        message('receipt',kind='Expense receipt',expense_id='receipt-one'),
        message('multiple',job_id=a['id'],reply_job_id=a['id'],order_id='order-one',bill_id='bill-one',expense_id='receipt-one'),
        message('same-number',job_number=a['job_number'],customer=a['customer'],po_number='PO-42'),
        message('legacy',kind='Question',reply_job_id=a['id'],channel='Phone'))
    path=save(req,PO,[dict(id='order-one',po_number='PO-42',job_id=a['id'])])
    bill=save(req,BILLS,[dict(id='bill-one',po_id='order-one')])
    receipt=save(req,RECEIPTS,[dict(id='receipt-one',job_id=a['id'])])
    files=[path,bill,receipt,req.app.state.calendar_store.path]
    prior=[f.read_bytes() for f in files]
    by_id={item['id']:item for item in listing(req,a)['items']}
    assert len(by_id)==listing(req,a)['total']==7
    assert by_id['shipping']['via']=='Purchase order'
    assert by_id['slip']['kind']=='Packing slip'
    assert by_id['bill']['via']=='Supplier bill'
    assert by_id['receipt']['via']=='Receipt'
    assert by_id['legacy']['channel']=='Phone'
    assert 'same-number' not in by_id
    assert not listing(req,b)['items']
    for ident in by_id:
        refs=inspect(req,mail.association,ident)
        assert [row['id'] for row in refs['tickets']]==[a['id']]
        assert inspect(req,mail.source,a['id'],ident)['item']['id']==ident
    assert [f.read_bytes() for f in files]==prior
    save(req,PO,[dict(id='order-one',po_number='PO-42',job_id=b['id'])])
    blocked(409,inspect,req,mail.source,a['id'],'shipping')
    assert inspect(req,mail.source,b['id'],'shipping')['item']['id']=='shipping'
    assert inspect(req,mail.source,b['id'],'bill')['item']['id']=='bill'


@pytest.mark.parametrize('kind,id_field,path',[
    ('Shipment','order_id',PO), ('Expense receipt','expense_id',RECEIPTS), ('Supplier bill','bill_id',BILLS)])
@pytest.mark.parametrize('mode',['deleted','deleted_at','voided_at','archived','archived_at','Void','Voided',
    'Cancelled','Canceled','Archived','Trash','platform','missing','ambiguous','invalid'])
def test_inactive_joins_and_conflicting_records_do_not_link(sites,kind,id_field,path,mode):
    req,a,b=sites
    put(req,message(**{id_field:'row-one'},kind=kind))
    target=dict(id='row-one',job_id=a['id'])
    if mode=='platform':
        target['platform']='sdc'
    elif mode in ('deleted','deleted_at','archived','archived_at','voided_at'):
        target[mode]=True
    else:
        target['status']=mode
    rows=[target]
    if mode=='ambiguous':
        rows.append(dict(target,job_id=b['id']))
    elif mode=='missing':
        rows=[]
    elif mode=='invalid':
        rows={'bad':'data'}
    save(req,path,rows)
    res=listing(req,a)
    assert res['total']==0 and not listing(req,b)['items']
    if mode=='invalid':
        assert res['incomplete']
    assert not inspect(req,mail.association,'inbox')['tickets']
    blocked(409,inspect,req,mail.source,a['id'],'inbox')


@pytest.mark.parametrize('id_field,path',[('expense_id',RECEIPTS),('bill_id',BILLS)])
def test_order_and_record_disagree(sites,id_field,path):
    req,a,b=sites
    put(req,message(**{id_field:'detail'}))
    save(req,PO,[dict(id='order',job_id=a['id'])])
    save(req,path,[dict(id='detail',po_id='order',job_id=b['id'])])
    for job in (a,b):
        assert not listing(req,job)['items']
        blocked(409,inspect,req,mail.source,job['id'],'inbox')
    for data in (dict(job_id=a['id']),dict(po_id='order'),dict(job_id=a['id'],po_id='order')):
        save(req,path,[dict(id='detail',**data)])
        assert listing(req,a)['total']==1


def test_high_volume_mixed_messages_use_stored_ids_only(sites):
    req,a,b=sites
    orders=[]
    messages=[]
    expected={a['id']:set(),b['id']:set()}
    for i in range(600):
        ident=f'record-{i}'
        job=[a,b][i%2]
        order=f'order-{i}'
        orders.append(dict(id=order,job_id=job['id'],po_number='PO-DUPLICATE'))
        fields={'order_id':order,'job_id':job['id'],'reply_job_id':job['id']}
        if i%11==0:
            fields['inbox_folder']='Trash'
        elif i%13==0:
            fields['kind']='Spam'
        elif i%7==0:
            fields={'po_number':'PO-DUPLICATE','customer':job['customer']}
        else:
            expected[job['id']].add(ident)
        messages.append(message(ident,**fields))
    save(req,PO,orders)
    put(req,message(),*messages)
    for job in (a,b):
        rows=listing(req,job)
        ids=expected[job['id']]
        assert len(ids)==rows['total']
        assert {item['id'] for item in rows['items']}==ids
