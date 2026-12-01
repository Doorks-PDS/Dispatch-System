import json
from uuid import uuid4

import pytest
from app.routers import data
from app.routers.doorks_assistant import chat
from test_pds_conversation_615 import ctx, Conversation


@pytest.fixture
def parts(ctx,monkeypatch):
    req,_=ctx
    monkeypatch.setenv('DOORKS_MOSES_PDS_PART_ACTIONS_ENABLED','true')
    path=data._parts_path(req)
    current=dict(id='m32',manufacturer='Securitron', part_number='M32',description='Magnalock 600 series',price='340',supplier='Supplier',opening_quantity=0,core_charge='12')
    alt={**current,'id':'m32-c','part_number':'M32-C','description':'Outdoor model'}
    path.write_text(json.dumps({'items':[current,alt,{**current,'id':'archive','catalog_archived':True}]}))
    return req,path,current


def test_model_family_named_then_confirm_refresh_and_retry(parts):
    req,path,current=parts
    c=Conversation(req)
    text=c.send('Hey Moses, add mag lock to the description of the SecuTron M32.')
    assert '1. Securitron M32' in text and '2. Securitron M32-C' in text
    assert 'mag lock' in c.send('1')
    payload=c.payload('yes')
    response=chat(payload,req)
    assert response['catalog_part_updated']=='m32'
    assert response==chat(payload,req)
    updated=json.loads(path.read_text())['items']
    assert updated[0]=={**current,'description':current['description']+' — mag lock'}
    assert updated[1]['description']=='Outdoor model'
    assert [r['id'] for r in data.list_parts(req,q='mag lock')['items']]==['m32']


def test_estimate_selection_and_permissions(parts,monkeypatch):
    req,path,current=parts
    c=Conversation(req);msg=c.payload('Add “mag lock” to the description of this part')
    msg.task_context.part_id='m32-c'
    assert 'M32-C' in chat(msg,req)['answer']
    c.version=1
    assert 'Canceled' in c.send('cancel')
    initial=path.read_bytes()
    req.state.auth_role='tech'
    assert 'office-admin' in Conversation(req).send('Add mag lock to the description of Securitron M32')
    assert path.read_bytes()==initial
    req.state.auth_role='office_admin';monkeypatch.delenv('DOORKS_MOSES_PDS_PART_ACTIONS_ENABLED')
    assert 'disabled' in Conversation(req).send('Add mag lock to the description of Securitron M32')


def test_voice_selection_concurrent_catalog_changes_and_confirmation(parts):
    req,path,_=parts
    c=Conversation(req)
    assert 'Which part?' in c.send('Include mag lock in the description of the Securitron M 32')
    assert 'M32-C' in c.send('the second one')
    assert 'magnetic lock' in c.send('Actually use magnetic lock instead')
    latest=json.loads(path.read_text())
    latest['items'][1].update(price=112,description='Updated outdoor model')
    path.write_text(json.dumps(latest))
    assert 'Updated outdoor model — magnetic lock' in c.send('yes')
    assert json.loads(path.read_text())['items'][1]['price']==112
