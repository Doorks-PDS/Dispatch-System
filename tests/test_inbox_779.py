import json
from pathlib import Path
from uuid import uuid4
import pytest
from app.routers import pds_moses_center as center
from app.services import mail_finance as finance, sdc_mail_intake as atlas
from test_sdc_atlas_inbox_772 import req, BILL
from test_pds_conversation_615 import ctx
from test_pds_payroll_712 import calc, card


def deliver(req, monkeypatch, sender, subject, body, recipient='atlas', auth='pass'):
    ident=str(uuid4())
    monkeypatch.setattr(center,'provider',lambda _: {'from':sender,'subject':subject,'text':body,'authentication':{'dmarc':auth}})
    event={'type':'email.received','data':{'email_id':ident,'to':[recipient+'@team.resend.app']}}
    result=center.receive(req,event)
    center.receive(req,event)
    if recipient=='atlas':
        with atlas.database(req) as db:return atlas.ticket(db,result['id'])
    with center.database(req) as db:return json.loads(db.execute('SELECT data FROM cases WHERE id=?',(result['id'],)).fetchone()[0])


@pytest.mark.parametrize('recipient,auth,files',[('atlas','pass',True),('atlas','fail',False),('moses','pass',False)])
def test_delivery_approval_and_undo(req,monkeypatch,recipient,auth,files):
    from app.routers import workspaces
    workspaces.save(workspaces.location(req,'sdc','purchase_orders'),[dict(id='po1',po_number='PO-201',vendor='Valley Lumber')])
    row=deliver(req,monkeypatch,'supplier@example.test','Supplier invoice attached',BILL,recipient,auth)
    assert bool(row.get('fields',row).get('auto_filing'))==files
    if files:
        finance.retract(req,'sdc',row['id'],row['version'],'office')
        with atlas.database(req) as db:assert atlas.ticket(db,row['id'])['state']=='Review'


@pytest.mark.parametrize('sender,linked',[('buyer@example.test',True),('other@example.test',False)])
def test_ar_correspondence(req,monkeypatch,sender,linked):
    path=Path(req.app.state.data_dir)/'business_workspaces/sdc/receivables.json'
    path.parent.mkdir(parents=True,exist_ok=True)
    original=json.dumps([dict(id='a',invoice_number='SDC-123',billing_email='buyer@example.test',total=50)])
    path.write_text(original)
    row=deliver(req,monkeypatch,sender,'Remittance advice','We paid your invoice SDC-123.')
    assert bool(row['fields'].get('auto_filing'))==linked
    if linked:finance.retract(req,'sdc',row['id'],row['version'],'office')
    assert path.read_text()==original


def test_historical_sick_card_is_reported_once():
    sick=card(start_time='',end_time='',date='2026-12-11',notes="I'm out sick.")
    person=calc([sick])
    assert person['totals']['reported_timecards']==person['totals']['sick_days']==1
    assert person['totals']['worked']==person['totals']['gross']==0
    assert person['days'][0]['sick'][0]['source']=='timecard'


def test_estimate_scope_review():
    row=center.prepare_estimate({'scope':'Good morning,\nPlease install replacement hardware.\nThanks\nDesk'})
    assert 'Which hardware' in row['scope_question']
    assert 'Good morning' not in row['proposal'] and 'Desk' not in row['proposal']


def test_assignment_wording_and_quoted_old_dispatch():
    from app.services.pds_intake_evidence import provider_dispatch
    order={'site':'Example Store'}
    assert provider_dispatch('New dispatch','Work order #411 was assigned to your company.',order)
    assert not provider_dispatch('Re: Dispatch','Shipment tracking is attached.\nOn Monday, Pat wrote:\nWork order #411 was assigned to your company.',order)


def test_approval_and_visit_do_not_book_appointment():
    from app.services.pds_estimate_replies import reference,scheduling_request
    text='Approved RE00167. Could you come by on Monday?'
    assert reference('Re: RE00167',text)==('RE00167',True)
    assert scheduling_request(text)[1]=='Monday'
    assert not reference('Re: RE00167','Approved only if you can come by Monday.')[1]


def test_atlas_can_find_completed_filing(req,monkeypatch):
    from types import SimpleNamespace
    from test_mail_finance_776 import RECEIPT
    row=deliver(req,monkeypatch,'supplier@example.test','Your receipt',RECEIPT)
    answer=atlas.chat(req,SimpleNamespace(message='What did you automatically file?'))
    assert answer['atlas_mail_links'][0]['case_id']==row['id']
    assert 'automatically filed' in answer['answer']


def test_email_estimate_matches_saved_parts_and_preserves_customer_supply(ctx,monkeypatch):
    from app.services import pds_estimate_intake
    from test_office_intake_payroll_778 import intake
    from test_moses_center_741 import decide
    req,_=ctx
    monkeypatch.delenv('OPENAI_API_KEY',raising=False)
    monkeypatch.setattr(pds_estimate_intake,'_read_parts_catalog',lambda path:{'items':[dict(id='a',part_number='DL2700',description='Electronic lock')]})
    row=intake(req,'buyer@example.test','Request for estimate','Please provide a quote to install two DL2700 locks.')
    if row['routing_pending']:row=decide(req,row,'Approve routing',kind='Estimate request')
    row=decide(req,row,'Save review',customer='Example Customer',scope='Please install two DL2700 locks.')
    draft=center.intake_estimate_draft(req,row['id'],row['version'])
    assert draft['parts'][0]['exact'] and draft['parts'][0]['qty']==2
    row=decide(req,row,'Save review',scope='Install two DL2700 locks. The customer will supply both locks.')
    draft=center.intake_estimate_draft(req,row['id'],row['version'])
    assert not draft['parts'] and 'DL2700' in draft['proposal']
