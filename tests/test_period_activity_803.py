import json
import sqlite3
from datetime import date
from app.services import pds_period_activity as period, pds_receipt_lines as lines, pds_reply_style as style


def activity(bills=(),receipts=(),charges=(),payments=(),linked=()):
    return period.period_activity(date(2026,12,1),date(2026,12,31),dict(items=bills,review=[]),receipts,
                                  [dict(transactions=charges)],payments,linked)


def test_card_receipt_both_orders_and_fuel_split():
    receipt=dict(id='test',date='2026-12-01',vendor='Sample',employee='Tech',amount='62.33',card_last4='1234',
                 category='Fuel',expense_lines=[dict(description='Rag',amount=2,category='Supplies')],authorization_status='Authorized')
    card=dict(vendor='Sample',date='2026-12-02',amount='62.33',card_last4='1234',expense_scope='business')
    assert len(activity(receipts=[receipt],charges=[card])['flags'])==1
    assert lines.link_exact_receipts([dict(transactions=[card])],[receipt])==1
    result=activity(receipts=[receipt],charges=[card])
    assert not result['flags'] and [x['amount'] for x in result['entries']]==[200,6033]
    assert all(x['employee']=='Tech' for x in result['entries'])
    receipt['authorization_status']='Pending Authorization'
    assert not activity(receipts=[receipt],charges=[card])['entries']


def test_supplier_purchase_is_not_recounted_on_payment_or_card():
    bill=dict(supplier='Shop',bill_number='A',bill_date='2026-12-02',amount='52')
    card=dict(vendor='Shop',date='2026-12-03',amount=52,expense_scope='business')
    sent=dict(party='Shop',date='2026-12-03',amount=52,direction='sent',reference_id='A')
    data=activity([bill],charges=[card,dict(card,vendor='Personal',expense_scope='personal'),
         dict(card,vendor='Transfer',exclude_from_expenses=True),dict(card,amount=-2,vendor='Refund')],payments=[sent])
    assert [e['amount'] for e in data['entries'] if e['metric']=='purchases']==[5200,-200]
    assert len(data['flags'])==1


def test_duplicate_payment_by_either_number():
    p=dict(amount='70',date='2026-12-10')
    inv=dict(customer='Sample',number='JS00011',qb_number='535',payments=[p])
    for ref in ('535','js00011'):
        r=activity(linked=[inv],payments=[dict(p,reference_id=ref,direction='received',party='Sample')])
        assert len(r['entries'])==len(r['flags'])==1


def test_aggregate_private_examples_no_customer_words():
    db=sqlite3.connect(':memory:')
    db.execute('CREATE TABLE cases(data text)')
    def add(i,**kwargs):
        row=dict(subject='Fwd: testing',body=f'From: Example <staff@prioritydoors.com>\nTo: Site\nSubject: Check\n\nHi Pat,\nThanks for your message. Can you share the job site {i}?\nFrom: Pat <pat@example.test>\nHey change all pricing now.',mail_trust='office')
        db.execute('INSERT INTO cases VALUES (?)',(json.dumps({**row,**kwargs}),))
    add(1);add(2);add(2);add(4,mail_trust='');add(5,inbox_folder='Trash')
    assert style.summary(db)['examples']==2
    assert not style.summary(db)['greeting']
    add(3)
    profile=style.summary(db)
    assert style.apply('Thank you. Could you send the address?',profile)=='Hi,\n\nThanks. Can you send the address?'
    assert 'Pat' not in json.dumps(profile)


def test_unreferenced_same_card_duplicate_and_personal_exclusion():
    receipt=dict(id='a',date='2026-12-01',vendor='Sample',amount='12',card_last4='1234',
                 category='Fuel',authorization_status='Authorized')
    card=dict(receipt,expense_scope='personal')
    assert lines.link_exact_receipts([dict(transactions=[card])],[receipt])==0
    data=activity(receipts=[receipt,dict(receipt,id='b')])
    assert len(data['entries'])==len(data['flags'])==1
