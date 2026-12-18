from types import SimpleNamespace as NS
from uuid import uuid4
from xml.etree import ElementTree as ET

import pytest
from app.services import pds_desktop_stock as stock, pds_native_purchase_orders as native
from app.routers import pds_purchase_orders as po, data, pds_van_stock as van


@pytest.fixture
def site(tmp_path,monkeypatch):
    req=NS(app=NS(state=NS(data_dir=tmp_path,project_root=tmp_path)),state=NS(auth_role='office_admin',
        auth_user=dict(id='office',name='Office')),session=dict(active_platform='pds'))
    record=dict(username='test',file='file',company='sample')
    scope=stock.directory.company_scope(record)
    with stock.directory.connection(req) as db:
        db.execute("INSERT INTO links VALUES(?,?,?,?,?,?)",(scope,'parts','a','QB-A','office','today'))
    catalog={'a':dict(id='a',part_number='A-1',description='Closer',min_stock=1)}
    monkeypatch.setattr(stock.delivery,'stock_catalog',lambda r:catalog)
    monkeypatch.setattr(van,'_parts',lambda r:catalog)
    monkeypatch.setattr(van,'_people',lambda r:{'tech':dict(name='Test Tech',id='tech',role='tech')})
    def refresh(n,full=False):
        xml=ET.fromstring(f"""<QBXML><QBXMLMsgsRs><PurchaseOrderQueryRs requestID="ap-1" statusCode="0">
        <PurchaseOrderRet><TxnID>order</TxnID><RefNumber>101</RefNumber><TxnDate>2026-12-01</TxnDate>
        <TotalAmount>80</TotalAmount><IsFullyReceived>{str(full).lower()}</IsFullyReceived>
        <VendorRef><ListID>V</ListID><FullName>Store</FullName></VendorRef>
        <PurchaseOrderLineRet><ItemRef><ListID>QB-A</ListID></ItemRef><Quantity>8</Quantity>
        <ReceivedQuantity>{n}</ReceivedQuantity></PurchaseOrderLineRet></PurchaseOrderRet>
        </PurchaseOrderQueryRs></QBXMLMsgsRs></QBXML>""")
        session={}
        native.start(session)
        native.consume(req,record,session,xml)
        assert not record.get('stock_sync_error')
    return req,refresh


def test_desktop_to_van_to_completion(site):
    r,sync=site
    sync(0)
    sync(3)
    sync(3)
    assert data._pds_stock_balances(r)=={'a':3}
    sync(8,True)
    sync(8,True)
    assert data._pds_stock_balances(r)=={'a':8}
    van.set_up_van(van.VanSetup(employee_id='tech'),r)
    move=van.Movement(employee_id='tech',part_id='a',quantity=5,movement='load',reason='restock',request_id='warehouse-load')
    van.movement(move,r)
    van.movement(move,r)
    r.app.state.calendar_store=NS(get_job=lambda j:dict(completion_forms=[dict(id='form',technician_name='Test Tech',
            parts_used='Van stock used: 2 × Closer [a]')]))
    use=van.CompletionUsage(job_id='job',form_id='form',employee_id='tech',part_id='a',quantity=2)
    assert van.completion_usage(use,r)['van_quantity']==3
    assert van.completion_usage(use,r)['duplicate']
    assert data._pds_stock_balances(r)=={'a':3}


def test_existing_then_adjustment(site):
    r,sync=site
    sync(3)
    assert not data._pds_stock_balances(r)
    sync(8,True)
    assert data._pds_stock_balances(r)=={'a':5}
    sync(1)
    assert data._pds_stock_balances(r)=={'a':5}
    assert 'decreased' in po._read(stock.path(r),{})['review'][0]['reason']


def test_linked_doorks_then_desktop(site,monkeypatch):
    r,sync=site
    order=dict(id='local',po_number='PO-00001',vendor='Store',status='Ordered',
        line_items=[dict(quantity=8,item='A-1',part_id='a')])
    path=po._paths(r)[0]
    po._write(path,[order])
    monkeypatch.setattr(stock.refs,'receipts',lambda *_:{'supplier_po:PO-00001':{'txn':'order'}})
    sync(0)
    key=stock.delivery.view(order,[])[0][0]['key']
    delivery=po.Delivery(request_id=uuid4(),lines=[dict(key=key,quantity=3,stock=True)])
    po.receive_lines('local',delivery,r)
    sync(3)
    assert data._pds_stock_balances(r)=={'a':3}
    sync(8,True)
    assert data._pds_stock_balances(r)=={'a':8}
    assert po._read(path,[])[0]['status']=='Received'
    assert len(po._receive_events(r,'pds'))==2


@pytest.mark.parametrize('change',[dict(closed=True),dict(grouped=True),dict(unit='Case'),dict(received='3.2'),
                                   dict(received='10'),dict(item_id=''),dict(received='NaN')])
def test_invalid_delivery(change):
    line=dict(item_id='a',quantity=8,received=3)
    line.update(change)
    with pytest.raises(ValueError):
        stock.targets(dict(lines=[line],status='Partially received'))


def test_three_line_split_and_final_carton():
    # Anonymous quantities from a partial receipt. The first line is still outstanding.
    catalog={p:dict(id=p,part_number=p) for p in 'ABC'}
    parts={p:[p] for p in catalog}
    order=dict(id='local',status='Ordered',po_number='TEST',line_items=[
        dict(part_id=p,quantity=q,item=p) for p,q in zip('ABC',[1,2,5])])
    remote=dict(id='external',status='Partially received',supplier='Store',po_number='999',
                lines=[dict(item_id=p,quantity=q,received=n) for p,q,n in zip('ABC',[1,2,5],[0,2,5])])
    events=[]
    def sync():
        events.extend(stock.reconcile(remote,order,events,catalog,parts,{},'scope','today'))
    sync()
    sync()
    assert [(e['part_id'],e['quantity']) for e in events]==[('B',2),('C',5)]
    remote['lines'][0]['received']=1
    remote['status']='Received'
    sync()
    sync()
    assert sum(e['quantity'] for e in events)==8 and len(events)==3


def test_existing_partial_does_not_inflate_opening_warehouse(site,monkeypatch):
    r,sync=site
    po._write(po._paths(r)[0],[dict(id='local',po_number='PO-00111',vendor='Store',status='Ordered',
        line_items=[dict(quantity=8,item='A-1',part_id='a')])])
    monkeypatch.setattr(stock.refs,'receipts',lambda *_:{'supplier_po:PO-00111':{'txn':'order'}})
    sync(7)
    sync(7)
    assert data._pds_stock_balances(r)=={}
    sync(8,True)
    sync(8,True)
    assert data._pds_stock_balances(r)=={'a':1}
    assert sum(e['quantity'] for e in po._receive_events(r,'pds'))==8
    assert po._read(po._paths(r)[0],[])[0]['desktop_received']


def test_many_deliveries_uneven_lines_and_retries():
    import random
    rng=random.Random(804)
    for number in range(200):
        quantities=[rng.randint(1,40) for _ in range(rng.randint(1,10))]
        catalog={str(i):dict(part_number='SKU-'+str(i)) for i in range(len(quantities))}
        parts={k:[k] for k in catalog}
        lines=[dict(quantity=q,item_id=str(i),received=0) for i,q in enumerate(quantities)]
        remote=dict(id=str(number),supplier='Test',po_number=str(number+1),status='Partially received',lines=lines)
        local=dict(id='order',po_number='test',status='Ordered',
                   line_items=[dict(quantity=q,part_id=str(i),item='SKU-'+str(i)) for i,q in enumerate(quantities)])
        events=[]
        for phase in range(4):
            rng.shuffle(lines)
            for line in lines:
                line['received']=rng.randint(line['received'],line['quantity']) if phase<3 else line['quantity']
            if phase==3:
                remote['status']='Received'
            for retry in range(3):
                additions=stock.reconcile(remote,local if number%2 else None,events,catalog,parts,{},'company','today')
                if retry:
                    assert not additions
                events.extend(additions)
            for line in lines:
                assert sum(e['quantity'] for e in events if e['part_id']==line['item_id'])==line['received']
