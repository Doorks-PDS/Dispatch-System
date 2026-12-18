"""Use simulated provider deliveries and workspace-local test stores."""
from uuid import uuid4

import pytest

from app.routers import accounting_ledger as ledger, pds_moses_center as center, receipts
from app.services import mail_finance, pds_payment_evidence as evidence, sdc_mail_intake as atlas
from test_inbound_actions_798 import deliver, req, ctx, RECEIPT
from test_mail_finance_776 import submit, CSV


PAYMENT = """Supplier: Example Goods
Invoice # INV-4002
Payment date: 12/05/2026
Payment amount: $42.25
Confirmation # TX-110"""
FUEL = """Merchant: Fuel Stop
Employee: Test Driver
Receipt # R-550
Transaction date: 2026-12-03
Regular unleaded
Amount paid: $42.25
Visa ending in 1324"""
PAYMENT_ROW = dict(id='test', direction='sent', party='Example Goods', date='2026-12-05',
                   amount='42.25', payment_reference='TX-110', reference_id='INV-4002')


@pytest.mark.parametrize('marker',['Reply example','[example]', 'For training', 'Training example'])
def test_forwarded_examples_excluded_before_actions(req,monkeypatch,marker):
    def fail(*a, **kw):
        pytest.fail('an example was sent to live work automation')
    monkeypatch.setattr(center.pds_ready_work,'prepare',fail)
    monkeypatch.setattr(center.pds_visit_watch,'consume',fail)
    body=marker+'\n---------- Forwarded message ----------\nFrom: Supply <order@example.test>\n\n'+RECEIPT
    row=deliver(req,monkeypatch,'FW: Your receipt',body)
    assert row['reply_example'] and row['kind']=='Question' and row['state']=='Review' and row['mail_trust']=='office'
    assert not row.get('auto_intake') and not row.get('auto_filing')
    assert not evidence.example('Fwd: Your receipt',body[len(marker):]+'\n'+marker,'office@example.test')
    item=center.Input(subject='FW: Your receipt',body=body,sender='office@example.test')
    source=str(uuid4())
    ident=atlas.ingest(req,source,item,[],[],automatic=True)
    mail_finance.process(req,'sdc',source)
    with atlas.database(req) as db:
        result=atlas.ticket(db,ident)
    assert result['fields']['reply_example'] and result['state']=='Review' and not result['fields'].get('auto_intake')


@pytest.mark.parametrize(('party','direction'), [('Supplier','sent'),('Customer','received')])
def test_link_exact_payment_only_without_mutation(req,monkeypatch,party,direction):
    body=PAYMENT.replace('Supplier:',party+':')
    path=ledger.path(req,'pds','payments')
    ledger.write(ledger.path(req,'sdc','payments'),[dict(PAYMENT_ROW,direction=direction)])
    first=deliver(req,monkeypatch,'FW: Payment confirmation',body)
    assert first['kind']=='Payment inquiry' and first['state']=='Review' and first.get('auto_reason'), first
    assert not path.exists()
    ledger.write(path,[dict(PAYMENT_ROW,direction=direction)])
    before=path.read_bytes()
    row=deliver(req,monkeypatch,'FW: Payment confirmation',body)
    assert row['state']=='Approved' and row['payment_id']=='test' and row['payment_confirmation']['reference']=='TX-110',row
    assert not row['auto_filing']['created'] and row['history'][-1]['action']=='Linked existing accounting record'
    assert path.read_bytes()==before
    mail_finance.retract(req,'pds',row['id'],row['version'],'qa')
    assert path.read_bytes()==before


@pytest.mark.parametrize('change',['failed','partial','second','reference','spoof','untrusted','hold','ambiguous'])
def test_payment_questions_and_mismatches_stay_open(req,monkeypatch,change):
    path=ledger.path(req,'pds','payments')
    ledger.write(path,[PAYMENT_ROW]+([dict(PAYMENT_ROW,id='other')] if change=='ambiguous' else []))
    before=path.read_bytes()
    body=PAYMENT
    if change in ('failed','partial'):body+='\nPayment '+change
    if change=='second':body+='\nInvoice # X-90421'
    if change=='reference':body=body.replace('TX-110','TX-112')
    if change=='hold':body='Hold this\nFrom: AP <info@example.test>\n'+body
    row=deliver(req,monkeypatch,'FW: Payment confirmation',body,auth='fail' if change=='spoof' else 'pass',
                sender='outsider@example.test' if change=='untrusted' else 'office@example.test')
    assert row['state']=='Review' and row['payment_confirmation'] and row.get('auto_reason') and not row.get('auto_filing'),row
    assert path.read_bytes()==before


def test_card_balance_is_not_spend(req,monkeypatch):
    row=deliver(req,monkeypatch,'FW: Credit card payment confirmation',FUEL)
    assert row['payment_confirmation']['kind']=='Card balance payment' and row['auto_reason']
    assert not receipts._load(receipts._paths(req)[1])
    assert not ledger.load(ledger.path(req,'pds','payments'))


def test_fuel_receipt_and_duplicate_with_another_reference(req,monkeypatch):
    row=deliver(req,monkeypatch,'FW: Fuel receipt',FUEL)
    assert row.get('auto_filing',{}).get('created'),row
    duplicate=deliver(req,monkeypatch,'FW: Fuel receipt',FUEL.replace('R-550','R-551'))
    assert duplicate['state']=='Review' and duplicate.get('auto_reason')
    saved,=receipts._load(receipts._paths(req)[1])
    assert saved['category']=='Fuel' and saved['card_last4']=='1324' and saved['employee']=='Test Driver'
    assert saved['authorization_status']=='Pending Authorization'


def test_safeguards_and_activity_header(req,monkeypatch):
    row=deliver(req,monkeypatch,'FW: Fuel receipt','Is this correct?\nFrom: Fuel <test@fuels.example>\n'+FUEL)
    assert row['state']=='Review' and row.get('auto_reason')
    assert not receipts._load(receipts._paths(req)[1])
    row=submit(req,'pds','Attached.','Account activity',[('activity.csv',CSV)])
    assert row['kind']=='Financial statement' and row['auto_filing']['collection']=='statements',row
