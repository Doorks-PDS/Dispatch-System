"""Run multi-turn creation and scheduling through the same chat entry point as the UI."""
import pytest
from app.routers import doorks_assistant as chat
from test_moses_office_662 import Dialog, ctx, desk


def reviewed_turn(dialog, message):
    # Include the manual and parts routers, which run before the task engine in the UI.
    result = chat.saved_chat(dialog.payload(message), dialog.r)
    dialog.version = result.get("task_version", dialog.version)
    return result


@pytest.mark.parametrize("kind,scope", [
    ("estimate", "Replace the side door closer."),
    ("estimate", "Add a closer to the side door."),
    ("invoice", "Adjusted the closer latch speed."),
    ("invoice", "We tested the automatic door that keeps cycling."),
])
def test_reviewed_scope_stays_in_the_document(desk, kind, scope):
    req, _ = desk
    dialog = Dialog(req)
    reviewed_turn(dialog, f"Could you start an {kind} for me?")
    reviewed_turn(dialog, "Alexandria Properties")
    result = reviewed_turn(dialog, scope)
    card = result["standalone_" + kind]
    assert card["customer"] == "Alexandria Properties"
    assert card["scope"].rstrip(".") == scope.rstrip(".")
    assert not result.get("part_input_requested")
    assert len(req.app.state.calendar_store.list_jobs()) == 1


def test_technical_question_does_not_consume_pending_scope(desk):
    req, _ = desk
    dialog = Dialog(req)
    reviewed_turn(dialog, "Start an estimate for Alexandria Properties.")
    question = "Which replacement motor fits an MC521?"
    assert "controller family" in reviewed_turn(dialog, question)["answer"]
    other = Dialog(req)
    assert "manufacturer" in reviewed_turn(other, "Replace the side door closer.")["answer"]
    result = reviewed_turn(dialog, "Replace the side door closer.")
    assert result["standalone_estimate"]["customer"] == "Alexandria Properties"


def test_read_only_writeup_accepts_equipment_notes(desk):
    req, _ = desk
    prompt = chat.saved_chat(chat.Message(message="Draft an estimate"), req)["answer"]
    scope = "Replace the side door closer."
    reply = chat.saved_chat(chat.Message(message=scope, history=[{"role": "assistant", "content": prompt}]), req)
    assert reply["read_only"] and scope in reply["answer"] and "Proposal Includes" in reply["answer"]


def test_hardware_reply_goes_to_pending_purchase_order(desk):
    req, _ = desk
    dialog = Dialog(req)
    reviewed_turn(dialog, "Start a purchase order.")
    prompt = reviewed_turn(dialog, "Coastal Supply")
    assert "quantities" in prompt["answer"]
    result = reviewed_turn(dialog, "Two replacement door closers.")
    editor = next(row["editor"] for row in result["navigation"] if row["target"] == "purchase_editor")
    assert editor["vendor"] == "Coastal Supply"
    assert editor["line_items"][0]["item"] == "replacement door closers"
    assert editor["line_items"][0]["quantity"] == 2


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


@pytest.mark.parametrize('kind,work',[('invoice','We replaced the closer.'),('estimate','Replace the closer.'),
                                      ('invoice','Adjusted the closer latch speed.')])
def test_scope_before_customer(desk,kind,work):
    req,_=desk
    dialog=Dialog(req)
    reviewed_turn(dialog,'Make me an '+kind)
    followup=reviewed_turn(dialog,work)
    assert 'customer' in followup['answer'].lower() and 'standalone_'+kind not in followup
    draft=reviewed_turn(dialog,'The customer is Alexandria Properties')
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
