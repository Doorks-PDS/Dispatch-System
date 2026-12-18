"""Atlas private conversation to editable Saddleback estimates."""
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.routers import workspaces
from app.routers.doorks_assistant import Message, saved_chat
from app.services import sdc_door_draft, jesus_threads
from test_jesus_studio_697 import req


def ask(req,text,thread='d'*32,turn=None):
    return saved_chat(Message(message=text,saved_thread=thread,saved_turn=turn or uuid4().hex),req)


def draft(response):
    return response['navigation'][0]['draft']


def catalog(req,*rows):
    workspaces.save(workspaces.location(req,'sdc','products'),list(rows))


def test_long_notes_survive_small_context_and_replay(req):
    phrase="The customer came in last week and I'd like to show them something. "
    seed=phrase*40+" I need you to create an estimate for Cedar Fixture, two white oak cane doors, "+phrase*20
    start=ask(req,seed+'at 32 x 80, natural finish, shipping. Address is 42 Example Way, Los Angeles, CA 90001. No email yet.')
    data=draft(start)
    assert data['customer']=='Cedar Fixture'
    assert data['email']=='' and data['address']=='42 Example Way, Los Angeles, CA 90001'
    assert 'White oak cane door' in data['notes'] and '32 × 80' in data['notes']
    assert data['lines'][0]['rate']==''
    for correction in ['Actually, make that three.', '36 x 84 inches', 'Local pickup', 'Unfinished',
                       'Make it sliding', '$1,150.50 per door', 'Contact is buyer@example.test']:
        last=ask(req,correction)
        assert last['read_only']
    data=draft(last)
    assert data['customer']=='Cedar Fixture' and data['email']=='buyer@example.test'
    assert '36 × 84 in' in data['notes'] and 'Local pickup' in data['notes']
    assert '32 × 80' not in data['notes'] and 'Shipping' not in data['notes']
    assert data['lines'][0]['quantity']==3 and data['lines'][0]['rate']=='1150.50'
    assert '$3,451.50' in last['answer']
    turn=uuid4().hex
    review=ask(req,"What's missing?",turn=turn)
    assert draft(review)==data and draft(ask(req,"What's missing?",turn=turn))==data
    assert not workspaces.location(req,'sdc','estimates_invoices').exists()
    assert not workspaces.location(req,'sdc','orders').exists()


def test_only_current_products_after_selection(req):
    door=dict(sku='OA-16',name='Oak cane door',price=400,customer_price=800)
    catalog(req,door,dict(sku='OT',name='Oak table'),dict(sku='P1',name='Walnut glass door'))
    workspaces.save(workspaces.location(req,'pds','products'),[dict(name='Oak cane door',sku='OTHERWORKSPACE')])
    first=ask(req,'Please create a quote for two oak cane doors')
    assert 'OA-16' in first['answer'] and 'OTHERWORKSPACE' not in first['answer'] and 'P1' not in first['answer']
    assert not draft(first)['lines'][0]['item']
    picked=draft(ask(req,'Use the first one'))['lines'][0]
    assert picked['item']=='OA-16' and picked['rate']==''
    assert not draft(ask(req,'Walnut instead of oak'))['lines'][0]['item']
    ask(req,'Make it oak instead')
    catalog(req)
    assert 'list changed' in ask(req,'Option 1')['answer']


@pytest.mark.parametrize('price',['maybe $900 each','$800 total','$700 per door or $900 per door',
                                  '$20.3 a door','-$500 per door','budget of $450 each'])
def test_no_speculative_rate(req,price):
    row=draft(ask(req,'Draft a quote for two doors, '+price))
    assert not row['lines'][0]['rate']


def test_clear_ambiguous_information_preserve_review_and_cancel(req):
    first=ask(req,'Prepare an estimate for three doors, maybe cane or glass, 33 x 81 or 37 x 81.')
    data=draft(first)
    assert 'cane' not in data['notes'].lower() and 'glass' not in data['notes'].lower()
    assert 'size and units' in first['answer']
    ask(req,'The customer is First Test, email first@example.test')
    ask(req,'The address is 123 Main Street')
    changed=draft(ask(req,'The customer is Second Test'))
    assert changed['customer']=='Second Test' and not changed['address'] and not changed['email']
    assert not ask(req,'cancel quote')['navigation']
    assert not jesus_threads.history(req,'d'*32)['sdc_quote']


def test_turn_boundaries_and_permissions(req):
    ask(req,'I need a quote for Oak Studio, three cane doors, $300 each')
    assert 'Oak Studio' not in ask(req,'Draft an estimate for two rattan doors',thread='c'*32)['answer']
    assert 'Oak Studio' in ask(req,'Review my door quote')['answer']
    req.state.auth_role='tech'
    with pytest.raises(HTTPException) as err:ask(req,'Review my door quote')
    assert err.value.status_code==403
    req.state.auth_role='office_admin'
    req.session['active_platform']='pds'
    assert sdc_door_draft.reply(req,Message(message='Draft quote for cane doors')) is None


def test_unrelated_chat_pauses_until_resumed(req):
    ask(req,'Draft a quote for two custom oak doors')
    assert 'Open PDS' in ask(req,'Show the PDS open work bin')['answer']
    assert jesus_threads.history(req,'d'*32)['sdc_quote']['paused']
    assert draft(ask(req,'Resume my door estimate'))['lines'][0]['quantity']==2


def test_no_specifications_derived_from_address_or_mailbox(req):
    result=ask(req,'Draft an estimate for Oak Studios, two rattan doors at 33 x 84. Address is 21 Pine Road, Walnut, CA 91789. Contact is glass@example.test.')
    row=draft(result)
    assert row['lines'][0]['description']=='Rattan door · 33 × 84'
    assert row['address']=='21 Pine Road, Walnut, CA 91789'
    assert row['email']=='glass@example.test'


def test_no_automatic_delivery_or_save_from_chat(req):
    ask(req,'Draft a quote for two custom doors for a new client')
    for action in ('Send it', 'Save this', 'Approve the estimate'):
        assert 'separate approval' in ask(req,action)['answer']
    assert not workspaces.location(req,'sdc','estimates_invoices').exists()
