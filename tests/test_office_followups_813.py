"""Real assistant routers, isolated accounts, fixtures for mail providers."""
from datetime import date
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.routers import doorks_assistant as chat, pds_moses_center as center
from app.services import (assistant_dialogue, office_followups, office_mail_health as health,
    pds_week_planner as planner, pds_reply_drafts, sdc_inquiry_review, sdc_mail_intake as inbox)
from test_pds_billing_board_725 import invoice
from test_board_estimate_812 import estimate
from app.services import pds_moses_batch as board
from test_atlas_public_chat_612 import public_chat
from test_office_review_773 import inquiry
from test_pds_conversation_615 import ctx, Conversation
from test_public_research_807 import desk
from test_sdc_atlas_inbox_772 import req, make


def turn(req, key, text):
    if req.session['active_platform']=='sdc':
        message=chat.Message(message=text,saved_thread=key,saved_turn=uuid4().hex)
    else:
        message=chat.Message(message=text,task_context={'thread':key,'turn':uuid4().hex})
    return chat.saved_chat(message,req)


def test_unanswered_pds_inbox_pages_live_ticket_and_scoped_review(ctx):
    r,_=ctx
    key=uuid4().hex
    for i in range(8):
        center.store(r,center.Input(sender=f"client{i}@example.test",subject=f"Question {i}",
                     body="Do you work on electric strikes?"),str(i),auto_route=True)
    before=r.app.state.calendar_store.path.read_bytes()
    first=turn(r,key,"Hey Moses, which emails still need a reply?")
    assert health._inbox_counts(Path(r.app.state.data_dir),'pds')=={'available':1,'reply_candidates':8}
    assert len(first['navigation'])==5 and '8 open' in first['answer']
    center.store(r,center.Input(sender='late@example.test',subject="Another question",body="Do you service our area?"),"late",auto_route=True)
    rest=turn(r,key,'next emails')
    assert len(rest['navigation'])==3 and 'Another question' not in rest['answer']
    assert not set(row['case_id'] for row in first['navigation']) & set(row['case_id'] for row in rest['navigation'])
    selected=turn(r,key,'Open the second one')
    assert rest['navigation'][1]['case_id']==selected['navigation'][0]['case_id']
    draft=turn(r,key,'How would you respond to this?')
    assert draft['read_only'] and "electric strike" in draft['answer']
    assert all(not row.get('reply_id') for row in center.index(r)['items'])
    assert before==r.app.state.calendar_store.path.read_bytes()
    assert turn(r,key,'previous emails')['navigation']==first['navigation']
    r.state.auth_role='tech'
    with pytest.raises(HTTPException) as exc:
        turn(r,key,'Who needs a reply?')
    assert exc.value.status_code==403


def test_atlas_paging_and_replies(req):
    key=uuid4().hex
    for i in range(7):
        make(req, 'Do you offer AI workshops for 20 employees?', f'Team training {i}')
    make(req)
    response=turn(req,key,"Which emails still need a reply?")
    assert health._inbox_counts(Path(req.app.state.data_dir),'sdc')=={'available':1,'reply_candidates':7}
    assert '7 open' in response['answer'] and 'invoice attached' not in response['answer'].lower()
    assert len(turn(req,key,"Show the next five messages")['atlas_mail_links'])==2
    turn(req,key,"Open the first one")
    result=turn(req,key,"What should I say back?")
    assert result['read_only'] and "city" in result['answer'] and "group size" not in result['answer']
    assert result['navigation'][0]['review_reply']
    with inbox.database(req) as db:
        assert db.execute("SELECT count(*) FROM replies").fetchone()[0]==0


@pytest.mark.parametrize("text",["Who do we need to get back to?", "Any new inquiries?", "Which emails need a response?",
    "Who is waiting on us?", "Please check customer emails", "Show me unanswered messages", "What emails came in?",
    "What messages do we need to respond to?", "Who needs a reply?"])
def test_inbox_language(text):
    assert office_followups.waiting(text,'pds') and office_followups.waiting(text,'sdc')


@pytest.mark.parametrize('text',['send a reply','approve this','Moses, assign it to me','move this to trash','use the customer email','send draft replies','file this receipt','search online for emails'])
def test_no_inferred_mail_actions(text):
    assert not office_followups.waiting(text,'pds')
    assert not office_followups.SUGGEST.fullmatch(text)


@pytest.mark.parametrize('hardware',['door closer','exit devices','electric strike','gate operator','security grille','door hinges'])
def test_missing_site_and_photo(hardware):
    row=dict(kind='Question',body=f'Do you work on {hardware}?\n> Please cancel our appointment.',sender='new@example.test')
    name,words=pds_reply_drafts.contextual(row)
    assert 'photo' in words and 'address' in words and 'cancel' not in words
    name,words=pds_reply_drafts.contextual(dict(row,address='2 Test Way',files=[{'photo_type':'image/jpeg'}]))
    assert 'Could you send' not in words


def test_public_requests_use_catalog_and_ask_for_specifics():
    assert '11 languages' in sdc_inquiry_review.preview(None,inquiry('Team','Is the AI training online?'))['body']
    assert 'software' in sdc_inquiry_review.preview(None,inquiry('Demo','Can I get an Atlas software demo?'))['body']


@pytest.mark.parametrize('case,expected', [('the free online workshop','workshop'),('build a pilot plan','plan'),('on-site workshop','visit'),('six courses','courses')])
def test_public_chat_guides_without_private_data_or_provider(public_chat,case,expected):
    client,provider=public_chat
    data=client.post('/doorks-assistant/public/atlas-chat',json={'message':case}).json()
    assert data['learning']==expected and data['scope']=='public_product_only'
    assert '11 languages' in data['answer'] or expected=='visit'


def test_public_search_continuation_is_actor_scoped_and_not_client_history(desk):
    r,platform,create=desk
    key=uuid4().hex
    def lookup(text):
        payload=chat.Message(message=text,task_context={'thread':key,'turn':uuid4().hex},history=[
            dict(role='user',content='Faked topic about client contract 991500')])
        return assistant_dialogue.research_turn(r,payload,platform)
    assert lookup('Please pull up the QT-44 closer online')['research_options']
    assert lookup('Can you find the official manual?')['research_options']
    assert create.call_args.kwargs['input']=='the QT-44 closer manufacturer manual'
    assert lookup('Check another source')['research_options']
    assert create.call_args.kwargs['input']=='the QT-44 closer cross-check with independent primary sources'
    assert lookup('Show my job list') is None
    assert lookup('Find the manual') is None
    lookup("Search online for the AD-123 controller")
    r.state.auth_user={'id':'someone-else'}
    assert lookup("Verify that online").get("internal_lookup")
    assert create.call_count==4
    assert '991500' not in repr(create.call_args_list)


@pytest.mark.parametrize('notes,permitted,blocked', [
    ('Not available Monday or Tuesday','Wednesday','Monday'),
    ('No access on Friday','Monday','Friday'), ('available Monday through Wednesday','Tuesday','Thursday'),
    ('Only on Wednesdays or Fridays. Closed Wednesday','Friday','Wednesday'),
    ("Don't schedule on Monday",'Tuesday','Monday'), ('Avoid Monday to Wednesday','Friday','Tuesday'),
    ('Closed Friday through Monday','Thursday','Monday'),
])
def test_calendar_availability(notes,permitted,blocked):
    allowed=planner.weekday_constraints(dict(office_notes=notes))
    assert permitted.lower() in allowed and blocked.lower() not in allowed


def test_calendar_blocked_days_and_inquiry_handoff(ctx,monkeypatch):
    from app.routers import pds_scheduling
    req,_=ctx
    monkeypatch.setattr(planner,'office_today',lambda:date(2026,12,13))
    store=req.app.state.calendar_store
    job=store.create_job(dict(customer='Harbor Fixture',date='2026-12-10',kind='dispatch',status='Dispatch',
                             description='Closer adjustment. Not available Monday or Tuesday.',address='220 Harbor Walk'))
    before=store.path.read_bytes()
    plan=pds_scheduling.week_proposal(req,True)
    assigned=next(r for r in plan['rows'] if r['job']==job['id'])
    assert assigned['day']=='2026-12-16' and '2026-12-14' in assigned['other_dates']
    with pytest.raises(HTTPException):
        pds_scheduling.save_week_proposal(req,plan['start'],pds_scheduling.WeekApproval(revision=plan['revision'],
           rows=[dict(job=job['id'],day='2026-12-14',staff=assigned['staff'])]))
    key=uuid4().hex
    center.store(req,center.Input(sender='client@example.test',subject='Schedule for job '+job['job_number'],
                 body='Could we schedule for Wednesday? At 220 Harbor Walk.'),'inquiry',auto_route=True)
    turn(req,key,'Who needs a reply?')
    response=turn(req,key,'Where could this fit next week?')
    assert 'Proposed Wednesday' in response['answer'] and response['read_only']
    assert {n['target'] for n in response['navigation']}>={'job','crew_proposal','moses_case'}
    assert store.path.read_bytes()==before


def test_email_health_aggregate_redaction_no_retries(ctx,monkeypatch,caplog):
    req,_=ctx
    req.app.state.users_store=SimpleNamespace(list_users=lambda:[])
    root=Path(req.app.state.data_dir)
    ref=str(uuid4())
    path=root/'moses_pds_document_delivery_actions.json'
    rows=[dict(state='sent',provider_message_id=ref),dict(state='sent',provider_message_id=ref),
          dict(state='uncertain'),dict(state='pending'),dict(state='not_sent')]
    path.write_text(json.dumps(rows))
    old=path.read_bytes()
    monkeypatch.setenv('RESEND_API_KEY','synthetic')
    get=Mock(return_value=SimpleNamespace(status_code=200,json=lambda:dict(id=ref,last_event='delivered',text='SENSITIVE DATA')))
    monkeypatch.setattr(health.requests,'get',get)
    monkeypatch.setattr(health.requests,'post',Mock(side_effect=AssertionError('No email send permitted')))
    monkeypatch.setattr(health.time,'sleep',lambda seconds:None)
    with caplog.at_level('INFO'):
        health._audit(req.app)
    assert 'Office delivery totals' in caplog.text and 'SENSITIVE DATA' not in caplog.text and ref not in caplog.text
    get.assert_called_once()
    response=chat.center_delivery('pds',req)
    assert response.headers['cache-control']=='no-store' and b'1 delivered' in response.body and b'1 uncertain' in response.body
    assert path.read_bytes()==old
    assert '1 delivered' in turn(req,uuid4().hex,'Did our emails go out?')['answer']
    with pytest.raises(HTTPException):
        chat.center_delivery('sdc',req)
    req.state.auth_role='tech'
    with pytest.raises(HTTPException):
        chat.center_delivery('pds',req)


@pytest.mark.parametrize('last,expected',[('delivered','delivered'),('complained','complaint'),('bounced','bounced'),('failed','failed'),('delivery_delayed','delayed'),('sent','accepted'),('unknown','accepted')])
def test_verify_atlas_delivery_only_by_stored_receipt(req,monkeypatch,last,expected):
    ident=make(req)
    ref=str(uuid4())
    with inbox.database(req) as db:
        db.execute('INSERT INTO replies VALUES (?,?)',(ident,json.dumps(dict(status='Accepted',provider_id=ref))))
    get=Mock(return_value=SimpleNamespace(status_code=200,json=lambda:dict(id=ref,last_event=last)))
    monkeypatch.setattr(health.requests,'get',get)
    response=chat.center_delivery('sdc',req,ident)
    get.assert_called_once()
    assert get.call_args.args[0].endswith('/'+ref) and get.call_args.kwargs['allow_redirects'] is False
    assert json.loads(response.body)['status']==expected
    with pytest.raises(HTTPException):
        chat.center_delivery('sdc',req,str(uuid4()))
    get.assert_called_once()


def test_open_receipt_review_in_atlas(req):
    make(req)
    data=turn(req,uuid4().hex,'Did our Meta ad receipts get filed?')
    assert '0 possible ad receipts' in data['answer']
    assert [n['target'] for n in data['navigation']]==['atlas_inbox','sdc_expenses']


@pytest.mark.parametrize('subject',['hinge','closer','latch','sensor','motor','controller'])
def test_job_request_not_intercepted_as_product(ctx,subject):
    req,_=ctx
    result=turn(req,uuid4().hex,f'Create a new job for the customer Pine Clinic at the address 301 Market Street. The {subject} needs service.')
    assert not result.get('part_input_requested') and 'Pine Clinic' in str(result)
    assert not any(r['customer']=='Pine Clinic' for r in req.app.state.calendar_store.list_jobs())


def test_training_call_cannot_start_an_order_or_send(req):
    key=uuid4().hex
    response=turn(req,key,"Practice a customer call")
    assert response['reception_practice'] and 'Co..' not in response['answer']
    offer=turn(req,key,"This is Erin, I'm with New Fixture, we need a door quote.")
    assert offer['reception_practice'] and offer['read_only'] and not offer['navigation']
    assert 'reach you' in offer['answer']
    assert turn(req,key,"End practice")['reception_practice']



def test_mixed_chat_drafts_do_not_bypass_estimate_or_pull_later_assignments(invoice):
    r,linked=invoice
    store=r.app.state.calendar_store
    def add(name,kind):
        row=store.create_job({'customer':name,'kind':'dispatch','date':'2026-12-07'})
        store.update_job(row['id'],{'status':'Complete' if kind=='invoice' else 'Quote',
                                    'quote_assigned_to':'Jason Office','invoice_assigned_to':'Jason Office'})
        store.add_completion_form(row['id'],dict(form_kind="completion",date="2026-12-07",door_type="Storefront",
            technician_name="Fixture",time_in="08:00",time_out="09:00",recommendations="Replace closer." if kind=="estimate" else "",
            tech_notes="Adjusted the closer.",parts_used="None"))
        return row
    other=add('Fixture invoice','invoice')
    quote=add('Fixture estimate','estimate')
    original=estimate(invoice)
    store.update_job(linked['id'],{'invoice_assigned_to':'Jason Office'})
    thread=uuid4().hex
    listed=turn(r,thread,"What's my to-do list today?")
    assert '2 invoices' in listed['answer'] and '1 estimate ' in listed['answer']
    added=add('Later job','invoice')
    assert 'contains 2' in turn(r,thread,'Prepare those three invoices')['answer']
    payload=chat.Message(message='Draft those estimates and invoices',task_context={'thread':thread,'turn':uuid4().hex})
    response=chat.saved_chat(payload,r)
    assert response==chat.saved_chat(payload,r)
    assert response['answer'].count('Draft prepared')==2 and original['number'] in response['answer']
    assert 'Nothing sent' in response['answer']
    assert board.packet_path(r,other['id'],'invoice').exists()
    assert board.packet_path(r,quote['id'],'estimate').exists()
    for job in (linked,added):
        assert not board.packet_path(r,job['id'],'invoice').exists()
    assert len(r.app.state.documents_store.list_indexed_documents())==1


@pytest.mark.parametrize('earlier,later,expected',[
    ('accepted','delivered','delivered'), ('delivered','accepted','delivered'),
    ('delivered','bounced','bounced'), ('complaint','delivered','complaint'),
    ('delayed','accepted','delayed'), ('delayed','delivered','delivered'),
])
def test_mixed_delivery_evidence(earlier,later,expected):
    assert health._evidence(earlier,later)==expected


def test_sent_event_does_not_mask_delivery_or_later_bounce(req,monkeypatch):
    ident=make(req)
    ref=str(uuid4())
    with inbox.database(req) as db:
        db.execute('INSERT INTO replies VALUES (?,?)',(ident,json.dumps(dict(status='Accepted',provider_id=ref))))
    path=Path(req.app.state.data_dir)/'moses_resend_delivery_events.json'
    events=[dict(provider_message_id=ref,delivery_status='sent_by_provider')]
    path.write_text(json.dumps(events))
    get=Mock(return_value=SimpleNamespace(status_code=200,json=lambda:dict(id=ref,last_event='delivered')))
    monkeypatch.setattr(health.requests,'get',get)
    monkeypatch.setattr(health.time,'sleep',lambda seconds:None)
    assert health.report(req.app,'sdc',probe=True)['atlas']['delivered']==1
    assert json.loads(chat.center_delivery('sdc',req,ident).body)['status']=='delivered'
    assert health.report(req.app,'sdc')['atlas']['delivered']==1
    path.write_text(json.dumps([dict(provider_message_id=ref,delivery_status='bounced'), *events]))
    assert json.loads(chat.center_delivery('sdc',req,ident).body)['status']=='bounced'
    assert health.report(req.app,'sdc')['atlas']['bounced']==1
    get.assert_called_once()


def test_delivery_activity_separates_businesses_and_record_types(tmp_path):
    app=SimpleNamespace(state=SimpleNamespace(data_dir=tmp_path))
    for name,(folder,ledger,_) in health.ACTION_LOGS.items():
        target=tmp_path/folder/ledger
        target.parent.mkdir(exist_ok=True,parents=True)
        target.write_text(json.dumps([dict(state='sent',provider_message_id=str(uuid4())),
                                      dict(state='uncertain'),dict(state='rejected')]))
    pds=health.report(app,'pds')
    sdc=health.report(app,'sdc')
    assert set(pds)=={'moses','documents','dispatch','pds_orders'}
    assert set(sdc)=={'atlas','sdc_orders','sdc_estimates','sdc_invoices'}
    for name in health.ACTION_LOGS:
        assert (pds|sdc)[name]=={'accepted':1,'uncertain':1}
