"""Only disposable PDS stores, local email capture and simulated Desktop responses."""
from datetime import datetime, timezone
import pytest
from fastapi import HTTPException

from app.routers import accounting_ledger as ledger
from app.services import pds_invoice_tracker as tracker, pds_billed_tax as billed
from app.services import pds_moses_batch as board
from test_billing_outbox_809 import ctx, invoice, ready as prepared, review, approve
from test_inbound_actions_798 import req, deliver
from test_period_activity_803 import activity
from test_pds_tracker_683 import (BASE, confirmed, ready, client, begin, send, response, element, accept, close)


def local(req, number):
    return next(r for r in tracker.status(req, None)['invoices'] if r['number']==number)


@pytest.mark.parametrize('delivery',['batch','upload','email'])
def test_preview_is_not_billed_or_overdue_until_issued(prepared,delivery):
    req,job,_,sent=prepared
    preview=review(req,job)
    number=preview['number']
    tax=lambda: [r for r in billed.rows(req) if r['number']==number]
    row=local(req,number)
    assert not tax() and not sent
    assert row['awaiting_issue'] and row['status']=='Not sent' and row['due_in'] is None
    assert not row['next_date'] and row['balance'] is None and not row['sent']
    if delivery=='batch':
        assert approve(req,preview)['sent']
    else:
        version=board.upload_status(req,'invoice',number)['version']
        board.record_upload(req,'invoice',number,version,True,method=delivery)
    row=local(req,number)
    assert not row.get('awaiting_issue') and row['due_in'] is not None
    assert len(tax())==1
    if delivery!='batch':
        assert not sent and not row['sent']
        board.record_upload(req,'invoice',number,version,False,method=delivery)
        assert local(req,number)['awaiting_issue'] and not tax()


def test_partial_payment_from_web_connector_reconciles_by_both_numbers(client,ready):
    auth,_=ready
    number,fields=confirmed(client,ready,'invoice')
    def sync(balance,amounts):
        ticket,_=begin(client,auth)
        rs=response(send(client,ticket),statusSeverity='Info')
        ret=element(rs,'InvoiceRet',dict(fields,BalanceRemaining=balance))
        for i,amount in enumerate(amounts):
            element(ret,'LinkedTxn',dict(TxnType='ReceivePayment',TxnID='receipt'+str(i),
                                          TxnDate='2026-12-10',Amount='-'+amount))
        assert accept(client,ticket,rs)=='100'
        close(client,ticket)
        return next(r for r in client.get(BASE+'/tracker').json()['invoices'] if r['number']==number)
    row=sync('57.75',['50.00'])
    assert not row['closed'] and row['balance']=='57.75' and not row.get('awaiting_issue')
    for ref in (number,'683','Invoice #'+number,'QB #683'):
        manual=dict(party=row['customer'],reference_id=ref,direction='received',date='2026-12-10',amount='50')
        result=activity(linked=[row],payments=[manual])
        assert [e['amount'] for e in result['entries']]==[5000],ref
        assert len(result['flags'])==1
    # An actual distinct reference that contains the same digits is not an alias.
    distinct = activity(linked=[row], payments=[dict(manual,reference_id='INV683')])
    assert len(distinct['entries'])==2 and not distinct['flags']
    row=sync('0',['50.00','57.75'])
    assert row['closed'] and not row['next_date']
    assert [r['amount'] for r in activity(linked=[row])['entries']]==[5000,5775]


def test_moses_customer_remittance_links_existing_entry_never_creates_cash(req,monkeypatch):
    path=ledger.path(req,'pds','payments')
    payment=dict(id='posted',direction='received',party='Example Office',date='2026-12-10',
                 reference_id='JS00809',payment_reference='PAY-113',amount='50.00')
    ledger.write(path,[payment])
    original=path.read_bytes()
    body='Customer: Example Office\nInvoice # JS00809\nPayment date: 12/10/2026\nPayment amount: $50.00\nConfirmation # PAY-113'
    for text in (body,body,body+'\nPayment pending',body.replace('50.00','150.00')):
        message=deliver(req,monkeypatch,'FW: Payment confirmation',text)
        assert message['kind']=='Payment inquiry'
        if text==body:
            assert message['state']=='Approved' and message['payment_id']=='posted'
        else:
            assert message['state']=='Review' and not message.get('payment_id')
        assert path.read_bytes()==original
    assert [e['amount'] for e in activity(payments=ledger.load(path))['entries']]==[5000]


def test_net_45_against_stale_qb_keeps_partial_balance_and_correct_due(prepared):
    req,job,_,sent=prepared
    preview=review(req,job)
    number=preview['number']
    store=req.app.state.documents_store
    store.update_document(number+'.pdf',dict(date='2026-12-07',terms='Net 45'))
    now=datetime(2026,12,21,19,tzinfo=timezone.utc)
    previous=[dict(completed_at='2026-12-10T01:00:00+00:00',snapshot=dict(due_date='2026-12-07'))]
    header=dict(qb_number='683',as_of=now.isoformat(),due='2026-12-07',terms='Due on receipt',
                balance='57.75',total='107.75')
    row,when=tracker.evaluate(req,{},number,previous,{},now,{}, {number:dict(desktop_header=header)}, {})
    assert row['due']=='2027-01-21' and row['due_in']==31 and row['terms_review']
    assert not when and not row['next_date'] and row['balance']=='57.75' and not sent
    with pytest.raises(HTTPException):tracker.check_manual_reminder(row)
