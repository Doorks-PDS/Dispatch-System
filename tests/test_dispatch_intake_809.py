"""Dispatch and sales lead forms share the same read-only intake endpoint."""
import asyncio
from email.message import EmailMessage
from io import BytesIO
import json
from time import perf_counter

import pytest
from fastapi import HTTPException, UploadFile

from app.routers import dispatch_ai
from app.services import pds_dispatch_directory as directory
from app.services.crm_store import CRMStore
from app.services.address_store import AddressStore
from test_pds_conversation_615 import ctx
from test_dispatch_files_708 import pdf


COMPANY="Valley Security, Inc. d/b/a Oak Door"
ACCOUNTS=[
    dict(id="v",company_name=COMPANY,address="500 Billing Rd"),
    dict(id="n",company_name="Town Electric (North)",address="100 Example Avenue, Example"),
    dict(id="s",company_name="Town Electric (South)",address="200 Example Avenue, Example"),
    dict(id="u",company_name="Stone and Bell, LLC",aliases=["S&B Construction"]),
    dict(id="x",company_name="Bad Legacy Account",deleted=True),
]
CONTACTS=[
    dict(id="j",customer_id="v",name="Jamie Example",email="jamie@example.test",cell_phone="5555550188"),
    dict(id="n1",customer_id="n",name="Lee Example",email="one@example.test"),
    dict(id="s1",customer_id="s",name="Lee Example",email="two@example.test"),
    dict(id="j2",customer_id="s",name="Jamie Example",email="unrelated@example.test"),
]
SITES=[dict(id="site",customer_id="s",address="450 Sample Road Suite 2")]


@pytest.fixture
def req(ctx,tmp_path):
    req,_=ctx
    req.scope={"session":req.session}
    req.app.state.address_store=AddressStore(tmp_path)
    crm=req.app.state.crm_store=CRMStore(tmp_path)
    for path,rows in [(crm.customers_path,ACCOUNTS),(crm.contacts_path,CONTACTS),(req.app.state.address_store.path,SITES)]:
        path.write_text(json.dumps({"items":rows}))
    return req


def extract(req,text,mode="paste"):
    file=None
    if mode=="email":
        message=EmailMessage()
        message["From"]="Different Person <office@example.test>"
        message["Subject"]="Request a quote"
        message.set_content(text)
        file=UploadFile(file=BytesIO(message.as_bytes()),filename="requested.eml")
    elif mode=="text":
        file=UploadFile(file=BytesIO(text.encode()),filename="request.txt")
    elif mode=="pdf":
        file=UploadFile(file=BytesIO(pdf(text.splitlines())),filename="request.pdf")
    return asyncio.run(dispatch_ai.extract(req,file,text if not file else "",None))


@pytest.mark.parametrize("mode",["paste","email","text","pdf"])
def test_alias_and_scoped_contact_for_both_forms(req,mode):
    paths=[req.app.state.crm_store.customers_path,req.app.state.crm_store.contacts_path,req.app.state.address_store.path]
    before=[p.read_bytes() for p in paths]
    body="Customer: Oak Door\nService address: 100 Test Ave\nSite contact: Jamie Example\nWork requested: Repair front door."
    if mode=="pdf":
        body="Purchase order #201\n"+body
    else:
        body+="\nOn Thursday someone wrote:\n> Customer: Town Electric\n> Contact: Lee Example"
    response=extract(req,body,mode)
    assert response['directory']['customer_id']=='v'
    assert response['directory']['contact_id']=='j'
    assert response['fields']['customer']==COMPANY
    assert response['fields']['address']=='100 Test Ave'
    assert response['fields']['email']=='jamie@example.test'
    assert response['fields']['cell_phone']=='5555550188'
    assert [p.read_bytes() for p in paths]==before


@pytest.mark.parametrize("raw,site,contact,mail,status,ident",[
    ('Valley Security','', '', '', 'matched','v'),
    ('Stone & Bell','', '', '', 'matched','u'),
    ('S&B Construction','', '', '', 'matched','u'),
    ('Town Electric','100 Example Ave','','','matched','n'),
    ('Town Electric','450 Sample Rd Ste 2','','','matched','s'),
    ('Town Electric','450 Sample Rd','','','suggest',''),
    ('Town Electric','', 'Lee Example','two@example.test','matched','s'),
    ('Town Electric','100 Example Ave','Lee Example','two@example.test','suggest',''),
    ('Town Electric','', 'Lee Example','','suggest',''),
    ('Jamie Example','', '', '', 'suggest',''),
    ('Jamie Example','', '', 'jamie@example.test', 'matched','v'),
    ('','', 'Lee Example','one@example.test', 'matched','n'),
    ('Fresh Customer','100 Example Ave','Lee Example','one@example.test','new',''),
    ('Bad Legacy Account','', '', '', 'new',''),
    ('','', '', '', 'none',''),
])
def test_resolve(req,raw,site,contact,mail,status,ident):
    fields=dict(customer=raw,address=site,contact=contact,email=mail)
    original=fields.copy()
    result=directory.directory(req).resolve(fields)
    assert result['status']==status
    assert result['customer_id']==ident
    if status!='matched':
        assert fields==original
    if status=='suggest':
        assert result['choices']
    if ident=='v' and raw=='Jamie Example':
        assert fields['contact']=='Jamie Example'


def test_source_revision_invalidates_directory_without_crossing_workspaces(req):
    index=directory.directory(req)
    assert directory.directory(req) is index
    path=req.app.state.crm_store.customers_path
    path.write_text(json.dumps({"items":ACCOUNTS[1:]}))
    revised=directory.directory(req)
    assert revised is not index
    assert revised.resolve(dict(customer='Oak Door'))['status']=='new'
    req.session['active_platform']='sdc'
    with pytest.raises(HTTPException) as error:
        extract(req,'Customer: Oak Door\nService address: 100 Test Ave\nWork requested: Repair door.')
    assert error.value.status_code==503


def test_directory_scale(req):
    crm=req.app.state.crm_store
    crm.customers_path.write_text(json.dumps({"items":[dict(id=str(i),company_name=f'Example {i} Ltd') for i in range(10000)]}))
    crm.contacts_path.write_text(json.dumps({"items":[dict(id=str(i),customer_id=str(i//3),name=f'Person {i}') for i in range(30000)]}))
    started=perf_counter()
    directory.directory(req)
    cold=perf_counter()-started
    started=perf_counter()
    for i in range(500):
        fields=dict(customer=f'Example {i}',contact=f'Person {3*i}')
        match=directory.directory(req).resolve(fields)
        assert (match['customer_id'],match['contact_id'])==(str(i),str(i*3))
    print(f'{cold:.3f}s cold; {(perf_counter()-started)*2:.3f} ms average cached')


@pytest.mark.parametrize('company,person,mail,status,contact',[
    ('Oak Door','Jamie Example','unrelated@example.test','suggest',''),
    ('Oak Door','Jamie Example','changed@example.test','matched',''),
    ('Oak Door','','unrelated@example.test','suggest',''),
    ('Stone and Bell Inc','','','suggest',''),
    ('Town Electric (North)','Lee Example','two@example.test','suggest',''),
    ('Oak Door','Example, Jamie','jamie@example.test','matched','j'),
])
def test_model_output_does_not_copy_other_account_contact(req,monkeypatch,company,person,mail,status,contact):
    monkeypatch.setenv('OPENAI_API_KEY','fixture')
    result=dict(customer=company,contact=person,email=mail,job_notes='Repair closer.')
    async def fake_post(*args,**kwargs):
        from httpx import Response,Request
        content=[dict(type='output_text',text=json.dumps(result))]
        return Response(200,request=Request('POST','https://fixture.test/'),json=dict(output=[dict(content=content)]))
    monkeypatch.setattr(dispatch_ai.httpx.AsyncClient,'post',fake_post)
    response=extract(req,'Please repair the closer.\nOn Monday someone wrote:\n> Old invoice and different contact.')
    assert response['directory']['status']==status
    assert response['directory']['contact_id']==contact
    assert response['fields']['email']==mail
    assert bool(response['fields']['cell_phone'])==bool(contact)


def test_ambiguous_dba_and_duplicate_template_are_not_silently_selected(req):
    extra=dict(id='similar',company_name='Oak Door')
    req.app.state.crm_store.customers_path.write_text(json.dumps({'items':[*ACCOUNTS,extra]}))
    fields={'customer':'Oak Door'}
    choice=directory.directory(req).resolve(fields)
    assert choice['status']=='suggest' and len(choice['choices'])==2
    assert not choice['customer_id']
    assert not directory.labeled_request('Customer: Oak Door\nCustomer: Another\nService address: 42 Elm St\nWork requested: repair door.')


def test_partial_request_with_new_company_keeps_unlisted_person_unlinked(req):
    r=extract(req,'Customer: Sunrise School\nSite contact: Jamie Example\nWork requested: Check north lobby.','email')
    assert r['directory']['status']=='new' and not r['directory']['customer_id']
    assert r['fields']['customer']=='Sunrise School' and r['fields']['contact']=='Jamie Example'
    assert not r['fields'].get('phone') and not r['fields'].get('email') and not r['fields'].get('address')
