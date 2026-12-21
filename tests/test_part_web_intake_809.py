"""Synthetic pages only. No network, supplier accounts, models or catalog writes."""
import asyncio
import json
import socket
from html import escape

import httpx
import pytest
from fastapi import HTTPException

from test_part_chat_743 import request_context, moses


URL='https://catalog.example.test/products/pivot'
PRODUCT={'@type':'Product','sku':'seller-95','mpn':'PC-5','name':'Pivot closer',
         'manufacturer':{'name':'Acme'},'offers':{'priceCurrency':'USD','price':'105.90',
         'seller':{'name':'Fixture Supply'}}}


@pytest.fixture
def read(request_context,monkeypatch):
    monkeypatch.delenv('OPENAI_API_KEY',raising=False)
    monkeypatch.setattr(socket,'getaddrinfo',lambda *a,**kw:[(0,0,0,'',('8.8.8.8',443))])
    client=httpx.AsyncClient
    def run(html,url=URL,status=200):
        def serve(req):
            assert str(req.url)==url
            return httpx.Response(status,text=html,headers={'content-type':'text/html'})
        monkeypatch.setattr(httpx,'AsyncClient',lambda **kw:client(transport=httpx.MockTransport(serve),**kw))
        return asyncio.run(moses.part_from_url(request_context,{'url':url}))
    return run


def ld(product=PRODUCT):
    return '<script type="application/ld+json">'+json.dumps(product)+'</script>'


def test_offer_is_public_price_only(read):
    result=read(ld())
    fields=result['fields']
    assert (fields['part_number'],fields['manufacturer'],fields['description'])==('PC-5','Acme','Pivot closer')
    assert fields['supplier']=='Fixture Supply'
    assert result['public_price']=='105.90'
    assert not set(fields).intersection({'supplier_rate','customer_price','cost','price'})


@pytest.mark.parametrize('offer',[
    {'priceCurrency':'CAD','price':'100'}, {'priceCurrency':'USD','price':'0'},
    {'priceCurrency':'USD','price':'NaN'}, {'priceCurrency':'USD','lowPrice':'5'},
    [{'price':'25','priceCurrency':'USD'},{'price':'26','priceCurrency':'USD'}],
])
def test_price_ambiguity(read,offer):
    assert not read(ld(dict(PRODUCT,offers=offer))).get('public_price')


@pytest.mark.parametrize('page',[
    '<title>Sign In | Fixture Supply</title><input type="password">',
    '<h1>Please log in to view this product</h1>',
    '<title>Account Login</title>',
    '<h1>Access to this website is restricted</h1>',
    '<h1>Product not found</h1>',
    '<title>Enable JavaScript</title>',
    '<title>Just a moment...</title>',
    '<h1>Shop</h1>',
])
def test_no_misleading_draft_for_login_or_empty_shell(read,page):
    with pytest.raises(HTTPException,match='screenshot') as exc:
        read(page)
    assert exc.value.status_code==422


@pytest.mark.parametrize('status',[401,403,429])
def test_supplier_refusal_is_final(read,status):
    with pytest.raises(HTTPException) as exc:
        read('',status=status)
    assert exc.value.status_code==422


def test_js_state_uses_exact_product_without_execution(read):
    item=dict(slug='pivot',name='Acme concealed pivot',manufacturerPartNumber='PC-7',
              manufacturer={'name':'Acme'},description='<p>Concealed pivot set</p>',
              image={'url':'/pc7.jpg'},recommendations=[{'sku':'WRONG'}])
    payload={'props':{'pageProps':{'product':item}}}
    html='<script type="application/json" id="__NEXT_DATA__">'+json.dumps(payload)+'</script>'
    fields=read(html)['fields']
    assert (fields['part_number'],fields['description'],fields['manufacturer'])==('PC-7','Concealed pivot set','Acme')
    assert fields['image_url']=='https://catalog.example.test/pc7.jpg'
    with pytest.raises(HTTPException):
        read(html,URL+'2')


def test_inertia_product_html_attribute(read):
    data={'component':'Catalog/Products/Show','props':{'summary':{
        'slug':'fixture','sku':'H-11','vendor':{'display_name':'Example Maker'},
        'descriptions':{'product-description':[{'short':'Aluminum door closer'}]}}}}
    page='<div data-page="'+escape(json.dumps(data))+'"></div>'
    result=read(page,'https://www.seclock.com/catalog/products/fixture')
    assert result['fields']['part_number']=='H-11'


def test_mismatched_product_never_borrows_related_part_or_price(read):
    result=read('<h1>Commercial strike assembly</h1>'+ld(dict(PRODUCT,url='/products/other')))
    assert not result['fields']['part_number'] and not result.get('public_price')


def test_query_selected_product_beats_default(read):
    other=dict(PRODUCT,mpn='PC-6',sku='seller-96',name='Black pivot closer',offers={})
    html=ld([PRODUCT,other])+'<h1>Pivot closer</h1>'
    result=read(html,URL+'?sku=seller-96')
    assert result['fields']['part_number']=='PC-6' and not result.get('public_price')
    assert not read(html,URL+'?sku=unknown')['fields']['part_number']


def test_visible_mpn_and_product_text_beat_seller_stock_code(read):
    result=read('<h1>PC-50</h1><meta itemprop="sku" content="STOCK-001">'
                '<dl><dt>Mfr. Part #</dt><dd>PC-50</dd><dt>Brand</dt><dd>Acme</dd></dl>'
                '<section class="product-description"><p>Handed door closer, satin chrome</p></section>')
    assert result['fields']['part_number']=='PC-50'
    assert result['fields']['description']=='Handed door closer, satin chrome'


def test_sign_in_for_price_keeps_part_but_never_suggests_account_pricing(read):
    result=read(ld()+'<p>Sign in to see your price</p>')
    assert result['fields']['part_number']=='PC-5'
    assert not result.get('public_price')


def test_ambiguous_variant_never_uses_default_photo_or_sku(read):
    store={'handle':'pivot','title':'Concealed pivot set','images':['/left.jpg'],
           'variants':[{'id':1,'sku':'L'},{'id':2,'sku':'R'}]}
    result=read('<script type="application/json" id="product-json">'+json.dumps(store)+'</script>')
    assert not result['fields']['part_number'] and not result['fields']['image_url']


def test_canonical_offer_conflict_does_not_show_a_different_sku_price(read):
    result=read(ld(dict(PRODUCT,offers=dict(PRODUCT['offers'],sku='other-stock-code'))))
    assert result['fields']['part_number']=='PC-5' and not result.get('public_price')


def test_timeout_does_not_trigger_another_catalog_request(request_context,monkeypatch):
    calls=[]
    def never(req):
        calls.append(str(req.url))
        raise httpx.ReadTimeout('timed out')
    client=httpx.AsyncClient
    monkeypatch.setattr(socket,'getaddrinfo',lambda *a,**kw:[(0,0,0,'',('8.8.8.8',443))])
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kw:client(transport=httpx.MockTransport(never),**kw))
    with pytest.raises(HTTPException,match='timed out'):
        asyncio.run(moses.part_from_url(request_context,{'url':URL}))
    assert calls==[URL]
