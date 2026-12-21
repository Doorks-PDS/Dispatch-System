"""Exercises real inbox, statement, spending and accounting projections in an isolated SDC."""
import pytest
from app.routers import accounting_ledger, workspaces
from app.services import sdc_accounting_overview as accounting, sdc_mail_intake, sdc_spending, statement_review
from test_pds_conversation_615 import ctx
from test_sdc_atlas_inbox_772 import req
from test_amex_expenses_782 import HEADER, PAYMENT
from test_mail_finance_776 import BILL, RECEIPT, submit


def activity(description,value,when='12/03/2026',category=''):
    return f'{when},{description},Employee One,-12345,{value},{description},{category}\n'.encode()


def statement(req,*lines,source=None):
    ticket=submit(req,'sdc','See attached','Monthly card statement',[('activity.csv',HEADER+b''.join(lines))],source=source)
    assert ticket['fields']['auto_filing']['collection']=='statements'
    return ticket['record_id']


def totals(req):
    spend=sdc_spending.overview(req,period='all')
    report=accounting.overview(req,period='all')
    assert spend['summary']['net']==report['summary']['net_expenses']
    for scope in ('business','personal','unclassified'):
        filtered=sdc_spending.overview(req,period='all',scope=scope)
        assert filtered['summary']['net']==report['summary'][scope+'_expenses']
    return spend,report


@pytest.mark.parametrize('statement_first',[True,False])
def test_atlas_rollup_and_reviewed_scopes_survive_overlapping_statements(req,statement_first):
    charge=activity('Media Supply','42.25')
    personal=activity('Neighborhood market','17.50')
    misc=activity('Unknown Merchant','19.50')
    refund=activity('Neighborhood market refund','-2.50','12/05/2026')
    if statement_first:
        statement(req,charge)
    receipt=submit(req,'sdc',RECEIPT,'Receipt')
    assert receipt['state']=='Filed'
    assert submit(req,'sdc',RECEIPT,'Receipt')['record_id']==receipt['record_id']
    monthly=statement(req,charge,personal,misc,PAYMENT,refund)
    assert statement(req,charge,personal,misc,PAYMENT,refund)==monthly
    statement(req,charge,personal)
    initial=statement_review.sdc_report(req,monthly)
    assert [row['status'] for row in initial['items']]==[
        'Receipt matched','Expense recorded · receipt missing','Expense recorded · receipt missing',
        'Payment or transfer','Credit or deposit']
    spend,report=totals(req)
    assert len(spend['items'])==4
    assert report['summary']['net_expenses']=='76.75'
    assert report['summary']['net_recorded_cash_flow']=='-76.75'
    assert report['summary']['expense_refunds']=='2.50'
    for row in spend['items']:
        if row['vendor'].startswith('Neighborhood'):
            sdc_spending.save_expense(req,dict(expense_scope='personal',category='Groceries'),row['record_id'])
    spend,report=totals(req)
    assert report['summary']['business_expenses']=='42.25'
    assert report['summary']['personal_expenses']=='15.00'
    assert report['summary']['unclassified_expenses']=='19.50'
    assert report['summary']['order_sales_less_business_expenses']=='-42.25'
    assert len(spend['items'])==4
    assert {g['name']:g['net'] for g in report['breakdowns']['expenses_by_category']}['Groceries']=='15.00'
    assert statement_review.sdc_report(req,monthly)['items'][1]['scope']=='personal'


def test_trash_does_not_count_as_a_receipt_for_a_statement_charge(req):
    receipt=submit(req,'sdc',RECEIPT+'\nPersonal expense. Do not file.','Receipt')
    assert receipt['state']=='Review'
    sdc_mail_intake.file_ticket(req,receipt['id'],'Trash',receipt['version'])
    monthly=statement(req,activity('Media Supply','42.25'))
    row=statement_review.sdc_report(req,monthly)['items'][0]
    assert 'receipt missing' in row['status'].lower()
    spend,report=totals(req)
    assert report['summary']['business_expenses']=='0.00'
    assert len(spend['items'])==1


@pytest.mark.parametrize('statement_first',[True,False])
def test_bill_payment_and_its_matching_card_charge_count_once_in_cash(req,statement_first):
    workspaces.save(workspaces.location(req,'sdc','purchase_orders'),[
        dict(id='oak',vendor='Valley Lumber',po_number='PO-201',status='Open')])
    bill=submit(req,'sdc',BILL,'Invoice')
    assert bill['fields']['auto_filing']['collection']=='bills'
    charge=activity('Valley Lumber','140.52')
    if statement_first:
        statement(req,charge)
    receipt=RECEIPT.replace('Media Supply','Valley Lumber').replace('42.25','140.52')+'\nInvoice # VL-402'
    payment=submit(req,'sdc',receipt,'Receipt')
    assert payment['fields']['auto_filing']['collection']=='payments'
    monthly=statement(req,charge)
    assert statement_review.sdc_report(req,monthly)['items'][0]['status']=='Receipt matched'
    spend,report=totals(req)
    assert len(accounting_ledger.load(accounting_ledger.path(req,'sdc','payments')))==1
    assert len(spend['items'])==1
    assert report['summary']['net_expenses']=='140.52'
    assert report['summary']['net_recorded_cash_flow']=='-140.52'


def test_repeated_office_classification_never_turns_personal_expenses_into_business(req):
    receipt=submit(req,'sdc',RECEIPT,'Receipt')
    sdc_spending.save_expense(req,dict(expense_scope='personal',category='Other'),receipt['record_id'])
    monthly=statement(req,activity('Media Supply','42.25'))
    assert submit(req,'sdc',RECEIPT,'Receipt')['record_id']==receipt['record_id']
    line=statement_review.sdc_report(req,monthly)['items'][0]
    assert line['scope']=='personal' and line['category']=='Other'
    spend,report=totals(req)
    assert report['summary']['business_expenses']=='0.00'
    assert report['summary']['order_sales_less_business_expenses']=='0.00'
    assert report['summary']['personal_expenses']=='42.25'
    assert report['summary']['other_uncategorized_expenses']=='42.25'
    assert len(spend['items'])==1


@pytest.mark.parametrize('mode',['duplicate','different card','different receipt'])
def test_ambiguous_or_conflicting_evidence_does_not_suppress_spending(req,mode):
    workspaces.save(workspaces.location(req,'sdc','purchase_orders'),[
        dict(id='oak',vendor='Valley Lumber',po_number='PO-201',status='Open')])
    submit(req,'sdc',BILL,'Invoice')
    receipt=RECEIPT.replace('Media Supply','Valley Lumber').replace('42.25','140.52')+'\nInvoice # VL-402'
    payment=submit(req,'sdc',receipt,'Receipt')
    assert payment['fields']['auto_filing']['collection']=='payments'
    line=activity('Valley Lumber','140.52')
    if mode=='different receipt':
        csv=HEADER.rstrip()+b',Receipt Number\n'+line.rstrip()+b',Other-123\n'
        submit(req,'sdc','See attached','Monthly card statement',[('activity.csv',csv)])
    elif mode=='different card':
        statement(req,line.replace(b'-12345',b'-54321'))
    else:
        statement(req,line,line)
    spend,report=totals(req)
    assert len(spend['items'])==(2 if mode=='duplicate' else 1)
    assert not report['payments'][0].get('linked_expense_ids')
    assert all(row['included_in_cash_flow'] for row in report['expenses'])
    if mode=='duplicate':
        assert report['summary']['partial']
