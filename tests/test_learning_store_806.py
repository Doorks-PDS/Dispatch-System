"""Self-service catalog availability, retry identity, and order ownership."""
import json
from urllib.parse import parse_qs, urlsplit

import pytest
from test_atlas_training_787 import API, checkout, client, event, host, post, register


@pytest.mark.parametrize('raw', ['null','[]','not-json','{"foundation":null}', '{"foundation":{"url":5}}'])
def test_invalid_store_settings_keep_library_available(client,monkeypatch,raw):
    register(client)
    order=checkout(client,'foundation')
    assert event(client,order,'foundation',1000).is_success
    monkeypatch.setenv('ATLAS_TRAINING_TEST_LINKS',raw)
    host.host.cache_clear()
    assert client.get(API+'/catalog').json()['availableProducts']==[]
    me=client.get(API+'/me').json()
    assert me['courses']==['AI101','RAI101'] and me['availableProducts']==[]
    assert client.get(API+'/courses/AI101').is_success
    assert post(client,'/checkout',{'productId':'teams','requestId':'other-test-request'}).status_code==503


def test_bad_links_and_inquiries_hidden_without_disclosing_secrets(client,monkeypatch):
    valid={'url':'https://buy.stripe.com/test_sample','id':'plink_abc'}
    links={'teams':valid, 'course-rsi':valid, 'invented':valid,
           'foundation':dict(valid,url=valid['url']+'?x=1'),
           'everyday':dict(valid,url='https://buy.stripe.com/live_link'),
           'course-ai101':dict(valid,url='https://example.test/test_abc'),
           'course-ai201':dict(valid,id='not_a_link')}
    monkeypatch.setenv('ATLAS_TRAINING_TEST_LINKS',json.dumps(links))
    response=client.get(API+'/catalog')
    assert response.json()['availableProducts']==['teams']
    assert 'buy.stripe.com' not in response.text and 'plink_' not in response.text
    register(client)
    assert client.get(API+'/me').json()['availableProducts']==['teams']
    monkeypatch.delenv('ATLAS_TRAINING_TEST_WEBHOOK_SECRET')
    assert client.get(API+'/catalog').json()['availableProducts']==[]


def test_pending_retry_signed_payment_and_held_seats(client):
    key=register(client)
    order=checkout(client,'foundation')
    pending=client.get(API+'/me').json()['orders'][0]
    assert pending['state']=='checkout_ready'
    register(client)
    assert client.get(API+'/me').json()['orders']==[]
    assert post(client,'/login',{'key':key}).is_success
    payload={'productId':'foundation','requestId':pending['resumeRequestId']}
    for _ in range(10):
        url=post(client,'/checkout',payload).json()['url']
        assert parse_qs(urlsplit(url).query)['client_reference_id']==[order]
    assert len(client.get(API+'/me').json()['orders'])==1
    assert event(client,order,'foundation',2000).is_success
    assert post(client,'/checkout',payload).status_code==409
    invitation=post(client,'/orders/'+order+'/invite',{}).json()['invite']
    paid=client.get(API+'/me').json()['orders'][0]
    assert paid['invited']==1 and paid['assigned']==1 and 'resumeRequestId' not in paid
    assert post(client,'/register',{'name':'Second learner','invite':invitation}).is_success
    assert post(client,'/login',{'key':key}).is_success
    assigned=client.get(API+'/me').json()['orders'][0]
    assert assigned['assigned']==2 and assigned['invited']==0
