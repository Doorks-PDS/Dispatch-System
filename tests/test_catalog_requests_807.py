"""Catalog review from chat. All writes go to temporary office fixtures."""
import json
from types import SimpleNamespace

import pytest
from fastapi import HTTPException, Response

from app.routers import data, doorks_assistant as assistant, workspaces
from app.services import catalog_requests as commands, sdc_product_chat as atlas, pds_conversation_tasks
from test_pds_conversation_615 import ctx, Conversation
from test_pds_catalog_wording_618 import parts


@pytest.mark.parametrize('message',[
    'Change the description on part M32 to Brushed magnetic lock',
    'Can you update the description of part M32 to Brushed magnetic lock?',
    'Set the part description for M32 to Brushed magnetic lock',
    'Replace the description of SKU M32 with Brushed magnetic lock.',
    'Please set M32 description to Brushed magnetic lock',
    "Change M32's description to Brushed magnetic lock",
    'Moses, update catalog part M32 description to Brushed magnetic lock.',
])
def test_change_replaces_but_needs_approval(parts,message):
    req,path,original=parts
    c=Conversation(req)
    before=path.read_bytes()
    review=c.send(message)
    assert 'Replace the full description' in review and 'Brushed magnetic lock' in review
    assert path.read_bytes()==before
    edit=c.send('Actually, make it Satin magnetic lock instead')
    assert 'Satin magnetic lock' in edit and 'Brushed' not in edit
    assert path.read_bytes()==before
    command=c.payload('yes')
    reply=assistant.chat(command,req)
    assert reply['catalog_part_updated']=='m32' and assistant.chat(command,req)==reply
    after=json.loads(path.read_text())['items']
    assert after[0]==dict(original,description='Satin magnetic lock')
    assert after[1:]==json.loads(before)['items'][1:]


def test_changed_after_review_and_partial_model(parts):
    req,path,original=parts
    c=Conversation(req)
    assert 'Which part?' in c.send('Change the description of part M32- to Satin lock')
    c.send('cancel')
    assert 'Replace the full description' in c.send('Change the description of part M32 to Satin lock')
    state=json.loads(path.read_text())
    state['items'][0]['description']='Office saved newer wording'
    path.write_text(json.dumps(state))
    assert 'changed' in c.send('yes')
    assert json.loads(path.read_text())==state


@pytest.mark.parametrize('phrase',[
    'Add a new catalog part D-901: Bronze door stop',
    'Please create a new part D-901, description is Bronze door stop',
    'Add part D-901, description: Bronze door stop',
    'Create a new part number D-901, manufacturer Acme, supplier Demo Supply, description is Bronze door stop',
])
def test_new_part_review(parts,phrase):
    req,path,_=parts
    before=path.read_bytes()
    reply=assistant.chat(Conversation(req).payload(phrase),req)
    assert reply.get('catalog_review'),reply
    fields=reply['navigation'][0]['part']
    assert fields['part_number']=='D-901' and fields['description']=='Bronze door stop'
    if 'Acme' in phrase:
        assert fields['manufacturer']=='Acme' and fields['supplier']=='Demo Supply'
    assert path.read_bytes()==before
    saved=data.create_part(req,data.PartPayload(moses_catalog_draft=True,**fields))['item']
    assert saved['part_number']=='D-901'
    follow=assistant.chat(Conversation(req).payload(phrase),req)
    assert 'Already in' in follow['answer'] and not follow['navigation']
    with pytest.raises(HTTPException) as err:
        data.create_part(req,data.PartPayload(moses_catalog_draft=True,**fields))
    assert err.value.status_code==409


@pytest.fixture
def sdc(tmp_path,monkeypatch):
    monkeypatch.delenv('OPENAI_API_KEY',raising=False)
    monkeypatch.setenv('DOORKS_SDC_MOSES_ACTIONS_ENABLED','true')
    req=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(data_dir=tmp_path,project_root=tmp_path)),
                        session={'active_platform':'sdc'},state=SimpleNamespace(auth_user=dict(id='u',role='office_admin'),auth_role='office_admin'))
    return req, workspaces.location(req,'sdc','products')


def proposal(req,command,prior=''):
    history=[dict(role='assistant',content=prior)] if prior else []
    return assistant._reviewed_chat(assistant.Message(message=command,history=history),req)


def decision(reply):
    nav=reply['navigation'][0]
    assert nav['target']=='directory_change' and nav['collection']=='parts'
    return atlas.Decision(command=nav['command'],token=nav['token'])


def test_atlas_full_conversation(sdc):
    req,path=sdc
    first=proposal(req,'Create product W-600')
    info=proposal(req,'Description is Maple pivot door',first['answer'])
    add=decision(info)
    assert not path.exists()
    assert atlas.preview(req,Response(),add)['value']=='Maple pivot door'
    assert not path.exists()
    assert atlas.save(req,Response(),add)['applied']
    before=workspaces.load(path)
    assert len(before)==1 and before[0]['sku']=='W-600'
    with pytest.raises(HTTPException):atlas.save(req,Response(),add)
    assert not proposal(req,'Create product W-600: Oak door')['navigation']
    change=proposal(req,'Set product W-600 description to Oak pivot door')
    prompt=proposal(req,'Actually use Walnut pivot door instead',change['answer'])
    change=decision(prompt)
    assert atlas.preview(req,Response(),change)['value']=='Walnut pivot door'
    assert workspaces.load(path)==before
    assert atlas.save(req,Response(),change)['applied']
    after=workspaces.load(path)[0]
    after.pop('updated_at')
    assert after==dict(before[0],description='Walnut pivot door')


@pytest.mark.parametrize('scenario',['different actor','switched workspace','wrong role','disabled','deleted','duplicate','unrelated edit','replay','tamper','archived'])
def test_atlas_guards(sdc,scenario,monkeypatch):
    req,path=sdc
    row=dict(id='one',sku='W-600',name='Wood panel',description='Narrow panel',price=220)
    workspaces.save(path,[row])
    item=decision(proposal(req,'Set product W-600 description to Maple panel'))
    if scenario=='different actor':req.state.auth_user['id']='other'
    if scenario=='switched workspace':req.session['active_platform']='pds'
    if scenario=='wrong role':req.state.auth_role='tech'
    if scenario=='disabled':monkeypatch.delenv('DOORKS_SDC_MOSES_ACTIONS_ENABLED')
    if scenario=='deleted':workspaces.save(path,[])
    if scenario=='archived':workspaces.save(path,[dict(row,archived=True)])
    if scenario=='duplicate':workspaces.save(path,[row,dict(row,id='other')])
    if scenario=='unrelated edit':workspaces.save(path,[dict(row,price=230)])
    if scenario=='replay':atlas.save(req,Response(),item)
    if scenario=='tamper':item.command=item.command.replace('Maple','Spruce')
    before=path.read_bytes()
    with pytest.raises(HTTPException):
        atlas.save(req,Response(),item)
    assert before==path.read_bytes()


def test_varied_catalog_commands(parts,sdc):
    req,path,_=parts
    other,products=sdc
    before=path.read_bytes()
    for n in range(120):
        model='F-'+str(n+110)
        pattern=('Add part','Create a new catalog part','Add a new part','Set up product')[n%4]
        phrase=f'{pattern} {model}: Door panel type {n}'
        review=assistant.chat(Conversation(req).payload(phrase),req)
        assert review['catalog_review'] and review['navigation'][0]['part']==dict(part_number=model,description='Door panel type '+str(n))
        assert atlas.preview(other,Response(),decision(proposal(other,phrase)))['value']=='Door panel type '+str(n)
        change=('Set part M32 description to ','Change the part description for M32 to ','Replace the description on M32 with ')[n%3]+f'Lock type {n}'
        c=Conversation(req)
        assert f'Lock type {n}' in c.send(change)
        assert 'Canceled' in c.send('cancel')
        trap=[' if backordered',' or another code',' and change the price',' for invoice JS14000',' and send a reminder',' and archive the old one'][n%6]
        assert not commands.replacement(change+trap)
        assert not commands.create(phrase+trap)
        assert not atlas._proposal(phrase+trap)
    assert path.read_bytes()==before and not products.exists()


def test_additive_correction_keeps_old_wording(parts):
    req,path,old=parts
    c=Conversation(req)
    assert 'Replace the full description' in c.send('Change part M32 description to Satin finish')
    assert 'Add “silver”' in c.send('Actually only add the word silver')
    c.send('yes')
    assert json.loads(path.read_text())['items'][0]['description']==old['description']+' — silver'


def test_part_link_through_real_task(parts,monkeypatch):
    from app.routers import moses
    req,path,_=parts
    initial=path.read_bytes()
    async def inspect(request,payload):
        return dict(fields=dict(part_number='F-901',description='Bronze roller',price=37))
    monkeypatch.setattr(moses,'part_from_url',inspect)
    response=assistant.chat(Conversation(req).payload('Create a new part from https://supplier.example.test/roller'),req)
    assert response['navigation'][0]['part']==dict(part_number='F-901',description='Bronze roller',product_url='https://supplier.example.test/roller')
    assert path.read_bytes()==initial


@pytest.mark.parametrize('message',[
    'Change part R-11 description to Light roller and R-12 description to Dark roller',
    'Set part M32 description to Brass if approved',
    'Change part F9 description to Wood and part F12 to Steel',
    'Update the job description to Inspect the hinge on part M32',
    'Change part M32 description to Stainless and delete part X-909',
    'Do not update the description on part F-908 to Panel roller',
    'Add a new part D-308 to invoice JS00705',
    'Add a new part D-308 to estimate RE00689',
])
def test_hold_mixed_or_negated_requests(message):
    assert not commands.replacement(message)
    assert not commands.create(message)
    assert not atlas._proposal(message)
