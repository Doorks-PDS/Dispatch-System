"""Run the live-mode handler locally with signed fixture events and isolated course data."""
import hashlib
import hmac
import json
import time

import pytest
from test_atlas_training_787 import API, checkout, client, host, register

PRODUCTS = [p for p in host.REG['products'] if p.get('salesChannel') != 'inquiry']


@pytest.mark.parametrize('product', PRODUCTS, ids=lambda p:p['id'])
def test_live_order_binding_and_signed_delivery(client, monkeypatch, product):
    key = 'whsec_local_live_fixture'
    pid = product['id']
    monkeypatch.setenv('ATLAS_TRAINING_MODE','live')
    monkeypatch.setenv('ATLAS_TRAINING_LIVE_LINKS',json.dumps({pid:{'url':'https://buy.stripe.com/example','id':'plink_fixture'}}))
    monkeypatch.setenv('ATLAS_TRAINING_LIVE_WEBHOOK_SECRET',key)
    register(client)
    order = checkout(client,pid)
    info = {'id':'cs_live_example','mode':'payment','currency':'usd','amount_subtotal':product['priceCents'],
            'amount_total':product['priceCents']+50,'total_details':{'amount_tax':50},'payment_status':'paid',
            'client_reference_id':order,'payment_link':'plink_fixture','livemode':True,'payment_intent':'pi_example',
            'metadata':{'atlas_learning_product':pid}}
    raw=json.dumps({'type':'checkout.session.completed','id':'evt_example','livemode':True,'data':{'object':info}}).encode()
    stamp=str(int(time.time()))
    signature=hmac.new(key.encode(),stamp.encode()+b'.'+raw,hashlib.sha256).hexdigest()
    headers={'Stripe-Signature':f't={stamp},v1={signature}'}
    assert not client.post(API+'/webhooks/stripe',content=raw,headers=headers).is_success
    for _ in range(2):
        assert client.post(API+'/webhooks/stripe-live',content=raw,headers=headers).is_success
    assert client.get(API+'/me').json()['courses'] == sorted(product['courseIds'])
