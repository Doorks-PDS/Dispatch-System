import pytest
from amex_workbook_fixture import workbook
from app.services import sdc_spending, statement_review as review
from test_pds_conversation_615 import ctx
from test_sdc_atlas_inbox_772 import req
from test_statement_review_774 import upload


HEADER=b'Date,Description,Card Member,Account #,Amount,Appears On Your Statement As,Category\n'
PURCHASE=b'12/02/2026,Door Supply,Taylor Example,-12345,82.05,Door Supply,Materials\n'
PAYMENT=b'12/03/2026,MOBILE PAYMENT - THANK YOU,Taylor Example,-12345,-85.00,,\n'
REFUND=b'12/04/2026,Door Supply refund,Taylor Example,-12345,-4.05,,Materials\n'


def spending(req):
    return sdc_spending.overview(req,period='all')


@pytest.mark.parametrize('receipt_first',[True,False])
def test_amex_activity_and_receipts_remain_one_charge(req,receipt_first):
    def receipt():
        return upload(req,'receipt','store.txt',b'original receipt',dict(amount='82.05',card_last4='2345'),'Door Supply','2026-12-02')
    if receipt_first:receipt()
    statement=upload(req,'statement','activity.csv',HEADER+PURCHASE+PAYMENT+REFUND)
    report=review.sdc_report(req,statement['id'])
    if not receipt_first:
        assert 'receipt missing' in report['items'][0]['status']
        receipt()
    assert review.sdc_report(req,statement['id'])['items'][0]['status']=='Receipt matched'
    items=spending(req)['items']
    assert len(items)==2 and spending(req)['summary']['net']=='78.00'
    charge=next(x for x in items if x['amount']=='82.05')
    assert charge['expense_scope']=='unclassified' and charge['category']=='Materials'
    assert charge['payment_method'].endswith('2345') and 'Taylor Example' in charge['notes']
    sdc_spending.save_expense(req,dict(expense_scope='personal',category='Personal supplies'),charge['record_id'])
    assert upload(req,'statement','renamed.csv',HEADER+PURCHASE+PAYMENT+REFUND)['id']==statement['id']
    upload(req,'statement','overlap.csv',HEADER+PURCHASE)
    revised=spending(req)
    assert revised['summary']['net']=='78.00' and len(revised['items'])==2
    changed=next(r for r in revised['items'] if r['amount']=='82.05')
    assert (changed['expense_scope'],changed['category'])==('personal','Personal supplies')


def test_preexisting_receipt_expense_gets_statement_evidence(req):
    existing=sdc_spending.save_expense(req,dict(amount='82.05',date='2026-12-02',vendor='Door Supply',category='Materials',
                                              payment_method='Amex ending 2345',expense_scope='business'))['item']
    doc=upload(req,'statement','activity.csv',HEADER+PURCHASE)
    items=spending(req)['items']
    assert [i['record_id'] for i in items]==[existing['id']]
    assert any(l['document_id']==doc['id'] for l in items[0]['document_links'])


def test_excel_retry_from_original_notice(req):
    from app.services import sdc_mail_intake as mail
    from app.routers import pds_moses_center as center
    import json
    case=mail.ingest(req,'example-statement',center.Input(sender='desk@example.test',subject='Your monthly statement is ready',
                    body='Your American Express statement is ready.'),[('activity.xlsx',workbook())],[],automatic=True)
    with mail.database(req) as db:
        row=mail.ticket(db,case)
        fields=dict(row['fields'],auto_intake='checked',auto_reason='Choose the original statement attachment.')
        db.execute('UPDATE tickets SET fields=? WHERE id=?',(json.dumps(fields),case))
    for _ in range(2):
        inbox=mail.listing(req)['items'][0]
        assert inbox['state']=='Filed' and not inbox['auto_reason']
        summary=spending(req)
        assert summary['summary']['net']=='85.00'
        assert {(r['person_name'],r['expense_scope']) for r in summary['items']}=={('A Example','business'),('B Example','unclassified')}
        edited=next(r for r in summary['items'] if r['person_name']=='A Example')
        sdc_spending.save_expense(req,dict(person_id=edited['person_id'],expense_scope='business'),edited['record_id'])
