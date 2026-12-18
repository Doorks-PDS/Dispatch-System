import pytest
from app.services import sdc_mail_intake as atlas, pds_shipment_tracking as tracking, pds_reply_style as style
from app.routers import pds_moses_center as center, pds_purchase_orders as po, receipts
from test_inbound_actions_798 import req,ctx,deliver
from test_pds_finance_intake_803 import FUEL


@pytest.mark.parametrize('subject,body',[
    ('Our holiday message','Thank you for another year. Unsubscribe.'),
    ('Introducing our new app','Meet your new assistant. Upload receipts and photos. Unsubscribe.'),
    ('Catch 25 days of Christmas','Stream now. Email preferences.'),
    ('An update for you','Learn more about our features. Manage subscriptions.')])
def test_bulk_without_financial_evidence(req,monkeypatch,subject,body):
    row=deliver(req,monkeypatch,'Fw: '+subject,body)
    assert row['kind']=='Spam' and not row.get('auto_filing')
    _,kind,fields,_=atlas.draft(subject,body,'office@example.test','')
    assert kind=='Inquiry' and fields['mail_signal']=='promotion'


def test_paperwork_and_marketing_footer(req,monkeypatch):
    row=deliver(req,monkeypatch,'FW: Need invoice and manager signature','Please send the receipt for the completed visit.')
    assert row['kind']=='Invoice correspondence' and 'signed paperwork' in center.suggested_reply(row)
    row=deliver(req,monkeypatch,'Fw: Fuel receipt',FUEL+'\nLearn more. Unsubscribe.')
    assert row['auto_filing']['created']


def test_link_received_order_to_pending_receipt(req,monkeypatch):
    po._write(po._paths(req)[0],[dict(id='one',po_number='PO-00321',vendor='Fuel Stop',status='Received')])
    row=deliver(req,monkeypatch,'Fw: Fuel receipt',FUEL+'\nPO-00321')
    assert row.get('auto_filing'),row.get('auto_reason')
    item,=receipts._load(receipts._paths(req)[1])
    assert item['po_id']=='one' and item['authorization_status']=='Pending Authorization'


def test_wrong_vendor_stays_in_review(req,monkeypatch):
    po._write(po._paths(req)[0],[dict(id='one',po_number='PO-00321',vendor='Elsewhere',status='Ordered')])
    row=deliver(req,monkeypatch,'Fw: Fuel receipt',FUEL+'\nPO-00321')
    assert not row.get('auto_filing')


def test_carrier_delivery_is_not_inventory():
    order=dict(status='Ordered',expected_arrival_date='2026-12-12')
    tracking.record_notice(order,dict(subject='Delivered today',body='',created='2026-12-12T14:00:00Z'),'123')
    tracking.record_notice(order,dict(subject='Arriving tomorrow',body='',created='2026-12-11T14:00:00Z'),'123')
    assert order['shipment_notices']['123']['delivered'] and not order['expected_arrival_date']
    assert order['status']=='Ordered'


def test_reply_boundaries():
    row=dict(subject='FW: Request',mail_trust='office',body='Hello, please take a look at this.\nOn Tuesday, Pat <pat@example.test> wrote:\nHey, can you share the details?')
    assert list(style.samples([row]))==[]
    row['office_example']=True
    vote,=style.samples([row,row])
    assert vote['greeting']=='Hello' and not vote['request']
    row['inbox_folder']='Trash'
    assert not list(style.samples([row]))


def test_office_confirmation_and_removal(req,monkeypatch):
    row=deliver(req,monkeypatch,'FW: Site walk','Hello, can you confirm the opening size? Thanks.')
    assert row['mail_trust']=='office'
    monkeypatch.setattr(center,'admin',lambda req:dict(id='reviewer'))
    assert center.read_case(req,row)['allow_office_example']
    assert center.office_example(req,row['id'],center.FilingVersion(version=row['version']))['included']
    assert center.office_reply_style(req)['examples']==1
    assert not center.office_example(req,row['id'],center.FilingVersion(version=row['version']+1))['included']
    assert center.office_reply_style(req)['examples']==0


def test_prior_unedited_bulk_mail_only(req):
    from app.services import inbox_signals
    import json
    with center.database(req) as db:
        db.execute("CREATE TABLE IF NOT EXISTS intake_updates (name TEXT PRIMARY KEY)")
        db.execute("DELETE FROM intake_updates WHERE name='mail-signals-804b'")
        for n in range(2):
            row=dict(id=str(n),version=2,state='Review',kind='Expense receipt',subject='Newsletter',
                     body='Learn more. Unsubscribe.',history=[] if n==0 else ['edited'],auto_intake='checked')
            db.execute("INSERT INTO cases VALUES (?,?,?)",(str(n),str(n),json.dumps(row)))
        inbox_signals.revisit(db)
        inbox_signals.revisit(db)
        assert [json.loads(r[0])['kind'] for r in db.execute('SELECT data FROM cases ORDER BY id')]==['Spam','Expense receipt']


def test_atlas_accepted_replies_only(req):
    from app.services.sdc_inquiry_review import preview
    import json
    with atlas.database(req) as db:
        for i in range(6):
            status='Accepted' if i<3 else 'Draft'
            greeting='Hello' if i<3 else 'Hey'
            db.execute('INSERT INTO replies VALUES(?,?)',(str(i),json.dumps(dict(status=status,body=f'{greeting},\nCan you send item {i}?\nThanks,'))))
    row=dict(kind='Inquiry',body='Please quote a custom door',subject='Quote',sender='test@example.test',fields={})
    body=preview(req,row)['body']
    assert body.startswith('Hello,') and 'Can you send' in body and 'Thanks,' in body
    with center.database(req) as db:
        assert style.summary(db)["examples"]==0


def test_receipt_inference_requires_unique_total_vendor_and_job(req):
    from app.services.pds_receipt_register import infer_order
    from types import SimpleNamespace
    req.app.state.calendar_store=SimpleNamespace(list_jobs=lambda:[dict(id='j',job_number='1226-01',customer='Test')])
    order=dict(id='one',po_number='PO-00100',job_id='j',total='19.99',vendor='Store',status='Ordered')
    path=po._paths(req)[0]
    po._write(path,[order])
    item=dict(vendor='Store',amount=19.99,job_number='1226-01')
    linked=dict(item)
    infer_order(req,linked,'')
    assert linked['po_id']=='one' and linked['job_id']=='j'
    po._write(path,[order,dict(order,id='two',po_number='PO-00101')])
    infer_order(req,item,'')
    assert 'po_id' not in item


def test_recheck_forward_header_and_padded_product_intro(req):
    import json
    from app.services import inbox_signals
    body='______________________\n-----Forwarded message-----\nFrom: Product <updates@example.test>\nSubject: What’s a widget, anyway?\nMeet your new assistant.'+' \u200c'*1100
    with center.database(req) as db:
        db.execute('CREATE TABLE IF NOT EXISTS intake_updates (name TEXT PRIMARY KEY)')
        db.execute("DELETE FROM intake_updates WHERE name='mail-signals-804b'")
        db.execute("INSERT OR IGNORE INTO intake_updates VALUES('mail-signals-804')")
        for n,content in enumerate([body,'Please check my receipt.\n'+body,body+'\nAmount paid: $10']):
            row=dict(id=str(n),sender='team@example.test',subject='Fw: What’s a widget, anyway?',body=content,
                     version=2,state='Review',kind='Expense receipt',auto_intake='checked',history=[])
            db.execute("INSERT INTO cases VALUES(?,?,?)",(str(n),str(n),json.dumps(row)))
        inbox_signals.revisit(db)
        assert [json.loads(r[0])['kind'] for r in db.execute('SELECT data FROM cases ORDER BY id')]==[
            'Spam','Expense receipt','Expense receipt']
