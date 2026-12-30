"""Commercial terms from the issued estimate and configured service pricing."""
from types import SimpleNamespace

from app.routers import pds_moses_center as center
from app.services import pds_customer_answers as answers
from test_customer_answers_827 import draft, issue, office, ctx


def test_materials_deposit_does_not_include_labor_or_drive_time(office):
    req,out=office
    snap=issue(req,'estimate',terms='100% Materials Deposit/Remainder Upon Complete',tax_rate=7.75,
               items=[dict(kind=k,code=k.upper(),qty=1,rate=rate,taxable=k=='part',description=k)
                      for k,rate in [('part',100),('freight',20),('labor',190),('trip',190),('fuel',20)]])
    row=draft(req,snap,'What is the deposit on this estimate?')
    assert '$127.75' in row['body'] and 'remainder is due upon completion' in row['body']
    assert not out


def test_rates_are_current_and_only_used_on_general_questions(office):
    req,out=office
    req.app.state.pricing_store=SimpleNamespace(load=lambda:dict(labor=180,crew_labor=240,trip=165,fuel=18))
    ask='What are your rates for a service call?'
    row=dict(kind='Question',sender='Robin <other@example.test>',body=ask,subject='Rates')
    plan=answers.prepare(req,row)
    assert all(x in plan['body'] for x in ('$180.00','$240.00','$165.00','$18.00'))
    assert not plan['doc']
    snap=issue(req)
    unverified=answers.prepare(req,dict(row,subject='Re: '+snap['subject'],kind='Invoice correspondence'))
    assert '$' not in unverified['body'] and not out


def test_office_reviews_customer_po_changes(office):
    req,out=office
    snap=issue(req)
    row=dict(kind='Invoice correspondence',sender='Casey <manager@example.test>',
             subject='Re: '+snap['subject'],body='I’ve sent an updated PO, please change to PO-9921.')
    plan=answers.prepare(req,row)
    assert 'authorized amount' in plan['body'] and 'portal' in plan['body']
    assert plan['doc']['po_number']=='AB-7502' and not out


def test_schedule_questions_keep_requested_time_window():
    row=dict(kind='Estimate correspondence',sender='Customer <customer@example.test>',
             subject='Re: Estimate #RE00781',body='Could we schedule the installation early Thursday if the parts arrive?')
    assert not answers.cue(row)
    reply=center.suggested_reply(row)
    assert 'early Thursday' in reply and 'parts' in reply


def test_polite_close_does_not_reopen_billing(office):
    req,out=office
    row=dict(kind='Invoice correspondence',sender='Customer <customer@example.test>',
             subject='Re: Invoice #JS00827', body='Thanks!')
    assert 'welcome' in center.suggested_reply(row,req) and not out
