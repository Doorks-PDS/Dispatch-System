"""Office directory requests are scoped to a named account and one current field."""
from types import SimpleNamespace
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import HTTPException, Response

from app.services import directory_chat as desk
from test_customer_updates_805 import office


def context(office):
    stores,c,receive=office
    request,p,_=receive('Disposable intake')
    return stores,c,request,p


def say(req,message,previous=None):
    history=[] if not previous else [dict(role='user',content=previous[0]),dict(role='assistant',content=previous[1]['answer'])]
    return desk.chat(req,SimpleNamespace(message=message,history=history))


def payload(result):
    action,=result['navigation']
    assert action['target']=='directory_change'
    return desk.Approval(command=action['command'],token=action['token'])


@pytest.mark.parametrize('request_text,key,saved',[
    ('Set payment terms for Sample Company to Net 45','payment_terms','Net 45'),
    ('Can you change the billing address for Sample Company to 15 Example Road, Suite 8, Test City, CA 92011?',
     'billing_address','15 Example Road, Suite 8, Test City, CA 92011'),
    ('Update Sample Company’s cell phone number to (619) 555-0108','cell_phone','(619) 555-0108'),
    ('Set invoice email for Sample Company to new-ap@sampleco.test','invoice_email','new-ap@sampleco.test'),
    ('Change Sample Company email to mailbox@sampleco.test','email','mailbox@sampleco.test'),
    ('Please update phone number for Sample Company to 619-555-0122','phone','619-555-0122'),
    ('Set Sample Company main address to 177 Test Avenue, Office City, CA 92001','address','177 Test Avenue'),
])
def test_review_and_write_only_confirmed_fields(office,request_text,key,saved):
    stores,before,req,p=context(office)
    msg=say(req,request_text)
    assert msg['read_only']
    command=payload(msg)
    check=desk.preview(p,command,req,Response())
    assert not check['applied']
    assert not say(req,'yes',(request_text,msg))
    assert stores.customers()==[before]
    assert desk.apply(p,command,req,Response())['applied']
    after,=stores.customers()
    if key=='phone' and p=='pds':
        key='phone_number'
    if key=='address':
        if p=='sdc':
            saved+=', Office City, CA 92001'
        else:
            assert [after[k] for k in ('city','state','zip_code')]==['Office City','CA','92001']
    assert after[key]==saved
    assert after['id']==before['id']
    assert after['invoice_cc']==before['invoice_cc']
    if key!='address':
        assert before.get('address')==after.get('address')
    if key!='billing_address':
        assert before.get('billing_address')==after.get('billing_address')
    assert ('Net 45' in stores.pricing_store.load()['billing_terms'])==(p=='pds' and key=='payment_terms')
    with pytest.raises(HTTPException) as stale:
        desk.apply(p,command,req,Response())
    assert stale.value.status_code==409


def test_contact_change_uses_customer_link(office):
    stores,c,req,p=context(office)
    if p=='pds':
        store=stores.crm_store
        store.create_contact({'name':'Test Buyer','customer_id':c['id'],'company_name':c['company_name']})
    else:
        stores.update(dict(contact='Test Buyer'))
    command='Please change contact Test Buyer at Sample Company cell to 619-555-0101'
    invalid=command.replace('Test Buyer','Other Buyer')
    assert not say(req,invalid)['navigation']
    ok=payload(say(req,command))
    assert desk.apply(p,ok,req,Response())['applied']
    if p=='pds':
        assert store.list_contacts()[0]['cell_phone']=='619-555-0101'
        assert stores.customers()==[c]
        store.create_contact({'name':'Test Buyer','customer_id':c['id']})
        assert not say(req,command.replace('0101','0102'))['navigation']
    else:
        assert stores.customers()[0]['cell_phone']=='619-555-0101'


def test_contact_and_account_must_be_clear(office):
    stores,c,req,p=context(office)
    samples=[
        'Change net terms for Sample Company to Net 90 unless they object',
        'Change Sample Company terms from Net 45 to Net 90',
        'Change terms for Sample Company to Net 1200',
        'Set payment terms for Sample Company to Net 0',
        'Change the billing address for Sample Company to 42 Test Way',
        'Change the billing address for Sample Company to 22 Test Way, Test City, CA 92001 and call them',
        'Set the payment terms for Sample Company to Net 45 and update contact phone to 6195550101',
        'Set invoice email for Sample Company to fraud@other.test',
        'Set billing email for Sample Company to ap@sampleco.test, other@sampleco.test',
        'Set cell phone for Sample Company to 123456',
        'Change phone for Test Contact at Sample Company to 6195550102',
        'Update email for Sample to mail@sampleco.test',
        'Change the contact name for Sample Company to delete everything',
        'Change the primary contact for Sample Company to New Buyer and text him',
        'Change the email for all customers to mailbox@sampleco.test',
    ]
    for text in samples:
        assert not (say(req,text) or {}).get('navigation'),text
    assert stores.customers()==[c]
    if p=='pds':
        stores.crm_store.create_customer(dict(company_name='Sample Company'))
    else:
        stores.duplicate()
    assert not say(req,'Change terms for Sample Company to Net 45')['navigation']


def test_conflicting_command_or_record_rejected(office):
    stores,c,req,p=context(office)
    command=payload(say(req,'Change terms for Sample Company to Net 45'))
    with pytest.raises(HTTPException):
        desk.apply(p,command.model_copy(update={'command':command.command.replace('45','60')}),req,Response())
    req.state.auth_user['id']='other'
    with pytest.raises(HTTPException):
        desk.apply(p,command,req,Response())
    req.state.auth_user['id']='reviewer'
    stores.update(dict(email='revised@sampleco.test'))
    with pytest.raises(HTTPException):
        desk.apply(p,command,req,Response())
    assert stores.customers()[0]['payment_terms']==c['payment_terms']


@pytest.mark.parametrize('other',['tech','lead','office','hybrid','anonymous','role_changed','workspace'])
def test_previews_and_writes_need_live_scope(office,other):
    stores,c,req,p=context(office)
    text='Change Sample Company payment terms to Net 45'
    command=payload(say(req,text))
    if other=='workspace':
        req.session['active_platform']='sdc' if p=='pds' else 'pds'
    elif other=='role_changed':
        req.state.auth_user['role']='tech'
    elif other=='anonymous':
        req.state.auth_user=None
    else:
        req.state.auth_role=other
    for route in desk.preview,desk.apply:
        with pytest.raises(HTTPException) as error:
            route(p,command,req,Response())
        assert error.value.status_code==403
    assert stores.customers()==[c]


def test_terms_and_address_followups(office):
    stores,c,req,p=context(office)
    original='Set Sample Company terms from Net 30 to Net 45'
    prior=(original,say(req,original))
    revised=payload(say(req,'Actually, make that Net 60',prior))
    assert desk.preview(p,revised,req,Response())['value']=='Net 60'
    assert not say(req,'Net 45',('Other topic',dict(answer='Another reply')))
    incomplete='Change the address for Sample Company to 1 Test Street, Test City, CA 92001'
    ask=say(req,incomplete)
    assert 'main address' in ask['answer'] and not ask['navigation']
    for option in ('billing','main'):
        nav=payload(say(req,option+' address',(incomplete,ask)))
        assert option in desk.preview(p,nav,req,Response())['label'].lower()
    assert stores.customers()==[c]


def test_two_decisions_one_current_record(office):
    stores,c,req,p=context(office)
    commands=[payload(say(req,f'Set payment terms for Sample Company to Net {days}')) for days in (40,55)]
    def save(cmd):
        try:
            return desk.apply(p,cmd,req,Response())['applied']
        except HTTPException as err:
            assert err.status_code==409
            return False
    with ThreadPoolExecutor(2) as pool:
        assert sum(pool.map(save,commands))==1
    assert stores.customers()[0]['payment_terms'] in ('Net 40','Net 55')


def test_varied_office_commands(office):
    stores,c,req,p=context(office)
    for i in range(120):
        verb=['Set','Could you update','Please change','Will you set','Would you please change','I need you to switch'][i%6]
        phrase=['payment terms for Sample Company','Sample Company’s terms','Sample Company net terms'][i%3]
        n=(i%89)+31
        text=f'{verb} {phrase} to Net {n}'
        msg=say(req,text)
        assert desk.preview(p,payload(msg),req,Response())['value']==f'Net {n}'
        new=say(req,f'Actually make that Net {n+1}',(text,msg))
        assert desk.preview(p,payload(new),req,Response())['value']==f'Net {n+1}'
        cell=f'619-555-{100+i:04d}'
        msg=say(req,f'{verb} mobile for Sample Company to {cell}')
        assert desk.preview(p,payload(msg),req,Response())['value']==cell
        assert not say(req,text+f' and set the phone to {cell}')['navigation']
        assert not say(req,text+f' unless Net {n+4} works better')['navigation']
    assert stores.customers()==[c]
