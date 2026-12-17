from concurrent.futures import ThreadPoolExecutor
from datetime import date

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.routers import doorks_assistant as assistant, pds_phone_intake as phone
from app.services import moses_schedule_lookup as schedule
from app.services.pds_visit_slot import awaits_crew
from app.services.calendar_store import CalendarStore
from test_pds_conversation_615 import ctx, Conversation
from test_pds_quick_reminders_624 import office, BASE, DAY


@pytest.fixture
def calls(tmp_path, monkeypatch):
    monkeypatch.setenv("DOORKS_DATA_DIR", str(tmp_path))
    app = FastAPI()
    app.include_router(phone.router)
    app.state.calendar_store = CalendarStore(tmp_path)
    secret = 'fixture-only-credential-' * 2
    monkeypatch.setenv('PDS_PHONE_INTAKE_SECRET', secret)
    monkeypatch.setenv('PDS_PHONE_AGENT_ID','agent_pilot')
    body = {'name':'save_intake','call':{'call_id':'call_q1','agent_id':'agent_pilot'},
            'args':{'kind':'dispatch','customer':'Acme','address':'101 Main St','phone':'619-555-0100',
                    'contact':'Jill','job_notes':'Front entry binds','confirmed':True}}
    return TestClient(app), body, {'Authorization':'Bearer '+secret}, app.state.calendar_store


@pytest.mark.parametrize('kind',['dispatch','sales_lead'])
def test_phone_writes_one_ticket_across_concurrent_retries(calls, kind):
    client, body, headers, store = calls
    body['args']['kind'] = kind
    with ThreadPoolExecutor(4) as pool:
        responses = list(pool.map(lambda _:client.post('/pds-phone/intake',json=body,headers=headers),range(4)))
    assert all(r.status_code==200 for r in responses),[r.text for r in responses]
    assert len({r.json()['reference'] for r in responses}) == 1
    assert responses[0].json()['appointment_confirmed'] is False
    jobs = [r for r in store.list_jobs() if r.get('created_by')=='pds-phone']
    assert len(jobs)==1 and jobs[0]['kind']==kind and jobs[0]['contact']=='Jill'
    assert awaits_crew(jobs[0]) == (kind=='dispatch')
    body['args']['address'] = '102 Main St'
    assert client.post('/pds-phone/intake',json=body,headers=headers).status_code == 409
    assert store.get_job(jobs[0]['id'])['address']=='101 Main St'


@pytest.mark.parametrize('case,code',[('off',503),('wrong_key',403),('other_agent',403),('unconfirmed',422),('unconfirmed_word',422),('no_callback',422),('invented_action',422)])
def test_phone_rejects_unconfirmed_or_misconfigured_call(calls,case,code,monkeypatch):
    client,body,headers,store = calls
    if case=='off': monkeypatch.delenv('PDS_PHONE_AGENT_ID')
    if case=='wrong_key': headers={}
    if case=='other_agent': body['call']['agent_id']='another'
    if case=='unconfirmed': body['args']['confirmed']=False
    if case=='unconfirmed_word': body['args']['confirmed']='yes'
    if case=='no_callback': body['args']['phone']='not a phone'
    if case=='invented_action': body['args']['kind']='post_payment'
    assert client.post('/pds-phone/intake',json=body,headers=headers).status_code==code
    assert not any(j.get('created_by')=='pds-phone' for j in store.list_jobs())


@pytest.mark.parametrize('question,day,mode',[
    ("What's the schedule look like for tomorrow?",'2026-12-04','day'),
    ("Show me the schedule for next Friday",'2026-12-11','day'),
    ("What's the schedule for two weeks from now?",'2026-12-17','day'),
    ("What's on our schedule next week?",'2026-12-07','week'),
    ("Show our weekly schedule",'2026-11-30','week'),
    ("Show our schedule for the week of 2027-01-01",'2026-12-28','week')])
def test_real_moses_turn_opens_date_card(ctx,monkeypatch,question,day,mode):
    request,_=ctx
    monkeypatch.setattr(schedule,'office_today',lambda:date(2026,12,3))
    result = assistant.chat(Conversation(request).payload(question),request)
    assert 'schedule_card' in result,result
    assert (result['schedule_card']['day'],result['schedule_card']['mode'])==(day,mode)


def test_week_navigation_is_private_and_scoped(ctx):
    req,_=ctx
    req.state.auth_user={'id':'u-d','name':'Drew Hill'}
    req.state.auth_role='tech'
    card=assistant.chat_schedule(req,'2026-12-01','week','')
    assert card['person']=='d' and len(card['visits'])==1 and card['visits'][0]['customer']=='Example Co'
    with pytest.raises(HTTPException) as error:
        assistant.chat_schedule(req,'2026-12-01','week','j')
    assert error.value.status_code==403


def test_chat_opens_one_saved_estimate_by_number_and_selected_ticket(ctx):
    req, job=ctx
    store=req.app.state.documents_store
    doc=store.create_pdf('estimate',{'customer':'Card Test','job_id':job['id'],'job_number':'1126-77','line_items':[]})
    for text in ['Show me this estimate','Show me estimate '+doc['number']]:
        payload=Conversation(req).payload(text).model_copy(update={'job_context':assistant.MosesJobContext(job_id=job['id'])})
        out=assistant.chat(payload,req)
        assert [x['title'] for x in out['document_cards']]==[doc['number']]
        assert out['document_cards'][0]['url'].endswith('?inline=1')
    assert 'Which' in assistant.chat(Conversation(req).payload('show me this receipt'),req)['answer']


@pytest.mark.parametrize('role',['lead','tech','hybrid'])
def test_individual_schedule_email_with_untimed_unranked_followup(office, role):
    client, req, jobs, sends = office
    req.app.state.employees_store.list()[0]['role']=role
    jobs[0].update(stop_order=1)
    jobs[1].update(stop_order='',scheduled_time='',crew_note='Ask for loading dock access.')
    response=client.post(BASE+'remind',json={'day':DAY,'channels':['email']})
    response.raise_for_status()
    bodies={dest:body['text'] for chan,dest,day,body in sends}
    assert len(bodies)==2
    assert 'First job' in bodies['drew@example.test'] and 'Store B' not in bodies['drew@example.test']
    assert 'Call dispatch.' in bodies['drew@example.test'] and 'Check the loading dock.' not in bodies['drew@example.test']
    assert all(t in bodies['jason@example.test'] for t in ('First job','Time open','Store B','Ask for loading dock access.'))
    assert 'Call dispatch.' not in bodies['jason@example.test']
    assert client.post(BASE+'remind',json={'day':DAY,'channels':['email']}).is_success and len(sends)==2


def test_saved_receipt_preview_keeps_the_accounting_pin_and_field_owner(ctx, tmp_path):
    import json
    from app.routers import receipts
    req,_=ctx
    base, index = receipts._paths(req)
    (base/'receipt660.pdf').write_bytes(b'%PDF-1.4\n')
    index.write_text(json.dumps([dict(id='r660',receipt_number='R-660',filename='copy.pdf',
        stored_file='receipt660.pdf',vendor='Sample Supply',uploaded_by_id='u-j')]))
    payload=Conversation(req).payload('Show me receipt R-660')
    with pytest.raises(HTTPException) as denied:
        assistant.chat(payload,req)
    assert denied.value.status_code == 403
    req.session['accounting_pin_user']='u-j'
    card=assistant.chat(payload,req)['document_cards'][0]
    assert card['media']=='pdf' and card['url']=='/receipts/r660/file?inline=1'
    req.query_params={'inline':'1'}
    response=receipts.get_receipt_file(req,'r660',None)
    assert response.headers['content-disposition'].startswith('inline;')
    req.state.auth_user={'id':'u-d','name':'Drew Hill'}
    req.state.auth_role='tech'
    result=assistant.chat(payload,req)
    assert not result.get('document_cards') and '/receipts/' not in json.dumps(result)
    with pytest.raises(HTTPException) as denied:
        receipts.get_receipt_file(req,'r660',None)
    assert denied.value.status_code == 403


def test_purchase_order_and_invoice_previews_use_saved_references(ctx):
    import json
    from app.routers import pds_purchase_orders as orders
    req,job=ctx
    records,_=orders._paths(req)
    records.write_text(json.dumps([{'id':'po660','po_number':'PO-660','vendor':'Sample Supply','job_id':job['id']}]))
    po=assistant.chat(Conversation(req).payload('Show me PO 660'),req)['document_cards'][0]
    assert po['url']=='/pds-purchase-orders/po660/document.pdf'
    doc=req.app.state.documents_store.create_pdf('invoice',{'customer':'Sample Office','job_id':job['id'],'line_items':[]})
    reply=assistant.chat(Conversation(req).payload('Pull up invoice '+doc['number']),req)
    assert reply['document_cards'][0]['url']=='/documents/download/'+doc['filename']+'?inline=1'


def test_large_chat_schedule_exposes_every_visit_without_saving_thousands_in_chat(ctx,monkeypatch):
    req,_=ctx
    monkeypatch.setattr(schedule,'office_today',lambda:date(2026,12,3))
    jobs=[{'id':f'v{n:04}','job_number':str(n),'customer':f'Building {n:04}','status':'Scheduled','date':'2026-12-04'} for n in range(65)]
    req.app.state.calendar_store.path.write_text(__import__('json').dumps({'jobs':jobs}))
    first=assistant.chat(Conversation(req).payload("What's on the schedule tomorrow?"),req)
    assert len(first['schedule_card']['visits'])==30 and len(first['answer'])<100 and first['matches']==[]
    pages=[assistant.chat_schedule(req,'2026-12-04','day','',page=p) for p in range(3)]
    assert [len(p['visits']) for p in pages]==[30,30,5]
    assert len({v['id'] for p in pages for v in p['visits']})==65
    assert all(p['total']==65 for p in pages)
