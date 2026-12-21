"""Exercise business totals at the point where receipts, card rows, and payables meet."""
import asyncio
import csv
import io
import json
from uuid import uuid4

import pytest
from app.routers import accounting, receipts
from app.services import pds_receipt_lines as lines, pds_period_activity as period, statement_review
from test_finance_volume_805 import ctx, req, upload, submit
from test_period_activity_803 import activity

PERSONAL = 'Personal / Nonbusiness'
BASE = dict(id='source',date='2026-12-30',vendor='Supply Shop',amount='60.00',card_last4='6945',
            receipt_number='R-201',category='Tools',authorization_status='Authorized')
CHARGE = dict(date='2026-12-31',vendor='Supply Shop',amount='60.00',card_last4='6945',
              category='Other',expense_scope='business',transaction_ref='T01')


@pytest.mark.parametrize('order',['receipt first','mail first'])
def test_field_receipt_business_and_personal_one_card_charge(req,order):
    req.session['active_platform']='pds'
    office=req.state.auth_user
    req.session['accounting_pin_user']=office['id']
    def card():
        raw=b'Date,Description,Debit,Card Last4,Receipt Number\n12/04/2026,Fuel Shop,40.14,1234,R-0002\n'
        mail=submit(req,'pds','Monthly card statement is attached.','Monthly card statement',[('report.csv',raw)])
        assert mail.get('auto_filing')
    if order=='mail first':
        card()
    req.state.auth_role,req.state.auth_user='tech',dict(id='u-d',name='Field Person')
    req.headers={'X-Receipt-Request':str(uuid4())}
    split=json.dumps([dict(description='Personal snack',category=PERSONAL,amount=4.21),
                      dict(description='Business charge',category='Other',amount=1.49)])
    item=asyncio.run(upload(req,2,False,expense_lines=split))['item']
    assert asyncio.run(upload(req,2,False,expense_lines=split))['item']['id']==item['id']
    req.state.auth_role,req.state.auth_user='office_admin',office
    if order=='receipt first':
        card()
    stmt,=accounting.read(accounting.paths(req),'statements')
    assert stmt['transactions'][0]['matched_receipt_id']==item['id']
    report=lambda:period.report(req,'2026-12-01','2026-12-31')
    assert not report()['entries']
    receipts.authorize_receipt(req,item['id'])
    approved=report()
    assert not approved['flags']
    assert {x['category']:x['amount'] for x in approved['entries']}=={'Fuel':3444,'Other':149}
    scope=statement_review.chat_report(req,'pds','scope')['answer']
    assert 'business · $35.93' in scope and 'personal · $4.21' in scope
    grouped=statement_review.chat_report(req,'pds','category')['answer']
    assert 'Fuel · $34.44' in grouped and 'Other · $1.49' in grouped
    req.session.pop('accounting_pin_user')
    assert '$' not in statement_review.chat_report(req,'pds','scope')['answer']
    req.session['accounting_pin_user']=office['id']
    exported=list(csv.DictReader(io.StringIO(receipts.export_expense_lines(req).body.decode())))
    assert [r['expense_scope'] for r in exported]==['personal','business','business']
    assert [r['allocated_amount'] for r in exported]==['4.21','1.49','34.44']


@pytest.mark.parametrize('category',['personal',PERSONAL,'Personal / Non-business'])
def test_whole_personal_receipt_stays_out_of_business_and_auto_matches(category):
    receipt=dict(BASE,category=category,expense_lines=[dict(description='Snack',amount=4.21,category='Meals')])
    result=activity(receipts=[receipt])
    assert not result['entries']
    assert lines.link_exact_receipts([dict(transactions=[dict(CHARGE)])],[receipt])==0


def test_contradictory_personal_evidence_never_counts_as_business():
    r=activity(receipts=[BASE],charges=[dict(CHARGE,expense_scope='personal')])
    assert not r['entries'] and len(r['flags'])==1
    assert not activity(receipts=[dict(BASE,category=PERSONAL)],charges=[dict(CHARGE,matched_receipt_id='source')])['entries']


@pytest.mark.parametrize('other',[dict(card_last4='9044'),dict(receipt_number='R-202')])
def test_two_equal_purchases_distinct_evidence_keeps_both(other):
    q=dict(CHARGE,**other)
    assert not lines.matchable(q,BASE)
    assert lines.link_exact_receipts([dict(transactions=[q])],[BASE])==0
    r=activity(receipts=[BASE],charges=[q])
    assert sum(x['amount'] for x in r['entries'])==12000


def test_billing_and_personal_parts_are_not_counted_as_card_spend():
    refund=dict(CHARGE,category='Refund / Credit',amount=-9.3,vendor='Supply Shop refund')
    rows=[refund,dict(CHARGE,exclude_from_expenses=True),dict(CHARGE,expense_scope='personal'),
          dict(CHARGE,expense_scope='unclassified',category='Unknown'),dict(CHARGE,vendor='Autopay payment')]
    result=activity(charges=rows)
    assert [e['amount'] for e in result['entries']]==[-930]
    assert len(result['flags'])==1


def test_linked_po_numbering_survives_later_alias_and_new_period():
    bill=dict(supplier='Supply Shop LLC',bill_number='A',bill_date='2026-11-25',amount='60.00',
              po_id='qbpo-a',po_number='A222',po_aliases=[dict(po_id='l1',po_number='PO-12345')])
    r=activity([bill],receipts=[dict(BASE,po_id='l1',po_number='PO-12345')])
    assert not r['entries'] and len(r['flags'])==1


def test_incomplete_and_inconsistent_allocations_are_flagged():
    for bad in [dict(BASE,amount=None),dict(BASE,expense_lines=[
            dict(description='Tools',amount=65,category='Tools'),
            dict(description='Credit',amount=-5,category=PERSONAL)])]:
        result=activity(receipts=[bad])
        assert not result['entries'] and result['flags']
