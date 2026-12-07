from unittest.mock import Mock
import json

import pytest
from app.routers import pds_phone_intake as phone
from app.services import assistant_dialogue, assistant_fallback, reception_evidence
from test_moses_office_662 import desk
from test_pds_conversation_615 import ctx
from test_jesus_studio_697 import req
from test_business_assistants_710 import office_chat, studio_chat
from test_pds_phone_and_chat_660 import calls


def test_phone_context_requires_real_gateway_and_scopes_claims(calls,desk):
    client,body,headers,_=calls
    req,account=desk
    client.app.state.crm_store=req.app.state.crm_store
    client.app.state.address_store=req.app.state.address_store
    call=dict(body['call'],from_number='+1 (619) 555-0142')
    def send(**fields):
        result=client.post('/pds-phone/caller-context',json={'call':call,'args':fields},headers=headers)
        assert result.is_success,result.text
        return result.json()
    assert not send()['matched']
    assert 'company' in send(contact='Dana Example')['next_question']
    yes=send(company='Alexandria Properties',address='9191 Town Center Drive')
    assert yes['matched'] and yes['site']=='confirmed'
    assert not send(company='Another Company')['matched']
    assert send(company='Alexandria Properties',address='100 New St')['site']=='new'
    assert client.post('/pds-phone/caller-context',json={'call':call,'args':{}}).status_code==403
    assert '9191' not in str(send()) and '0142' not in str(yes)


def test_caller_capacity_handles_glass_uncertain_crew_and_bookings(desk,monkeypatch):
    req,_=desk
    from app.routers import pds_scheduling
    roster=[dict(id='a',name='Field One',role='tech'),dict(id='b',name='Field Two',role='tech')]
    monkeypatch.setattr(pds_scheduling,'_people',lambda *_:roster)
    day=reception_evidence.office_today().isoformat()
    def check(size):
        return reception_evidence.capacity(req,'today','broken glass',size)
    assert 'panel' in check(None)
    assert 'may be an opening' in check(2)
    visit=req.app.state.calendar_store.create_job(dict(customer='Private',date=day,status='Scheduled'))
    req.app.state.calendar_store.update_job(visit['id'],{'assigned_employee_ids':['a']})
    assert 'don’t see a clear crew' in check(2)
    req.app.state.timeoff_store.list_items=lambda **kw:[dict(status='approved',employee_id='b',start_date=day)]
    assert 'don’t see a clear crew' in check(1)
    assert 'Private' not in check(2) and 'Field One' not in check(2)


@pytest.mark.parametrize('msg',['Search the web for Alexandria Properties','Google who is on the schedule today',
                                'Search the web for our parts on order','Google Dana Example','Search the web for the sales report','Google a controller manual at 899 Pine Street'])
def test_internal_reference_never_uses_public_transport(desk,monkeypatch,msg):
    r,_=desk
    monkeypatch.setenv('DOORKS_MOSES_WEB_SEARCH_ENABLED','true')
    monkeypatch.setenv('OPENAI_API_KEY','private-test')
    import openai
    monkeypatch.setattr(openai,'OpenAI',Mock(side_effect=AssertionError))
    first=assistant_dialogue.public_search(r,msg,'pds')
    assert first['internal_lookup']
    assert assistant_fallback.after_explicit_search(r,msg,'pds',first)==first


def test_reception_rehearsal_and_scoped_teaching(req,monkeypatch):
    monkeypatch.setenv("DOORKS_ASSISTANT_OWNER_ID","owner")
    send=studio_chat(req)
    proposal=send('Teach receptionist: Greet callers with “Thanks for reaching Saddleback.”')
    send(proposal['assistant_review']['approve'])
    assert 'Thanks for reaching Saddleback.' in send('Practice a customer call')['answer']
    assert 'Jason' in send('Can I speak to Jason?')['answer']
    assert 'number' in send('Yes')['answer']
    assert '619-555-0128' in send('619-555-0128')['answer']
    assert 'No request was sent' in send('yes please')['answer']


def test_reception_accepts_a_new_site_without_saving_a_ticket(desk):
    request, _ = desk
    send = office_chat(request)
    before = request.app.state.calendar_store.list_jobs()
    send("Practice a customer call")
    assert "new service location" in send("I'm with Alexandria Properties, our closer sticks at 42 Hawthorn Road.")["answer"]
    assert "callback number" in send("Yes")["answer"]
    assert "pass those details" in send("619-555-0199")["answer"]
    handoff = send("Yes please")["answer"]
    assert "42 Hawthorn Road" in handoff and "No request was sent" in handoff
    assert request.app.state.calendar_store.list_jobs() == before


def test_studio_order_uses_printed_reference_and_forgets_it_on_company_change(req):
    from app.routers import workspaces
    workspaces.save(workspaces.location(req, "sdc", "orders"), [
        dict(id="0011223388", customer="Cedar Mill", ref="WD-017", status="In Production"),
        dict(id="4455667788", customer="Cedar Mill", order_number="WD-018", status="Shipped"),
        dict(id="8899001188", customer_name="Oak Mill", ref="WD-300", status="Delivered"),
    ])
    send = studio_chat(req)
    send("Practice a customer call")
    assert "more than one order" in send("I'm with Cedar Mill. Can you check my production order status?")["answer"]
    assert "Shipped" in send("The order reference is WD-018.")["answer"]
    assert "Delivered" in send("Actually, we're with Oak Mill.")["answer"]
    assert "match that order" in send("Order #WD-017")["answer"]


def test_search_keeps_names_from_sdc_sales_records_private(req, monkeypatch):
    from app.routers import pds_parts_store, sdc_door_quotes, workspaces
    workspaces.save(workspaces.location(req, "sdc", "orders"), [
        {"customer_name":"Cedar Mill", "ref":"WD-018"}])
    workspaces.save(sdc_door_quotes._records_path(req), [{"full_name":"Robin Doorbuyer"}])
    pds_parts_store._save(pds_parts_store._orders_path(req), [{"customer_name":"Casey Partbuyer"}])
    import openai
    monkeypatch.setattr(openai, "OpenAI", Mock(side_effect=AssertionError))
    for term in ["Cedar Mill", "WD-018", "Robin Doorbuyer", "Casey Partbuyer"]:
        result = assistant_dialogue.public_search(req, "Google " + term, "sdc")
        assert result["internal_lookup"]
