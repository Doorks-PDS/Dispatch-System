"""Buyer-to-learner flows with fictional content and signed test events."""
import hashlib
import hmac
import io
import json
import time
import zipfile
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.routers import atlas_training as routes
from app.services import atlas_training_host as host
from app.services.atlas_training_policy import LearningError

API=routes.API
HEAD={'X-Atlas-Learning':'1'}
SECRET='whsec_local_test_fixture'

@pytest.fixture()
def client(tmp_path,monkeypatch):
    app=FastAPI()
    app.state.data_dir=str(tmp_path)
    app.include_router(routes.router)
    app.add_exception_handler(LearningError,routes.training_error)
    links={p['id']:{'id':'plink_'+p['id'],'url':'https://buy.stripe.com/test_example'} for p in host.REG['products']}
    monkeypatch.setenv('ATLAS_TRAINING_TEST_LINKS',json.dumps(links))
    monkeypatch.setenv('ATLAS_TRAINING_TEST_WEBHOOK_SECRET',SECRET)
    monkeypatch.setenv('ATLAS_TRAINING_TEST_PASS','local-test-only')
    monkeypatch.delenv('ATLAS_TRAINING_MODE',raising=False)
    stream=io.BytesIO()
    files={}
    with zipfile.ZipFile(stream,'w') as archive:
        for c in host.REG['courses']:
            sample={'id':c['id'],'version':c['version'],'modules':[{'id':m,'check':{'correct':1,'options':['a','b']}} for m in c['moduleIds']],
                    'final':[{'id':q,'moduleId':c['moduleIds'][0],'correct':1,'explanation':'private','options':['a','b']} for q in c['assessmentQuestionIds']]}
            name='content/'+c['id'].lower()+'.json';raw=json.dumps(sample).encode()
            files[name]=hashlib.sha256(raw).hexdigest();archive.writestr(name,raw)
        files[host.WORKBOOK]=hashlib.sha256(b'workbook').hexdigest();archive.writestr(host.WORKBOOK,b'workbook')
    monkeypatch.setitem(host.REG,'privateFiles',files)
    host.install(tmp_path/'atlas_training',stream.getvalue());host.host.cache_clear()
    with TestClient(app) as session:
        yield session
    host.host.cache_clear()

def post(client,path,body):
    return client.post(API+path,json=body,headers=HEAD)

def register(client):
    result=post(client,'/register',{'name':'Sample learner','testPass':'local-test-only'})
    assert result.status_code==200,result.text
    return result.json()['accessKey']

def checkout(client,product):
    r=post(client,'/checkout',{'productId':product,'requestId':'sample-request-787'})
    assert r.status_code==200,r.text
    return parse_qs(urlsplit(r.json()['url']).query)['client_reference_id'][0]

def event(client,order,product,subtotal,**changes):
    obj={'id':'cs_test_fixture','metadata':{'atlas_learning_product':product},'mode':'payment','currency':'usd',
        'payment_status':'paid','payment_link':'plink_'+product,'client_reference_id':order,'livemode':False,
        'amount_subtotal':subtotal,'amount_total':subtotal+42,'total_details':{'amount_tax':42},'payment_intent':'pi_fixture'}
    obj.update(changes)
    return send_event(client,'evt_fixture','checkout.session.completed',obj)

def send_event(client,eid,kind,obj):
    raw=json.dumps({'id':eid,'livemode':False,'type':kind,'data':{'object':obj}}).encode()
    now=str(int(time.time()))
    sig=hmac.new(SECRET.encode(),now.encode()+b'.'+raw,hashlib.sha256).hexdigest()
    return client.post(API+'/webhooks/stripe',content=raw,headers={'Stripe-Signature':f't={now},v1={sig}'})

@pytest.mark.parametrize('product',[p['id'] for p in host.REG['products'] if p.get('salesChannel')!='inquiry'])
def test_seat_payment_restore_completion_and_refund(client,product):
    key=register(client)
    order=checkout(client,product)
    p=next(p for p in host.REG['products'] if p['id']==product)
    course=p['courseIds'][0]
    assert client.get(API+'/courses/'+course).status_code==403
    assert client.get('/learning?returned=1').status_code==200
    assert client.get(API+'/me').json()['courses']==[]
    assert event(client,order,product,p['priceCents']).json()['state']=='paid'
    assert event(client,order,product,p['priceCents']).json()['duplicate']
    assert post(client,'/logout',{}).is_success and client.get(API+'/me').status_code==401
    assert post(client,'/login',{'key':key}).is_success
    assert sorted(p['courseIds'])==client.get(API+'/me').json()['courses']
    c=client.get(API+'/courses/'+course).json()['course']
    assert all('correct' not in q and 'explanation' not in q for q in c['final'])
    assert client.get(API+'/courses/'+course+'/workbook').content==b'workbook'
    for m in c['modules']:
        result=post(client,'/courses/'+course+'/modules/'+m['id'],{'version':c['version'],'answer':1,'practiceReviewed':True})
        assert result.json()['completed']
    answers={q['id']:1 for q in c['final']}
    response=post(client,'/courses/'+course+'/assessment',{'version':c['version'],'responses':answers,'requestId':'synthetic-attempt'})
    assert response.json()['passed']
    assert client.get(API+'/courses/'+course+'/completion',params={'version':c['version']}).json()['completionMode']=='test'
    assert send_event(client,'evt_refund','charge.refunded',{'payment_intent':'pi_fixture','amount_refunded':50}).is_success
    assert client.get(API+'/courses/'+course).status_code==403

@pytest.mark.parametrize('change',[{'amount_total':1},{'amount_subtotal':501},{'currency':'eur'},{'payment_link':'plink_other'},
                                   {'livemode':True},{'id':'cs_live_wrong'},{'metadata':{'atlas_learning_product':'wrong'}}])
def test_wrong_payment_never_grants(client,change):
    register(client);order=checkout(client,'course-ai101')
    assert event(client,order,'course-ai101',500,**change).status_code==400
    assert client.get(API+'/me').json()['courses']==[]

def test_shared_seat_claim_limit_and_environment(client,monkeypatch):
    register(client);order=checkout(client,'foundation')
    assert event(client,order,'foundation',2000).is_success
    token=post(client,'/orders/'+order+'/invite',{}).json()['invite']
    assert post(client,'/orders/'+order+'/invite',{}).status_code==409
    assert post(client,'/register',{'name':'Invited learner','invite':token}).is_success
    assert client.get(API+'/me').json()['courses']==['AI101','RAI101']
    assert post(client,'/register',{'name':'Repeat','invite':token}).status_code==403
    monkeypatch.setenv('ATLAS_TRAINING_MODE','live')
    assert client.get(API+'/me').status_code==401

def test_unauthorized_and_invalid_inputs(client):
    assert client.get(API+'/me').status_code==401
    assert client.get(API+'/courses/AI101/workbook').status_code==401
    assert client.post(API+'/login',json={'key':'not-a-real-credential'}).status_code==403
    assert client.post(API+'/webhooks/stripe',content=b'{}').status_code==400
    assert all(p['id']!='course-rsi' for p in client.get(API+'/catalog').json()['products'])
