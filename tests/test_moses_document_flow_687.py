"""Run multi-turn creation and scheduling through the same chat entry point as the UI."""
import pytest
from test_moses_office_662 import Dialog, ctx, desk


@pytest.mark.parametrize('kind', ['estimate','invoice'])
def test_documents_keep_the_task_without_a_job(desk,kind):
    req,_=desk
    dialog=Dialog(req)
    first=dialog.turn(f'Could you start an {kind} for me?')
    assert 'customer' in first['answer'].lower() and 'visit' not in first['answer'].lower()
    second=dialog.turn('Alexandria Properties')
    assert 'work' in second['answer'].lower() and 'Alexandria Properties' in second['answer']
    draft=dialog.turn('Replace the front closer.' if kind=='estimate' else 'We replaced the front closer.')
    assert draft['standalone_'+kind]['customer']=='Alexandria Properties'
    assert 'front closer' in draft['standalone_'+kind]['scope']
    assert len(req.app.state.calendar_store.list_jobs())==1


def test_invoice_has_customer_and_work_in_one_message(desk):
    req,_=desk
    reply=Dialog(req).turn('Create an invoice for Alexandria Properties. We adjusted the main entry.')
    assert reply['standalone_invoice']['customer']=='Alexandria Properties'
    assert 'adjusted the main entry' in reply['standalone_invoice']['scope']


def test_purchase_order_asks_for_supplier_and_keeps_items(desk):
    req,_=desk
    dialog=Dialog(req)
    first=dialog.turn('Start a purchase order for two bronze hinges.')
    assert 'supplier' in first['answer'].lower() and 'visit' not in first['answer'].lower()
    reply=dialog.turn('Coastal Supply')
    editor=next(row['editor'] for row in reply['navigation'] if row['target']=='purchase_editor')
    assert editor['vendor']=='Coastal Supply'
    assert editor['line_items'][0]['item']=='bronze hinges'
    assert editor['line_items'][0]['quantity']==2
    assert not editor.get('job_id')


def test_keep_both_dates_when_customer_arrives_last(desk):
    req,_=desk
    store=req.app.state.calendar_store
    job=store.create_job(dict(customer='Park Offices',date='2026-12-07'))
    store.create_job(dict(customer='Sea Offices',date='2026-12-07'))
    dialog=Dialog(req)
    dialog.turn('Move a job to Wednesday December 9.')
    reply=dialog.turn('It is currently on Monday December 7.')
    assert 'visit' in reply['answer'].lower()
    review=dialog.turn('Park Offices')
    assert '2026-12-07 → 2026-12-09' in review['answer'] and review.get('task_decision')
    assert store.get_job(job['id'])['date']=='2026-12-07'
    dialog.turn('Yes confirm')
    assert store.get_job(job['id'])['date']=='2026-12-09'


@pytest.mark.parametrize('kind,work',[('invoice','We replaced the closer.'),('estimate','Replace the closer.')])
def test_scope_before_customer(desk,kind,work):
    req,_=desk
    dialog=Dialog(req)
    dialog.turn('Make me an '+kind)
    followup=dialog.turn(work)
    assert 'customer' in followup['answer'].lower() and 'standalone_'+kind not in followup
    draft=dialog.turn('The customer is Alexandria Properties')
    assert work.rstrip('.') in draft['standalone_'+kind]['scope']
    assert draft['standalone_'+kind]['customer']=='Alexandria Properties'
    updated=dialog.turn('Change the customer to Park Offices')
    assert updated['standalone_'+kind]['customer']=='Park Offices'
    assert updated['standalone_'+kind]['scope']==draft['standalone_'+kind]['scope']


def test_repeat_move_with_same_named_customer_preserves_destination(desk):
    req,_=desk
    store=req.app.state.calendar_store
    first=store.create_job(dict(customer='Palm Plaza',date='2026-12-07'))
    store.create_job(dict(customer='Palm Plaza',date='2026-12-08'))
    dialog=Dialog(req)
    dialog.turn('Reschedule Palm Plaza to December 10.')
    result=dialog.turn('Move the Palm Plaza job from December 7.')
    assert result['task_decision'] and '2026-12-07 → 2026-12-10' in result['answer']
    dialog.turn('cancel')
    assert store.get_job(first['id'])['date']=='2026-12-07'


def test_invoice_with_terms_and_jobsite(desk):
    req,_=desk
    result=Dialog(req).turn('Draft an invoice for Alexandria Properties at 9191 Town Center Drive. We tested the entrance. Net 30.')
    draft=result['standalone_invoice']
    assert draft=={'customer':'Alexandria Properties','address':'9191 Town Center Drive','terms':'Net 30','scope':'We tested the entrance'}
