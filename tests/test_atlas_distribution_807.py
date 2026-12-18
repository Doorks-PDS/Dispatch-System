"""Inbound mail exercises on temporary SDC stores. No delivery or accounting connector."""
import pytest
from fastapi import HTTPException

from app.routers import accounting_ledger as ledger, document_vault as vault, pds_moses_center as center, sdc_accounting as routes, workspaces
from app.services import sdc_mail_intake as inbox, statement_review
from test_mail_finance_776 import submit, RECEIPT, CSV, BILL
from test_sdc_atlas_inbox_772 import req
from test_pds_conversation_615 import ctx


def save_orders(req, *extra):
    path=workspaces.location(req,'sdc','purchase_orders')
    workspaces.save(path,[dict(id='sample',vendor='Valley Lumber',po_number='PO-201'),*extra])
    return path


@pytest.mark.parametrize('batch',range(20))
def test_supplier_lifecycle(req,batch):
    path=save_orders(req)
    before=path.read_bytes()
    purchase='Supplier: Valley Lumber\nPO # PO-201\n'
    subjects=['Order confirmation','Your order shipped','Shipment delayed','Out for delivery','Packing slip']
    for n,title in enumerate(subjects):
        source=f'delivery-{batch}-{n}'
        files=[('packing.txt',purchase.encode())] if n==4 else []
        body='' if files else purchase+'Tracking number: Z'+str(3462+batch)
        args=(req,'sdc',body,title,files,source)
        message=submit(*args)
        assert submit(*args)['id']==message['id']
        assert not message['fields'].get('auto_filing')
        assert routes.mail_ticket(req,message['id'])['purchase_order']['id']=='sample'
    links=vault.purchase_evidence('sample',req)['mail']
    assert len(links)==5 and links[0]['id']==message['id']
    assert path.read_bytes()==before
    assert not ledger.load(ledger.path(req,'sdc','bills'))
    ref='VL-'+str(7300+batch)
    bill=BILL.replace('VL-402',ref)
    filing=submit(req,'sdc',bill,'Supplier invoice')['fields']['auto_filing']
    assert filing['collection']=='bills'
    assert not submit(req,'sdc',bill,'Supplier invoice')['fields']['auto_filing']['created']
    paid=RECEIPT.replace('Media Supply','Valley Lumber').replace('42.25','140.52')+'\nInvoice # '+ref
    assert submit(req,'sdc',paid,'Your receipt')['fields']['auto_filing']['collection']=='payments'
    balances=ledger.bill_balances(ledger.load(ledger.path(req,'sdc','bills')),ledger.load(ledger.path(req,'sdc','payments')))
    assert len(balances)==1 and balances[0]['payment_status']=='Paid'
    assert submit(req,'sdc',RECEIPT,'Receipt')['fields']['auto_filing']['collection']=='expenses'
    statement=submit(req,'sdc','Card statement attached','Monthly statement',[('statement.csv',CSV)])
    report=statement_review.sdc_report(req,statement['fields']['auto_filing']['record'])
    assert 'Receipt matched' in str(report) and 'Missing receipt' in str(report)
    assert not ledger.load(ledger.path(req,'pds','bills'))
    assert not ledger.load(ledger.path(req,'pds','payments'))
    assert path.read_bytes()==before
    req.session['active_platform']='pds'
    with pytest.raises(HTTPException) as exc:
        vault.purchase_evidence('sample',req)
    assert exc.value.status_code==403
    with pytest.raises(HTTPException) as exc:
        routes.mail_ticket(req,message['id'])
    assert exc.value.status_code==403


@pytest.mark.parametrize('body',[
    'Vendor: Valley Lumber\nPO-201 and 202','Vendor: Valley Lumber\nPO # PO-201, 205',
    'Vendor: Valley Lumber\nPO-201\nPO-202','Vendor: Valley\nPO-201','Vendor: Valley Lumber\nPO-202',
    'Vendor: Valley Lumber\nVendor: Other\nPO-201','PO # PO-201','Vendor: Valley Lumber\nPO-201\nHold',
    'Vendor: Valley Lumber\nPO-201\nWhen will it arrive?','Vendor: Valley Lumber\nPO-201\nDuplicate',
])
def test_unreliable_reference(req,body):
    save_orders(req)
    doc=submit(req,'sdc',body,'Shipment update')
    assert 'purchase_link' not in doc['fields']
    assert not vault.purchase_evidence('sample',req)['mail']


@pytest.mark.parametrize('mode',['unverified','direct','duplicate','changed','trash'])
def test_no_bad_links(req,mode):
    path=save_orders(req)
    msg=center.Input(sender='Office <office@example.test>',subject='FW: Packing slip',
                     body='From: Supply <notify@vendor.test>\n\nVendor: Valley Lumber\nPO-201')
    ident=inbox.ingest(req,'source',msg,[],[],automatic={'unverified':False,'direct':'direct'}.get(mode,True))
    if mode=='duplicate':
        save_orders(req,dict(id='replacement',po_number='PO-201',vendor='Valley Lumber'))
    elif mode=='changed':
        workspaces.save(path,[dict(id='replacement',po_number='PO-201',vendor='Valley Lumber')])
    elif mode=='trash':
        inbox.file_ticket(req,ident,'Trash',1)
    assert 'purchase_order' not in routes.mail_ticket(req,ident)
    for key in ('sample','replacement'):
        assert not vault.purchase_evidence(key,req)['mail']


@pytest.mark.parametrize('cover',[
    "Don't file these", 'Can you check both totals?', 'HOLD until resolved', 'Second one is wrong',
    'Duplicate copies', 'Disputed charge', 'Please do not pay either invoice', 'Voided', 'Cancelled',
])
def test_multiple_bills_retain_cover_instructions(req,cover):
    save_orders(req)
    files=[('first.txt',BILL.encode()),('second.txt',BILL.replace('VL-402','VL-505').encode())]
    submit(req,'sdc',cover,'Invoices attached',files)
    rows=inbox.listing(req)['items']
    assert len(rows)==2
    assert all(row['state']=='Review' and row['auto_reason'] for row in rows)
    assert not ledger.load(ledger.path(req,'sdc','bills'))


@pytest.mark.parametrize('title',['Newsletter','Special offer','Limited time offer'])
def test_marketing_with_financial_attachments_is_review_only(req,title):
    save_orders(req)
    for count in (1,2):
        files=[(f'invoice{i}.txt',BILL.encode()) for i in range(count)]
        submit(req,'sdc','Discover new products. Unsubscribe',title,files)
    assert not ledger.load(ledger.path(req,'sdc','bills'))


def test_link_survives_explicit_review(req):
    save_orders(req)
    row=submit(req,'sdc','Vendor: Valley Lumber\nPO-201','Shipment update')
    assert routes.mail_ticket(req,row['id'])['purchase_order']['id']=='sample'
    inbox.review(req,row['id'],routes.MailReview(version=1,kind='Inquiry',action='complete'))
    assert routes.mail_ticket(req,row['id'])['purchase_order']['id']=='sample'
    assert len(vault.purchase_evidence('sample',req)['mail'])==1
