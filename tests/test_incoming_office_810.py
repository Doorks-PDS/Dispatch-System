"""Exercises the actual drop, saved chat and public product readers with offline inputs."""
import asyncio
import csv
from email.message import EmailMessage
from html import escape
from io import BytesIO, StringIO
import json
from zipfile import ZipFile

from fastapi import HTTPException, UploadFile
import pytest
from uuid import uuid4

from app.routers import dispatch_ai
from test_dispatch_intake_809 import req as dispatch_req, ctx
from test_part_web_intake_809 import URL, read, request_context, ld
from test_office_chat_809 import inbox, ask, req

SCOPE = "Adjust the east entrance closer and check the threshold."
ROWS = [('Company','Oak Door'),('Site address','400 Test Way'),('Site contact name','Jamie Example'),
        ('Contact email','jamie@example.test'),('Requested work',SCOPE),('PO number','00128')]


def upload(req,raw,ext):
    file=UploadFile(file=BytesIO(raw),filename="service."+ext)
    return asyncio.run(dispatch_ai.extract(req,file,"",None))


def sheet(rows):
    text=StringIO()
    csv.writer(text).writerows(rows)
    return text.getvalue().encode()


@pytest.mark.parametrize("kind",["eml","html","csv","tsv","xlsx","docx","pairs"])
def test_structured_uploads_keep_the_request_and_link_the_site(dispatch_req,kind,monkeypatch):
    req=dispatch_req
    monkeypatch.delenv('OPENAI_API_KEY',raising=False)
    if kind in ("eml","html"):
        body='<table>'+''.join('<tr><th>'+k+'</th><td><span>'+v+'</span></td></tr>' for k,v in ROWS)+'</table>'
        if kind=="eml":
            mail=EmailMessage()
            mail["Subject"]="Service request"
            mail.set_content("   ")
            mail.add_alternative(body,subtype="html")
            mail.add_attachment(b"Customer: Other account",maintype="text",subtype="plain",filename="unrelated.txt")
            raw=mail.as_bytes()
        else:
            raw=body.encode()
    elif kind=="xlsx":
        from openpyxl import Workbook
        book=Workbook()
        for row in zip(*ROWS):book.active.append(row)
        out=BytesIO()
        book.save(out)
        raw=out.getvalue()
    elif kind=="docx":
        out=BytesIO()
        with ZipFile(out,'w') as doc:
            doc.writestr('word/document.xml','<w:document xmlns:w="urn:test"><w:body><w:tbl>'+''.join(
                '<w:tr>'+''.join('<w:tc><w:p><w:r><w:t>'+v+'</w:t></w:r></w:p></w:tc>' for v in row)+'</w:tr>'
                for row in ROWS)+'</w:tbl></w:body></w:document>')
        raw=out.getvalue()
    elif kind=='pairs':
        raw=sheet(ROWS)
        kind='csv'
    else:
        raw=sheet(zip(*ROWS))
        if kind=='tsv':raw=raw.replace(b',',b'\t')
    result=upload(req,raw,kind)
    assert result["directory"]["customer_id"]=="v"
    assert result["directory"]["contact_id"]=="j"
    fields=result['fields']
    assert fields['address']=='400 Test Way' and fields['po_number']=='00128'
    assert 'threshold' in fields["job_notes"] and not fields["date"]


def test_multiple_sheet_jobs_never_merge_into_one_request(dispatch_req):
    req=dispatch_req
    header,first=zip(*ROWS)
    with pytest.raises(HTTPException,match="one request") as exc:
        upload(req,sheet([header,first,['North Company','2 Example Drive','Someone','second@example.test','Repair lock','00129']]),'csv')
    assert exc.value.status_code==422


def test_linked_data_graph_chooses_main_product_and_offer(read):
    primary={'@type':'Product','@id':'#item','mpn':'HX-40','name':'External closer','offers':{'@id':'#offer'}}
    other={'@type':'Product','@id':'#other','mpn':'ZZ-20','name':'Accessory'}
    graph={'@graph':[{'@type':'WebPage','url':URL,'mainEntity':{'@id':'#item'}},other,primary,
          {'@id':'#offer','@type':'Offer','priceCurrency':'USD','price':'86.40'}]}
    result=read(ld(graph))
    assert result['fields']['part_number']=='HX-40' and result['public_price']=='86.40'


@pytest.mark.parametrize("kind",["woo","woocommerce","specs","micro"])
def test_visible_product_codes_across_templates(read,kind):
    html='<h1>Entry door operator arm</h1>'+{
        'woo':'<div class="product_meta"><span class="sku_wrapper">SKU: <span class="sku">ARM-4</span></span></div>',
        'woocommerce':'<form data-product_variations="'+escape(json.dumps([
            {'variation_id':56,'sku':'RIGHT','image':{'src':'/right.jpg'}},
            {'variation_id':57,'sku':'ARM-4','image':{'src':'/left.jpg'}}]))+'"></form>',
        'specs':'<table><tr><td>Manufacturer Part No.</td><td>ARM-4</td></tr></table>',
        'micro':'<div itemscope itemtype="https://schema.org/Product"><span itemprop="model">ARM-4</span></div>'
    }[kind]
    fields=read(html,URL+('?variation_id=57' if kind=='woocommerce' else ''))['fields']
    assert fields['part_number']=='ARM-4'
    if kind=='woocommerce':assert fields['image_url'].endswith('/left.jpg')


def test_unselected_finish_does_not_supply_default_number_or_photo(read):
    variants=[{'variation_id':56,'sku':'RIGHT'},{'variation_id':57,'sku':'LEFT'}]
    html='<h1>Reversible offset pivot</h1><meta itemprop="sku" content="DEFAULT"><meta property="og:image" content="/wrong.jpg">'
    html+='<form data-product_variations="'+escape(json.dumps(variants))+'"></form>'
    for suffix in ('','?variation_id=00'):
        fields=read(html,URL+suffix)['fields']
        assert not fields["part_number"] and not fields['image_url']


def test_follow_up_another_po_and_explain_selected_notice(inbox):
    request,path=inbox
    before=path.read_bytes()
    thread=uuid4().hex
    assert '00900' in ask(request,'Where is PO 900?',thread)['answer']
    second=ask(request,'And what about #55900?',thread)
    assert '55900' in second['answer'] and '00900' not in second['answer']
    assert 'No verified PO' in ask(request,'Is that one tied to anything yet?',thread)['answer']
    assert '00900' in ask(request,'What about PO 900 instead?',thread)['answer']
    assert '999999991234' in ask(request,'Can you give me the tracking on that one?',thread)['answer']
    assert before==path.read_bytes()


def reader_with_routes(request_context, monkeypatch, routes):
    import httpx
    import socket
    from app.routers.moses import part_from_url
    monkeypatch.delenv("OPENAI_API_KEY",raising=False)
    monkeypatch.setattr(socket,"getaddrinfo",lambda *a,**kw:[(0,0,0,'',('8.8.8.8',443))])
    calls=[]
    def serve(req):
        calls.append(str(req.url))
        return routes[str(req.url)]
    client=httpx.AsyncClient
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kw:client(transport=httpx.MockTransport(serve),**kw))
    return calls,lambda url:asyncio.run(part_from_url(request_context,{'url':url}))


def test_trailing_slash_and_utf8_xhtml_keep_chosen_model(request_context,monkeypatch):
    import httpx
    source=URL+"?sku=Right"
    final=URL+"/?sku=Right"
    page=ld([dict(**{'@type':'Product'},name='Left pivot set',sku='Left'),
             dict(**{'@type':'Product'},name='Right pivot set',sku='Right')])
    calls,fetch=reader_with_routes(request_context,monkeypatch,{
        source:httpx.Response(301,headers={"location":"/products/pivot/?sku=Right"}),
        final:httpx.Response(200,text=page,headers={"content-type":"application/xhtml+xml;charset=UTF-8"})})
    assert fetch(source)['fields']['part_number']=='Right'
    assert calls==[source,final]


@pytest.mark.parametrize('destination',["/products/pivot/?sku=Left","/products/other","https://other.example.test/product",
                                         "/account/login","/products/pivot/"])
def test_changed_product_choice_or_store_requires_review(request_context,monkeypatch,destination):
    import httpx
    url=URL+'?sku=Right'
    calls,fetch=reader_with_routes(request_context,monkeypatch,{url:httpx.Response(302,headers={'location':destination})})
    with pytest.raises(HTTPException):
        fetch(url)
    assert calls==[url]


@pytest.mark.parametrize("query,expected", [("?sku=O-78","O-78"),("?variant=1","O-77"),("",""),("?sku=O-78&variant=1","")])
def test_small_product_fallback_keeps_sku_and_photo_together(request_context,monkeypatch,query,expected):
    import httpx
    options=[dict(id=1,sku='O-77',featured_image=dict(src='/first.jpg')),
             dict(id=2,sku='O-78',featured_image=dict(src='/second.jpg'))]
    calls,fetch=reader_with_routes(request_context,monkeypatch,{
        URL+query:httpx.Response(503), URL+'.js':httpx.Response(200,json={
             "handle":"pivot","title":"Pivot assembly","images":["/wrong.jpg"],"variants":options})})
    fields=fetch(URL+query)['fields']
    assert fields['part_number']==expected
    assert fields['image_url']=={'O-77':'https://catalog.example.test/first.jpg',
                                 'O-78':'https://catalog.example.test/second.jpg','':''}[expected]
    assert len(calls)==2


def test_narrow_then_restore_shipping_in_same_thread(inbox):
    request,path=inbox
    thread=uuid4().hex
    before=path.read_bytes()
    assert '2 messages' in ask(request,"Show shipping updates",thread)['answer']
    for words in ['Just the late ones','Which of those still need my help?', 'only the ones without a PO']:
        response=ask(request,words,thread)
        assert '55900' in response['answer'] and '00900' not in response['answer']
        assert response['read_only']
    linked=ask(request,"Only the linked ones",thread)
    assert "00900" in linked['answer'] and '55900' not in linked['answer']
    assert '2 messages' in ask(request,'Show everything again',thread)['answer']
    assert path.read_bytes()==before


def test_filtered_po_never_broadens_to_other_suppliers(inbox):
    request,_=inbox
    thread=uuid4().hex
    assert '00900' in ask(request,"PO 900 status",thread)['answer']
    limited=ask(request,'Just the late ones',thread)
    assert '0 messages' in limited['answer'] and '55900' not in limited['answer']
    assert 'Cleared' in ask(request,'Never mind',thread)['answer']
    for words in ('Show everything again','What about #55900?'):
        result=ask(request,words,thread)
        assert all(not link.get('case_id') for link in result.get('navigation',[]))


@pytest.mark.parametrize("words",["what about PO-00900?", "And what about #900?", "same for 900"])
def test_order_number_followups_do_not_reuse_previous_reference(inbox,words):
    request,_=inbox
    thread=uuid4().hex
    ask(request,"PO 55900 status",thread)
    answer=ask(request,words,thread)['answer']
    assert '00900' in answer and '55900' not in answer and 'Valley Lumber' in answer


@pytest.mark.parametrize("prompt",["Open PO PO-00900","Show me PO 900","Please open purchase order #900","Pull up PO 00900","Open PO-900","Show PO #00900 PDF"])
def test_explicit_document_request_opens_the_po_instead_of_a_mail_search(inbox,prompt):
    request,path=inbox
    if request.session["active_platform"]=="pds":
        before=path.read_bytes()
        answer=ask(request,prompt)
        assert [doc['title'] for doc in answer["document_cards"]]==["PO-00900"]
        assert answer['document_cards'][0]['url'].endswith('/document.pdf')
        assert before==path.read_bytes()
    else:
        assert not ask(request,prompt).get('document_cards')
