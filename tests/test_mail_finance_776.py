from concurrent.futures import ThreadPoolExecutor
import json
from uuid import uuid4

import pytest
from fastapi import HTTPException
from app.routers import accounting,accounting_ledger as ledger,pds_moses_center as center,receipts,sdc_accounting as sdc
from app.services import mail_finance as finance,sdc_mail_intake as atlas,sdc_spending
from test_sdc_atlas_inbox_772 import req, BILL
from test_pds_conversation_615 import ctx

RECEIPT="""Merchant: Media Supply
Receipt # R-502
Transaction date: 2026-12-03
Ad account: Demo campaign
Amount paid: $42.25
American Express ending in 12345"""
CSV=b'Date,Description,Debit,Credit\n12/03/2026,Media Supply,42.25,\n12/04/2026,Other Store,5.75,\n'


def submit(req,platform,body,subject,files=(),source=None):
    source=source or str(uuid4())
    data=center.Input(sender='Office <sender@example.test>',subject='Fwd: '+subject,
        body='---------- Forwarded message ----------\nFrom: Media Supply <orders@example.test>\nSubject: '+subject+'\n\n'+body)
    if platform=='sdc':
        ident=atlas.ingest(req,source,data,files,[],automatic=True)
    else:
        ident=center.store(req,data,source,files,auto_route=True,mail={'auto_intake':'pending'})
    finance.process(req,platform,source)
    if platform=='sdc':
        with atlas.database(req) as db:return atlas.ticket(db,ident)
    with center.database(req) as db:return json.loads(db.execute('SELECT data FROM cases WHERE id=?',(ident,)).fetchone()[0])


@pytest.mark.parametrize('platform',['pds','sdc'])
def test_receipt_repeat_and_retract(req,platform):
    first=submit(req,platform,RECEIPT,'Your receipt')
    fields=first.get('fields',first)
    auto=fields['auto_filing']
    assert auto['created'] and auto['fields']['payment_method']=='American Express ••12345'
    second=submit(req,platform,RECEIPT,'Your receipt')
    second_auto=second.get('fields',second)['auto_filing']
    assert not second_auto['created'] and second_auto['record']==auto['record']
    with pytest.raises(HTTPException,match='Another ticket'):finance.retract(req,platform,first['id'],first['version'],'qa')
    finance.retract(req,platform,second['id'],second['version'],'qa')
    finance.retract(req,platform,first['id'],first['version'],'qa')
    _,path=finance.record_store(req,platform,'expenses')
    assert not json.loads(path.read_text())


@pytest.mark.parametrize('platform',['pds','sdc'])
def test_statement_match_and_unique_original(req,platform):
    submit(req,platform,RECEIPT,'Your receipt')
    args=(req,platform,'Your monthly card statement is attached.','Monthly card statement',[('statement.csv',CSV)])
    first=submit(*args);second=submit(*args)
    one=first.get('fields',first)['auto_filing']
    two=second.get('fields',second)['auto_filing']
    assert one['record']==two['record'] and not two['created']
    if platform=='pds':
        rows=accounting.read(accounting.paths(req),'statements')
        assert len(rows)==1 and len(rows[0]['transactions'])==2
    else:
        from app.services.statement_review import sdc_report
        report=sdc_report(req,one['record'])
        assert 'Receipt matched' in str(report) and 'Missing receipt' in str(report)


def test_link_only_or_unclear_stays_open(req):
    notice=submit(req,'sdc','Your monthly card statement is ready.','Card statement')
    assert notice['state']=='Review' and notice['fields'].get('auto_reason')
    for text in ('Payment failed.','Unpaid balance due: $3.00','refund issued','Mastercard ending 1234'):
        row=submit(req,'sdc',RECEIPT+'\n'+text,'Your receipt')
        assert row['state']=='Review'
    assert not sdc_spending.paths(req)[0].exists()


def test_supplier_bill_and_payment(req):
    from app.routers import workspaces
    p=workspaces.location(req,'sdc','purchase_orders')
    workspaces.save(p,[dict(id='po1',po_number='PO-201',vendor='Valley Lumber')])
    doc=submit(req,'sdc',BILL,'Supplier invoice')
    assert doc['fields']['auto_filing']['collection']=='bills'
    copy=submit(req,'sdc',BILL,'Supplier invoice')
    assert not copy['fields']['auto_filing']['created']
    paid=RECEIPT.replace('Media Supply','Valley Lumber').replace('42.25','140.52')+'\nInvoice # VL-402'
    payment=submit(req,'sdc',paid,'Your receipt')
    assert payment['fields']['auto_filing']['collection']=='payments'
    amounts=ledger.bill_balances(ledger.load(ledger.path(req,'sdc','bills')),ledger.load(ledger.path(req,'sdc','payments')))
    assert amounts[0]['payment_status']=='Paid'
    assert not sdc_spending.paths(req)[0].exists()


def test_signed_sender_and_delivery_retries(req,monkeypatch):
    from types import SimpleNamespace
    req.app.state.users_store=SimpleNamespace(list_users=lambda:[dict(email='office@example.test',role='office_admin',active=True)])
    source=str(uuid4());event=dict(type='email.received',data=dict(email_id=source,to=['atlas@team.resend.app']))
    base=dict(subject='FW: Your receipt',text=RECEIPT,**{'from':'office@example.test'})
    for auth in ({},{'dmarc':'fail'}):
        assert not finance.office_forward(req,{**base,'authentication':auth},'sdc')
    monkeypatch.setattr(center,'provider',lambda _:dict(base,authentication={'dmarc':'pass'}))
    with ThreadPoolExecutor(max_workers=4) as pool:
        results=list(pool.map(lambda _:center.receive(req,event),range(4)))
    assert len({r['id'] for r in results})==1
    assert len(json.loads(sdc_spending.paths(req)[0].read_text()))==1


def test_prior_review_is_preserved(req):
    held=center.Input(sender='office@example.test',subject='Your receipt',body=RECEIPT)
    old_id=atlas.ingest(req,'held',held,[],[])
    repeat=submit(req,'sdc',RECEIPT,'Your receipt')
    assert repeat['state']=='Review' and repeat['fields']['related_ticket']==old_id
    assert not sdc_spending.paths(req)[0].exists()


@pytest.mark.parametrize('platform',['sdc','pds'])
@pytest.mark.parametrize('change',['Balance due: $0.00','Amount due: 15.00','Currency: MXN','Currency: £','Deposit applied: $5'])
def test_uncertain_bills(req, platform, change):
    bill=BILL.replace('PO # PO-201','')+'\n'+change
    row=submit(req,platform,bill,'Supplier bill')
    assert not row.get('fields',row).get('auto_filing')
    assert not ledger.load(ledger.path(req,platform,'bills'))


@pytest.mark.parametrize('platform',['sdc','pds'])
def test_direct_bill_no_po_and_amount_only_payment(req,platform):
    row=submit(req,platform,BILL.replace('PO # PO-201',''),'Supplier bill')
    assert row.get('fields',row)['auto_filing']['collection']=='bills'
    paid=submit(req,platform,RECEIPT.replace('42.25','140.52').replace('Media Supply','Valley Lumber'),'Your receipt')
    assert paid['state']=='Review' and 'invoice number' in paid.get('fields',paid)['auto_reason']
    assert not ledger.load(ledger.path(req,platform,'payments'))


def test_edited_expense_survives_retraction(req):
    row=submit(req,'sdc',RECEIPT,'Your receipt')
    _,path=finance.record_store(req,'sdc','expenses')
    records=json.loads(path.read_text())
    records[0]['notes']='Reviewed by office'
    path.write_text(json.dumps(records))
    with pytest.raises(HTTPException,match='changed after filing'):
        finance.retract(req,'sdc',row['id'],row['version'],'Office')
    assert json.loads(path.read_text())==records


@pytest.mark.parametrize('extra', ['Amount paid: $45.00', 'Currency: GBP', 'Card ending in 9876'])
@pytest.mark.parametrize('platform', ['sdc','pds'])
def test_conflicting_receipts_leave_ledgers_untouched(req,extra,platform):
    row=submit(req,platform,RECEIPT+'\n'+extra,'Your receipt')
    assert not row.get('fields',row).get('auto_filing')
    _,path=finance.record_store(req,platform,'expenses')
    assert not path.exists() or not json.loads(path.read_text())


def test_masked_account_from_card_export():
    from app.services import statement_review
    rows=statement_review.csv_rows('Date,Description,Debit,Account #\n12/02/2026,Fixture,14.00,-12345\n12/03/2026,Other,10,1234567890123456')
    assert [r['card_last4'] for r in rows]==['2345','']
