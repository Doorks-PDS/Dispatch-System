"""Synthetic SDC notices. Assert what changed on both sides of each link."""
from concurrent.futures import ThreadPoolExecutor
import json

import pytest
from fastapi import HTTPException

from app.routers import accounting_ledger as ledger, document_vault as vault, pds_moses_center as center
from app.routers import sdc_accounting as routes, workspaces
from app.services import sdc_mail_intake as inbox, sdc_spending
from test_mail_finance_776 import submit, RECEIPT, CSV, BILL
from test_sdc_atlas_inbox_772 import req
from test_pds_conversation_615 import ctx

ORDER = dict(id='oak', vendor='Valley Lumber', vendor_id='lumber', po_number='PO-00201',
             status='Submitted', date='2026-12-03', customer='Library annex', work_order_number='S-34',
             ship_to='126 Example St', description='White oak panels')
ALT = dict(ORDER, id='ash', po_number='PO-00202', customer='Museum', work_order_number='S-37',
           ship_to='127 Example St', description='Ash boards')
SUPPLIER = 'Supplier: Valley Lumber\n'


def save(req,*orders):
    path=workspaces.location(req,'sdc','purchase_orders')
    workspaces.save(path,list(orders))
    return path


@pytest.mark.parametrize('title,body,stage',[
    ('Shipping confirmation','P.O. #201','Shipped'),
    ('Your order has shipped','PO 00201','Shipped'),
    ('Order acknowledgment','Purchase Order No. 201','Confirmed'),
    ('Order confirmation','PO-00201\nPurchase order # 201','Confirmed'),
    ('Shipment rescheduled','Customer PO: 00201','Delayed'),
    ('Out for delivery','PO # PO-00201','Out for delivery'),
    ('Your package has arrived','PO #201','Delivery reported'),
    ('Packing slip','PO #00201','Packing slip'),
    ('Your order is on the way','PO-00201','Shipped'),
    ('Your order is ready for pickup','PO #201','Ready for pickup'),
])
def test_notice_is_filed_without_marking_stock_received(req,title,body,stage):
    path=save(req,ORDER,ALT)
    before=path.read_bytes()
    row=submit(req,'sdc',SUPPLIER+body,title)
    linked=routes.mail_ticket(req,row['id'])
    assert linked['purchase_order']['id']=='oak'
    assert linked['fields']['purchase_stage']==stage
    listing=inbox.listing(req)['items'][0]
    assert listing['state']!='Review' and listing['purchase_link']['number']=='PO-00201'
    assert vault.purchase_evidence('oak',req)['mail'][0]['id']==row['id']
    assert not vault.purchase_evidence('ash',req)['mail']
    assert path.read_bytes()==before and not ledger.load(ledger.path(req,'sdc','payments'))


@pytest.mark.parametrize('body',[
    'PO-00201\nDo not link this','PO-00201\nActually, ignore this','PO-00201\nNot our PO',
    'PO-00201 and #202','PO-00201\nPurchase Order No. 202','PO #201\nSupplier: Alternate',
    'PO-00201\nTracking #: AN987654321','PO-00201\nPlease confirm the new date',
    'PO-00201\nPlease disregard','PO-00201\nCancelled by vendor',
    'PO-00201\nWrong warehouse','PO # 201/202','PO-00201\nAny update?',
])
def test_conflicting_numbers_or_instructions_never_link(req,body):
    save(req,ORDER,dict(ALT,tracking_number='AN987654321'))
    row=submit(req,'sdc',SUPPLIER+body,'Shipment delayed')
    assert 'purchase_order' not in routes.mail_ticket(req,row['id'])
    assert not vault.purchase_evidence('oak',req)['mail']
    assert not vault.purchase_evidence('ash',req)['mail']


def test_followups_match_one_known_order_but_not_the_other_by_sender_alone(req):
    path=save(req,ORDER,ALT)
    def post(message,subject):
        return submit(req,'sdc',SUPPLIER+message,subject)
    first=post('Your PO number: 201\nOrder # VL-444','Order confirmation')
    second=post('Order # VL-444\nTracking # TT91234567','Your order has shipped')
    third=post('Tracking #: TT91234567','Delayed shipment')
    assert all(routes.mail_ticket(req,r['id'])['purchase_order']['id']=='oak' for r in (first,second,third))
    assert len(vault.purchase_evidence('oak',req)['mail'])==3
    for message in ('Order # VL-999','Tracking # ZZ111222','PO #202\nOrder # VL-444'):
        mismatch=post(message,'Shipping confirmation')
        assert not routes.mail_ticket(req,mismatch['id']).get('purchase_order')
    workspaces.save(path,[dict(ORDER,id='replacement'),ALT])
    assert not vault.purchase_evidence('replacement',req)['mail']
    assert all('purchase_order' not in routes.mail_ticket(req,r['id']) for r in (first,second,third))


def test_late_po_resolves_once_without_reopening_a_trashed_or_unverified_ticket(req):
    save(req,ALT)
    row=submit(req,'sdc',SUPPLIER+'PO-00201','Shipment update')
    assert 'not found' in row['fields']['auto_reason'].lower()
    trash=submit(req,'sdc',SUPPLIER+'PO-00201','Packing slip')
    inbox.file_ticket(req,trash['id'],'Trash',trash['version'])
    unknown=inbox.ingest(req,'unknown',center.Input(sender='Unknown <sender@example.test>',
                        body=SUPPLIER+'PO-00201',subject='Shipment update'),[],[],automatic=False)
    save(req,ALT,ORDER)
    with ThreadPoolExecutor(3) as pool:
        rows=list(pool.map(lambda _:routes.mail_ticket(req,row['id']),range(3)))
    assert {r['purchase_order']['id'] for r in rows}=={'oak'}
    assert not routes.mail_ticket(req,unknown).get('purchase_order')
    assert [r['id'] for r in vault.purchase_evidence('oak',req)['mail']]==[row['id']]


def test_wrong_po_payment_does_not_close_a_bill(req):
    save(req,dict(ORDER,po_number='PO-201'),dict(ALT,po_number='PO-202'))
    submit(req,'sdc',BILL,'Invoice')
    payment=RECEIPT.replace('Media Supply','Valley Lumber').replace('42.25','140.52')+'\nInvoice # VL-402'
    wrong=submit(req,'sdc',payment+'\nPO # PO-202','Receipt')
    assert wrong['state']=='Review' and not ledger.load(ledger.path(req,'sdc','payments'))
    assert not sdc_spending.paths(req)[0].exists()


def test_bill_reissued_with_different_due_date_stays_open(req):
    save(req,dict(ORDER,po_number='PO-201'))
    submit(req,'sdc',BILL,'Supplier invoice')
    revised=submit(req,'sdc',BILL.replace('01/01/2027','01/31/2027'),'Supplier invoice')
    assert revised['state']=='Review'
    assert len(ledger.load(ledger.path(req,'sdc','bills')))==1


def test_receipt_and_statement_share_a_single_charge_on_the_printed_order(req):
    save(req,dict(ORDER,vendor='Media Supply'))
    info=RECEIPT+'\nPO #201'
    first=submit(req,'sdc',info,'Receipt')
    again=submit(req,'sdc',info,'Receipt')
    assert first['fields']['auto_filing']['collection']=='expenses'
    assert again['record_id']==first['record_id']
    records=json.loads(sdc_spending.paths(req)[0].read_text())
    assert len(records)==1 and records[0]['po_id']=='oak'
    statement=submit(req,'sdc','Card statement','Monthly card statement',[('charges.csv',CSV)])
    from app.services.statement_review import sdc_report
    assert 'Receipt matched' in str(sdc_report(req,statement['record_id']))
    assert not ledger.load(ledger.path(req,'sdc','payments'))


def test_manual_match_stays_on_original_mail_and_rejects_changed_evidence(req):
    path=save(req,ORDER,ALT)
    first=submit(req,'sdc',SUPPLIER+'Tracking # AA000111','Shipping confirmation')
    ticket=routes.mail_ticket(req,first['id'])
    assert not ticket.get('purchase_order')
    def choose(card):
        return routes.purchase_link(req,first['id'],routes.PurchaseSelection(
            version=ticket['version'],order_id=card['id'],stamp=card['stamp']))
    assert routes.purchase_options(req,first['id'],'example')['total']==2
    [card]=routes.purchase_options(req,first['id'],'oak panels')['items']
    assert card['site']==ORDER['ship_to']
    workspaces.save(path,[dict(ORDER,description='Changed'),ALT])
    with pytest.raises(HTTPException,match='order changed'):
        choose(card)
    [fresh]=routes.purchase_options(req,first['id'],'changed')['items']
    attached=choose(fresh)
    assert attached['purchase_order']['id']==ORDER['id']
    assert ticket['body']==attached['body'] and not attached['reply']
    with pytest.raises(HTTPException,match='message changed'):
        choose(fresh)
    [mail]=vault.purchase_evidence('oak',req)['mail']
    assert mail['id']==first['id'] and mail['stage']=='Shipped'
    with inbox.database(req) as db:
        assert db.execute('SELECT COUNT(*) FROM replies').fetchone()[0]==0
    req.session['active_platform']='pds'
    with pytest.raises(HTTPException):
        routes.purchase_options(req,first['id'])


@pytest.mark.parametrize('test_case,expected',[
    ('direct',True),('late',True),('unverified',False),('stale profile',False),('vendor conflict',False),
    ('duplicate profile',False),('unknown actual sender',False),('mismatched id',False),('inactive',False),
])
def test_direct_requires_one_active_supplier_mailbox_and_order(req,test_case,expected):
    late=test_case in ('late','stale profile')
    path=save(req,ALT) if late else save(req,ORDER)
    vendor=dict(id='lumber',name=ORDER['vendor'],email='vendor@example.test')
    if test_case=='mismatched id':vendor['id']='not-lumber'
    if test_case=='inactive':vendor['active']=False
    directory=workspaces.location(req,'sdc','vendors')
    workspaces.save(directory,[vendor,vendor] if test_case=='duplicate profile' else [vendor])
    sender=vendor['email'] if test_case!='unknown actual sender' else 'other@example.test'
    message='PO #201'
    if test_case=='vendor conflict':message+='\nSupplier: Another business'
    if test_case=='unknown actual sender':
        message='From: Example <vendor@example.test>\nSubject: Shipment\n\n'+SUPPLIER+message
    ident=inbox.ingest(req,'notice',center.Input(sender=sender,subject='Order acknowledgment',body=message),
        [],[],automatic=False if test_case=='unverified' else 'direct')
    if late:
        assert not routes.mail_ticket(req,ident).get('purchase_order')
        if test_case=='stale profile':workspaces.save(directory,[])
        workspaces.save(path,[ORDER,ALT])
    assert bool(routes.mail_ticket(req,ident).get('purchase_order')) is expected


@pytest.mark.parametrize('extra',[
    dict(ALT,po_number='PO-201'),dict(ALT,id='oak'),dict(ORDER,status='Void'),
    dict(ORDER,status='Draft'),dict(ORDER,deleted=True),dict(ORDER,supplier='Another business')
])
def test_duplicate_inactive_and_inconsistent_orders_do_not_offer_unsafe_choices(req,extra):
    save(req,ORDER,extra) if extra['description']==ALT['description'] else save(req,extra)
    row=submit(req,'sdc',SUPPLIER+'PO #201','Order confirmation')
    assert not routes.mail_ticket(req,row['id']).get('purchase_order')
    assert routes.purchase_options(req,row['id'])['items']==[]


@pytest.mark.parametrize('extra',[
    '\nSupplier: Unrelated vendor','\nP.O. 202','\nInvoice # VL-400','\nPO-00202',
])
def test_receipt_cannot_create_expense_from_conflicting_or_missing_evidence(req,extra):
    save(req,dict(ORDER,vendor='Media Supply'),dict(ALT,vendor='Media Supply'))
    first=submit(req,'sdc',RECEIPT+'\nPO #201'+extra,'Receipt')
    assert first['state']=='Review' and not first['fields'].get('auto_filing')
    assert not sdc_spending.paths(req)[0].exists()


def test_bill_and_its_payment_are_both_discoverable_on_same_order(req):
    save(req,ORDER)
    bill=submit(req,'sdc',BILL,'Supplier invoice')
    receipt=RECEIPT.replace('Media Supply','Valley Lumber').replace('42.25','140.52')+'\nInvoice # VL-402\nPO #201'
    payment=submit(req,'sdc',receipt,'Receipt')
    assert payment['fields']['auto_filing']['collection']=='payments'
    assert len(ledger.load(ledger.path(req,'sdc','payments')))==1
    assert {r['id'] for r in vault.purchase_evidence('oak',req)['mail']}=={bill['id'],payment['id']}
    assert not sdc_spending.paths(req)[0].exists()


@pytest.mark.parametrize('body',[
    'PO-00201; 202', 'P/O 202 and PO 201', 'PO 201 > 202', 'PO-201\nThis is not our order',
    'PO-201\nForwarded as an example only', 'PO-201\nWe need to change the delivery address',
    'PO-201\nPlease DO NOT ship.', 'PO-201\nWe still need you to respond',
    'PO-201\nThis PO has changed','PO-201\nThis shipment did not arrive','PO-201\nNot delivered.',
    'PO-201\nThe order was not shipped.', 'PO-201\nPlease contact me ASAP',
    'PO-201\nPayment was declined', 'PO-201\nOrder rejected', 'PO-201\nPayment failed',
    'PO-201\nPurchase order number:\n202', 'PO-201\nP/O #: \n 202',
])
def test_denials_and_ambiguous_tables_defeat_subject_line(req,body):
    save(req,ORDER,ALT)
    row=submit(req,'sdc',SUPPLIER+body,'Order confirmation PO-00201')
    assert not routes.mail_ticket(req,row['id']).get('purchase_order')
    assert not vault.purchase_evidence('oak',req)['mail']


@pytest.mark.parametrize('label',[
    'PO #:\n201','Purchase order number:\n\n201','P/O Number: 201','PO NO. \n 201',
    'Purchase order no. 201','P.O. #201','PO number:\nPO-00201'
])
def test_table_values_match_across_lines_and_unusual_spaces(req,label):
    save(req,ORDER,ALT)
    raw='Supplier:\nValley Lumber\n'+label+'\nTracking no.\nA213123456\nDo not respond to this automated email.'
    row=submit(req,'sdc',raw,'Order confirmation')
    ticket=routes.mail_ticket(req,row['id'])
    assert raw in ticket['body']
    assert ticket['purchase_order']['id']=='oak'
    assert ticket['fields']['tracking_number']=='A213123456'


def test_bill_table_is_source_backed_and_conflicting_label_blocks_new_charge(req):
    save(req,ORDER,ALT)
    text=BILL.replace(': ',': \n').replace(' # ',' #\n')
    bill=submit(req,'sdc',text,'Supplier invoice')
    assert bill['fields']['auto_filing']['collection']=='bills'
    assert bill['fields']['purchase_link']['id']==ORDER['id']
    assert ledger.load(ledger.path(req,'sdc','bills'))[0]['due_date']=='2027-01-01'
    conflict=submit(req,'sdc',text.replace('VL-402','VL-403')+'\nP/O Number:\n202','Supplier invoice')
    assert conflict['state']=='Review'
    assert len(ledger.load(ledger.path(req,'sdc','bills')))==1


def test_receipt_without_po_inherits_only_the_verified_paid_bill_link(req):
    save(req,ORDER,ALT)
    submit(req,'sdc',BILL,'Invoice')
    receipt=RECEIPT.replace('Media Supply','Valley Lumber').replace('42.25','140.52')+'\nInvoice # VL-402'
    payment=submit(req,'sdc',receipt,'Receipt')
    assert payment['fields']['auto_filing']['collection']=='payments'
    assert routes.mail_ticket(req,payment['id'])['purchase_order']['id']=='oak'
    assert not vault.purchase_evidence('ash',req)['mail']


@pytest.mark.parametrize('replacement',['11/29/2026','02/31/2027'])
def test_invalid_or_backward_due_date_needs_review(req,replacement):
    save(req,ORDER)
    result=submit(req,'sdc',BILL.replace('01/01/2027',replacement),'Supplier invoice')
    assert result['state']=='Review'
    assert not ledger.load(ledger.path(req,'sdc','bills'))
