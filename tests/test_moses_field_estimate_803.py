import json

from app.routers import doorks_assistant as chat
from test_pds_conversation_615 import Conversation, ctx


PROMPT = (
    "Hey, I need you to create an estimate. I'm out in the field right now, so I'm going to show the customer. "
    "The customer's name is Ocean Center, with this address, 25 Spring St, Vista, CA 92084. "
    "I don't have the email right now, I'll get it to you in a second. "
    "We need to furnish and install one new passage lock set. Should take me about an hour and a half. "
    "Might have to drill it out. I don't know, who knows."
)


def catalog(req, codes):
    rows = [dict(id=code,part_number=code,description='Grade 1 passage lockset',price='92.00',item_type='part')
            for code in codes]
    rows.append(dict(id='OLD',part_number='OLD',description='Passage lockset',catalog_archived=True))
    (req.app.state.data_dir/'parts_catalog.json').write_text(json.dumps({"items":rows}))


def ask(c,text):
    response = chat.saved_chat(c.payload(text),c.r)
    c.version = response.get('task_version', c.version)
    return response


def test_spoken_estimate_keeps_private_notes_out_of_customer_scope(ctx):
    req, job = ctx
    original = req.app.state.calendar_store.get_job(job['id'])
    catalog(req,['FR-22'])
    c = Conversation(req)
    result = ask(c,PROMPT)
    assert result['standalone_estimate'] == {
        'field_draft':True,'customer':'Ocean Center','address':'25 Spring St, Vista, CA 92084',
        'scope':'furnish and install one new passage lock set','labor_hours':1.5,
        'check_work':'Might have to drill it out'}
    details=result['estimate_review']
    assert 'passage lock' in details['proposal']
    assert 'drill' not in details['proposal'] and 'email' not in details['proposal']
    assert not details['parts'][0]['auto']
    assert result['task_choices'][0]['label']=='Use FR-22'
    chosen=ask(c,"Yeah, that's the one.")
    assert chosen['estimate_review']['parts'][0]['chosen']
    assert ask(c,'Actually make it two hours')['estimate_review']['labor_hours']==2
    assert ask(c,'The email is ap@example.test')['standalone_estimate']['email']=='ap@example.test'
    reopened=ask(c,'Open estimate')
    assert reopened['reopen_estimate'] and reopened['estimate_review']['parts'][0]['chosen']
    assert 'ap@example.test' not in reopened['estimate_review']['proposal']
    assert 'email' not in ask(c,'Change the customer to New Buyer')['standalone_estimate']
    assert not req.app.state.documents_store.list_indexed_documents()
    assert req.app.state.calendar_store.get_job(job['id'])==original


def test_customer_then_scope_then_ambiguous_choices_and_stale_reply(ctx,monkeypatch):
    req,_=ctx
    catalog(req,['JAN-1','FEB-2'])
    monkeypatch.setattr(req.app.state.documents_store,'list_indexed_documents',
                        lambda:[{'type':'invoice','items':[{'catalog_part_id':'FEB-2'}]}])
    c=Conversation(req)
    assert 'customer' in ask(c,'Create an estimate')['answer'].lower()
    assert 'work' in ask(c,"Customer’s name is Ocean Center, address is 125 Rose Street. No email yet.")['answer']
    result=ask(c,"Install two new passage locksets. Allow 90 minutes.")
    assert result['estimate_review']['parts'][0]['qty']==2
    assert result['estimate_review']['labor_hours']==1.5
    assert result['task_choices'][0]['label']=='Use FEB-2'
    stale=c.payload('Use estimate option 1')
    assert not ask(c,'yes')['estimate_review']['parts'][0]['auto']
    assert ask(c,'Use the second one')['standalone_estimate']['selected_part']['code']=='JAN-1'
    assert chat.saved_chat(stale,req)['standalone_estimate']['selected_part']['code']=='JAN-1'
    assert not ask(c,'Skip estimate parts')['estimate_review']['parts']


def test_catalog_change_cannot_select_replacement_or_leak_across_roles(ctx):
    req,_=ctx
    c=Conversation(req)
    catalog(req,['FR-22'])
    ask(c,PROMPT)
    catalog(req,['FR-23'])
    result=ask(c,'Use estimate option 1')
    assert not result['estimate_review']['parts'][0]['auto']
    assert 'changed' in result['answer']
    req.state.auth_role='tech'
    denied=chat.chat(Conversation(req).payload(PROMPT),req)
    assert 'Office access' in denied['answer'] and 'estimate_review' not in denied


def test_ambiguous_labor_is_held_for_review(ctx):
    req,_=ctx
    result=ask(Conversation(req),'Create an estimate for Ocean Center at 124 Park Way to repair the hinges. Maybe two hours.')
    assert result['standalone_estimate']['check_hours']
    assert result['estimate_review']['labor_hours'] is None
    assert 'hours' not in result['estimate_review']['proposal']


def test_correct_quantity_and_hours_without_restarting(ctx):
    req,_=ctx
    catalog(req,['FR-22'])
    c=Conversation(req)
    result=ask(c,'Create an estimate for Ocean Center, no email yet, install one passage lock set on the front door. Labor is one to two hours.')
    assert result['standalone_estimate']['customer']=='Ocean Center'
    assert result['standalone_estimate']['check_hours']
    assert ask(c,'Use FR-22')['estimate_review']['parts'][0]['chosen']
    edited=ask(c,'Actually make that two locksets')
    assert edited['estimate_review']['parts'][0]['qty']==2
    assert '2 passage locksets' in edited['estimate_review']['proposal']
    assert ask(c,'Make it 90 minutes')['estimate_review']['labor_hours']==1.5
    held=ask(c,'Maybe replace the strike too')
    assert 'strike' in held['standalone_estimate']['check_work']
    assert 'strike' not in held['estimate_review']['proposal']


def test_separate_field_turns_and_work_verb_in_customer_name(ctx):
    req,_=ctx
    catalog(req,['FR-22'])
    c=Conversation(req)
    ask(c,'Create an estimate')
    ask(c,'Acme Door Repair at 82 Valley Blvd. No email yet.')
    first=ask(c,'Furnish and install one new passage lock set')
    assert first['standalone_estimate']['customer']=='Acme Door Repair'
    assert first['standalone_estimate']['address']=='82 Valley Blvd'
    assert not first['estimate_review']['parts'][0]['auto']
    next_turn=ask(c,'Should take me about an hour and a half')
    assert next_turn['estimate_review']['labor_hours']==1.5
    final=ask(c,'Might need to drill it out')
    assert 'drill' in final['standalone_estimate']['check_work']
    assert 'drill' not in final['estimate_review']['proposal']
