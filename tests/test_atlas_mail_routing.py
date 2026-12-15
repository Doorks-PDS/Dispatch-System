import json
from pathlib import Path
from uuid import uuid4
import pytest
from app.routers import pds_moses_center as center
from app.services import mail_finance as finance, sdc_mail_intake as atlas
from test_sdc_atlas_inbox_772 import req, BILL
from test_pds_conversation_615 import ctx



def deliver(req, monkeypatch, sender, subject, body, recipient='atlas', auth='pass'):
    ident=str(uuid4())
    monkeypatch.setattr(center,'provider',lambda _: {'from':sender,'subject':subject,'text':body,'authentication':{'dmarc':auth}})
    event={'type':'email.received','data':{'email_id':ident,'to':[recipient+'@team.resend.app']}}
    result=center.receive(req,event)
    center.receive(req,event)
    if recipient=='atlas':
        with atlas.database(req) as db:return atlas.ticket(db,result['id'])
    with center.database(req) as db:return json.loads(db.execute('SELECT data FROM cases WHERE id=?',(result['id'],)).fetchone()[0])


@pytest.mark.parametrize('recipient,auth,files',[('atlas','pass',True),('atlas','fail',False)])
def test_delivery_approval_and_undo(req,monkeypatch,recipient,auth,files):
    from app.routers import workspaces
    workspaces.save(workspaces.location(req,'sdc','purchase_orders'),[dict(id='po1',po_number='PO-201',vendor='Valley Lumber')])
    row=deliver(req,monkeypatch,'supplier@example.test','Supplier invoice attached',BILL,recipient,auth)
    assert bool(row.get('fields',row).get('auto_filing'))==files
    if files:
        finance.retract(req,'sdc',row['id'],row['version'],'office')
        with atlas.database(req) as db:assert atlas.ticket(db,row['id'])['state']=='Review'


@pytest.mark.parametrize('sender,linked',[('buyer@example.test',True),('other@example.test',False)])
def test_ar_correspondence(req,monkeypatch,sender,linked):
    path=Path(req.app.state.data_dir)/'business_workspaces/sdc/receivables.json'
    path.parent.mkdir(parents=True,exist_ok=True)
    original=json.dumps([dict(id='a',invoice_number='SDC-123',billing_email='buyer@example.test',total=50)])
    path.write_text(original)
    row=deliver(req,monkeypatch,sender,'Remittance advice','We paid your invoice SDC-123.')
    assert bool(row['fields'].get('auto_filing'))==linked
    if linked:finance.retract(req,'sdc',row['id'],row['version'],'office')
    assert path.read_text()==original



@pytest.mark.parametrize('description,category', [('Plywood panels','Materials'),('Shipping label','Shipping'),('General purchase','Uncategorized')])
def test_bill_category_from_delivery(req,monkeypatch,description,category):
    from app.routers import accounting_ledger as ledger
    body = BILL.replace('PO # PO-201', description)
    row = deliver(req,monkeypatch,'supplier@example.test','Supplier invoice',body)
    bills = ledger.load(ledger.path(req,'sdc','bills'))
    assert len(bills) == 1
    assert bills[0]['id'] == row['record_id']
    assert bills[0]['category'] == category
    assert not ledger.load(ledger.path(req,'sdc','payments'))

@pytest.mark.parametrize('line,category',[('Plywood','Materials'),('Postage','Shipping'),('Purchase','Uncategorized')])
def test_direct_paid_receipt(req,monkeypatch,line,category):
    from app.services import sdc_spending
    from test_sdc_atlas_inbox_772 import PAID
    row=deliver(req,monkeypatch,'merchant@example.test','Your receipt',PAID.replace('Plywood',line))
    assert row['fields']['auto_filing']['collection']=='expenses'
    current,legacy,_=sdc_spending.read_sources(req)
    records=sdc_spending.canonical_rows(current,legacy,{})[0]
    assert len(records)==1 and records[0]['category']==category
    assert ('Choose an expense category.' in records[0]['issues']) == (category=='Uncategorized')
