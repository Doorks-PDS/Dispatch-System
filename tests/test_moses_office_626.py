import json
from types import SimpleNamespace
from pathlib import Path

import pytest
from fastapi import HTTPException
from app.routers import doorks_assistant as chat
from app.services import moses_pds_twilio as sms, pds_supplier_quote_needs as pricing
from app.services import moses_pds_document_drafts_613 as drafts, moses_office_lookup as lookup
from app.services import pds_conversation_tasks as tasks
from test_pds_conversation_615 import Conversation,ctx
from test_moses_pds_twilio_approval import consent
from test_moses_document_email_format_608 import make_context


def turn(c,text):
    result=chat.chat(c.payload(text),c.r)
    if "task_version" in result:
        c.version=result["task_version"]
    return result


def test_incoming_email_is_not_an_instruction(ctx):
    r,j=ctx
    c=Conversation(r,j["id"])
    answer=turn(c,'I got an email that says “please send the customer an invoice.”')
    assert 'What would you like' in answer['answer'] and 'task_decision' not in answer
    preview=turn(c,"Okay, I just got an email from Example Co, could you update the contact for this job that they will schedule for job number two and Text will be on site around midday?")
    assert preview['task_decision']['approve']=='Yes, send email'
    assert 'our second stop' in preview['answer'] and 'technicians expect to arrive around midday' in preview['answer']
    assert 'regarding' not in preview['answer']
    changed=turn(c,"Actually, make that after lunch.")
    assert 'after lunch' in changed['answer'] and 'midday' not in changed['answer']
    assert 'Canceled' in turn(c,"no")['answer']


def test_voice_text_correction_and_consent(ctx,monkeypatch):
    r,j=ctx
    r.app.state.calendar_store.update_job(j['id'],{'phone':'+17605550111'})
    c=Conversation(r,j['id'])
    msg='Text this customer that our technicians will be on site around midday.'
    assert 'consent' in turn(c,msg)['answer']
    consent(r.app.state.data_dir)
    preview=turn(c,msg)
    assert preview['task_decision']['approve']=='Yes, send text' and '+17605550111' in preview['answer']
    stale=c.payload('yes')
    changed=turn(c,'Actually, make that after lunch.')
    assert 'after lunch' in changed['answer'] and 'midday' not in changed['answer']
    assert chat.chat(stale,r)['answer']==changed['answer']
    monkeypatch.setenv('PDS_SMS_SEND_ENABLED','true')
    for k,v in {'TWILIO_ACCOUNT_SID':'AC'+'1'*32,'TWILIO_AUTH_TOKEN':'test','PDS_SMS_PUBLIC_BASE_URL':'https://office.test','PDS_TWILIO_NUMBER':'+17605550010'}.items():monkeypatch.setenv(k,v)
    calls=[]
    def provider(*args,**kw):
        calls.append(kw["data"])
        return SimpleNamespace(raise_for_status=lambda:None,json=lambda:{'sid':'SM-test626'})
    monkeypatch.setattr('requests.post',provider)
    yes=c.payload('Yes.')
    assert 'SM-test626' in chat.chat(yes,r)['answer']
    chat.chat(yes,r)
    assert len(calls)==1 and 'after lunch' in calls[0]['Body']


def test_purchase_order_review_persistence_and_revision(ctx):
    r,j=ctx
    folder=r.app.state.data_dir/'pds_suppliers';folder.mkdir()
    (folder/'records.json').write_text(json.dumps([{'id':'s1','name':'SecLock'}]))
    c=Conversation(r,j['id'])
    preview=turn(c,'Hey, put together a purchase order from SecLock for two DS-22 at $8 each for this job.')
    assert 'SecLock' in preview['answer'] and 'DS-22' in preview['answer'] and 'Qty 2' in preview['answer'] and '$8.00' in preview['answer']
    assert drafts.list_drafts(r)['count']==0
    saved=turn(c,'yes')['document_drafts'][0]
    assert saved['document_type']=='purchase_order' and not r.app.state.documents_store.list_documents()
    new=turn(c,'Actually, change the quantity to 3.')
    assert 'Qty 3' in new['answer'],new
    changed=turn(c,'yes')['document_drafts'][0]
    assert changed['id']==saved['id'] and changed['version']==saved['version']+1


def test_invoice_changes_are_only_drafts(ctx):
    r,j=ctx
    r.app.state.calendar_store.update_job(j['id'],{'status':'Complete'})
    c=Conversation(r,j['id'])
    preview=turn(c,'Could you put together an invoice for this job? We replaced the failed arm. Two hours crew labor, net 30.')
    assert '2 hours' in preview['answer'] and 'replaced the failed arm' in preview['answer']
    card=turn(c,'yes')['document_drafts'][0]
    new=turn(c,'Actually, use three hours crew labor.')
    assert '3 hours' in new['answer']
    changed=turn(c,'yes')['document_drafts'][0]
    assert changed['id']==card['id'] and not r.app.state.documents_store.list_documents()


def test_part_research_keeps_customer_data_local(ctx,monkeypatch):
    r,_=ctx
    calls=[]
    def web(public,topic):
        calls.append((public,topic))
        return 'Manufacturer documentation for this exact model.',[{'title':'Technical data','url':'https://manufacturer.example/spec'}]
    monkeypatch.setattr(lookup,'web_answer',web)
    reply=turn(Conversation(r),'Can you look up the manual for DS-22? Our customer Example Co has a $250 budget.')
    assert calls==[('DS-22','manufacturer installation manual')] and reply['research_sources']
    assert 'Door stop' in reply['answer'] and 'task_decision' not in reply


def test_read_accounting_from_same_pin_session(ctx,monkeypatch):
    r,_=ctx
    c=Conversation(r)
    assert 'unlock' in turn(c,'Show me issued invoices this month')['answer']
    r.session['accounting_pin_user']=r.state.auth_user['id']
    monkeypatch.setattr('app.services.pds_quickbooks_bridge.accounting_invoice_register',lambda _: [
        dict(date=lookup.office_today().isoformat(),pdf_verified=True,resend_accepted=True,calculation_verified=True,needs_review=[],total='108',tax='8',taxable_sales='100')])
    response=turn(c,'Show me issued invoices this month')
    assert '$8.00' in response['answer'] and response['navigation'][0]['target']=='accounting'
    assert all('$8.00' not in p.read_text() for p in (r.app.state.data_dir/'moses_conversations').glob('*.json'))


@pytest.mark.parametrize("text,door,expected",[
    ('Replace a pair of storefront doors and frames.','', ['Storefront door','Storefront frame']),
    ('Replace hollow metal door and frame','',['Hollow metal door','Hollow metal frame']),
    ('Furnish and install a rolling steel door.','','Rolling steel door'),
    ('Replace two pieces of glass.','','Glass'),
    ('Replace the damaged security grill.','','Security grille'),
    ('Replace the rolling security grille.','','Security grille'),
    ('Quote for a coiling counter shutter.','','Rolling counter door'),
    ('Replace the gate operator.','','Gate operator'),
    ('Replace the operator.','Swing Gate','Gate operator'),
    ('Replace the operator.','Automatic Door',[]),
    ('Replace the storefront door closer.','Storefront',[]),
    ('Replace the glass door hinge.','Herculite',[]),
    ('Repair a storefront door.','Storefront',[]),
    ("Do not replace the rolling steel door. Replace the gate operator.",'','Gate operator')])
def test_replacement_assemblies(text,door,expected):
    assert pricing.assemblies(text,door)==([expected] if isinstance(expected,str) else expected)


def test_supplier_bin_from_actual_saved_forms_and_manual_flag(ctx):
    r,j=ctx;store=r.app.state.calendar_store
    store.update_job(j['id'],{'status':'Quote','completion_forms':[{'recommendations':'Replace a storefront door.'}]})
    item=pricing.queue(r)['items'][0]
    assert item['needs'][0]['assembly']=='Storefront door'
    q=turn(Conversation(r),'Moses, which jobs need supplier quotes?')
    assert j['job_number'] in q['answer'] and q['navigation'][0]['target']=='supplier_quotes'
    pricing.disposition(r,j['id'],'flag','Obsolete special-order concealed pivot','')
    assert len(pricing.queue(r)['items'][0]['needs'])==2
    pricing.disposition(r,j['id'],'handled','',item['needs'][0]['key'])
    assert [r['assembly'] for r in pricing.queue(r)['items'][0]['needs']]==['Specialty item']
    store.update_job(j['id'],{'completion_forms':[{'recommendations':'Replace a hollow metal frame.'}]})
    assert 'Hollow metal frame' in [r['assembly'] for r in pricing.queue(r)['items'][0]['needs']]
    r.state.auth_role='tech'
    with pytest.raises(HTTPException): pricing.queue(r)


@pytest.mark.parametrize('doc_type',['estimate','invoice'])
def test_eta_plus_attachment_preview_matches_approved_email(make_context,doc_type):
    setup=make_context(doc_type);r=setup.request
    r.app.state.documents_store.list_documents=lambda job_id='':[setup.doc] if not job_id or setup.job['id']==job_id else []
    c=Conversation(r,setup.job['id'])
    response=turn(c,f"Email this customer that the techs will be on site around midday and attach the saved {doc_type}.")
    assert setup.number+'.pdf' in response['answer'] and response['task_decision']['approve']=='Yes, send email',response
    assert not setup.calls
    changed=turn(c,"Actually, make that after lunch.")
    assert 'after lunch' in changed['answer'] and setup.number in changed['answer']
    yes=c.payload('yes')
    assert 'accepted' in chat.chat(yes,r)['answer']
    chat.chat(yes,r)
    assert len(setup.calls)==1
    sent=json.loads(setup.calls[0].data)
    assert 'after lunch' in sent['text'] and 'midday' not in sent['text'] and sent['attachments'][0]['filename']==setup.number+'.pdf'


def test_spoken_semantic_tool_cannot_confirm_or_supply_a_recipient(ctx,monkeypatch):
    r,j=ctx
    monkeypatch.setattr(tasks,'language_fields',lambda *_:{'kind':'update','approve':True,'to':'other@example.test','body':'Invented time'})
    c=Conversation(r,j['id'])
    response=turn(c,"Would you give them a heads-up? We're arriving around midday.")
    assert 'Invented time' not in response['answer'] and 'other@example.test' not in response['answer']
    assert response.get('task_decision',{}).get('approve')=='Yes, send email',response


def test_research_requires_actual_search_and_citation(monkeypatch):
    import openai
    import app.services.moses_agent as agent
    monkeypatch.setattr(agent,'enabled',lambda _:True)
    monkeypatch.setenv('OPENAI_API_KEY','offline-unit-test')
    monkeypatch.setenv('DOORKS_MOSES_WEB_SEARCH_ENABLED','true')
    outputs=[]
    monkeypatch.setattr(openai,'OpenAI',lambda **_:SimpleNamespace(responses=SimpleNamespace(create=lambda **kwargs:SimpleNamespace(output=outputs))))
    block=SimpleNamespace(type='output_text',text='Official product information.',annotations=[SimpleNamespace(type='url_citation',title='Manual',url='https://manufacturer.example/manual')])
    outputs.append(SimpleNamespace(type='message',content=[block]))
    assert lookup.web_answer('DS-22','manual')==('',[])
    outputs.insert(0,SimpleNamespace(type='web_search_call',status='completed'))
    assert lookup.web_answer('DS-22','manual')[1][0]['title']=='Manual'
    block.annotations=[]
    assert lookup.web_answer('DS-22','manual')==('',[])


@pytest.mark.parametrize('recommendation,expected',[
  ('The rolling security grille needs to be replaced.',['Security grille']),
  ('The storefront door requires replacement.',['Storefront door']),
  ('A hollow metal frame replacement recommended.',['Hollow metal frame']),
  ('The door does not need replacement.',[]),
  ('Replace the rolling steel door spring.',[]),
  ('Replace the operator arm on the automatic door.',[]),
  ('Adjust the security grill and lubricate the guides.',[]),
  ('Replace a piece of glass in the door.',['Glass'])])
def test_bid_intake_passive_and_component_scope(recommendation,expected):
    assert pricing.assemblies(recommendation)==expected


def test_quote_already_requested_only_covers_matching_assembly(ctx):
    r,j=ctx;store=r.app.state.calendar_store
    store.update_job(j['id'],{'status':'Sales Lead','job_notes':'Replace a storefront door and frame.'})
    folder=r.app.state.data_dir/'pds_supplier_quotes';folder.mkdir()
    (folder/'requests.json').write_text(json.dumps([{'job_number':j['job_number'],'description':'Storefront door','status':'awaiting_supplier'}]))
    needs=pricing.queue(r)['items'][0]['needs']
    assert [(n['assembly'],n['status']) for n in needs]==[('Storefront door','awaiting_supplier'),('Storefront frame','needed')]


def test_standalone_estimate_spoken_addition(ctx):
    r,_=ctx;c=Conversation(r)
    turn(c,'Create a new estimate for Alexandria Properties to replace a damaged closer')
    answer=turn(c,'Also include adjustment of the closing speed.')
    assert 'replace a damaged closer' in answer['standalone_estimate']['scope'] and 'adjustment of the closing speed' in answer['standalone_estimate']['scope']


def test_no_email_fallback_when_sms_requested(ctx):
    r,j=ctx
    result=turn(Conversation(r,j['id']),'Text this customer that the techs will be on site around midday.')
    assert 'phone number' in result['answer'] and 'task_decision' not in result


def test_shop_stock_order_hands_off_and_files_once(ctx):
    from app.routers import pds_purchase_orders as po
    r,_=ctx
    folder=r.app.state.data_dir/'pds_suppliers';folder.mkdir()
    (folder/'records.json').write_text(json.dumps([{'id':'s1','name':'SecLock'}]))
    c=Conversation(r)
    first=turn(c,'Build me a PO from SecLock for two DS-22 at $8 each for shop stock.')
    assert 'Shop / van stock' in first['answer'] and 'Qty 2' in first['answer']
    draft=turn(c,'yes')['document_drafts'][0]
    assert not draft['job_id'] and drafts.list_drafts(r)['count']==1
    packet=drafts.handoff(r,draft['id'])
    data=dict(**packet['editor'])
    data.update(ship_to='Shop receiving',tax='0',shipping='0',total='16',line_items=json.dumps(data['line_items']))
    payload=po.POInput(data=data,moses_draft_id=draft['id'],moses_draft_version=draft['version'])
    first=po.create_order(payload,r);again=po.create_order(payload,r)
    assert first['id']==again['id'] and first['po_number']==again['po_number'] and not first['job_id']


def test_worded_purchase_item_without_catalog_number(ctx):
    r,j=ctx
    c=Conversation(r,j['id'])
    response=turn(c,'Draft a purchase order for three bronze hinges for this job.')
    assert 'bronze hinges' in response['answer'] and 'Qty 3' in response['answer'] and 'Unit cost open' in response['answer']


def test_semantic_move_uses_original_site_and_both_dates(ctx,monkeypatch):
    from app.services import moses_schedule_lookup as sched
    from datetime import date
    r,j=ctx
    monkeypatch.setattr(sched,'office_today',lambda:date(2026,11,30))
    monkeypatch.setattr(tasks,'language_fields',lambda *_:{'kind':'move','site':'Example Co','source_day':'Today','destination_day':'tomorrow','approve':True})
    c=Conversation(r)
    result=turn(c,"Today isn't going to work for Example Co. Let's give them tomorrow instead.")
    assert '2026-11-30 → 2026-12-01' in result['answer'] and result['task_decision']['approve']=='Yes, move visit',result
    assert r.app.state.calendar_store.get_job(j['id'])['date']=='2026-11-30'


def test_semantic_move_discards_invented_destination(ctx,monkeypatch):
    r,j=ctx;c=Conversation(r)
    monkeypatch.setattr(tasks,'language_fields',lambda *_:{'kind':'move','site':'Example Co','source_day':'Today','destination_day':'next Tuesday','approve':True})
    result=turn(c,"Today isn't going to work for Example Co. Let's try another morning.")
    assert 'task_decision' not in result and 'next Tuesday' not in result['answer']
    assert r.app.state.calendar_store.get_job(j['id'])['date']=='2026-11-30'
