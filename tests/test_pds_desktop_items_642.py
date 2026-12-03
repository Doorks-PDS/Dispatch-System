from xml.etree import ElementTree as ET
from types import SimpleNamespace

import pytest
from app.services import pds_desktop_items as items, pds_desktop_directory as directory
from test_pds_desktop_matching_639 import BASE,CURSOR,accept,begin,client,close,desktop_status,element,ready,response,send
from test_pds_desktop_posting_640 import setup_post,poll,respond,check_replies


def test_catalog_page_search_duplicates_and_resolved_identity(client,ready):
    auth,number,url,payload=setup_post(client,ready,"supplier_po")
    assert client.post(BASE+"/items/read",json={"confirm":True},headers={"office-role":"tech"}).status_code==403
    assert client.post(BASE+"/items/read",json={"confirm":True}).is_success
    ticket,progress=begin(client,auth)
    assert progress=="90"
    rq=send(client,ticket)
    assert rq.tag=="ItemQueryRq" and rq.findtext("ActiveStatus")=="ActiveOnly"
    rs=response(rq,statusSeverity="Info",iteratorRemainingCount="1",iteratorID=CURSOR)
    element(rs,"ItemInventoryRet",{"ListID":"old","FullName":"Old:Closer","ManufacturerPartNumber":"DC1","SalesDesc":"Automatic slider"})
    assert accept(client,ticket,rs)=="50"
    assert not desktop_status(client)["item_catalog"].get("run")
    rq=send(client,ticket)
    rs=response(rq,statusSeverity="Info",iteratorRemainingCount="0")
    element(rs,"ItemNonInventoryRet",{"ListID":"hardware","FullName":"Hardware:Closer","ManufacturerPartNumber":"DC1","SalesOrPurchase":{"Desc":"Automatic slider retrofit"}})
    element(rs,"ItemServiceRet",{"ListID":"obsolete","Name":"Inactive closer","IsActive":"false"})
    element(rs,"ItemSalesTaxRet",{"ListID":"tax","Name":"Local tax","TaxRate":"7.75"})
    assert accept(client,ticket,rs)=="100"
    close(client,ticket)
    review=client.get(url).json()
    run=review["item_catalog"]["run"]
    line=review["lines"][0]
    assert line["match"] is None and line["ambiguous"]
    def search(term,category="line"):
        return client.get(BASE+"/items",params=dict(term=term,run=run,category=category)).json()
    assert len(search("DC1"))==2 and len(search("closer automatic"))==2
    assert [r["id"] for r in search("retrofit DC1")]==["hardware"]
    assert [r["id"] for r in search("","tax")]==["tax"]
    assert client.post(url,json=dict(payload,item_run=run,item_ids=["old"])).status_code==409
    assert client.post(url,json=dict(payload,item_run=run,item_ids=["hardware"])).is_success
    ticket,progress=begin(client,auth)
    rq=poll(client,ticket)
    replies=check_replies(rq)
    replies.find("ItemQueryRs/ItemNonInventoryRet/ListID").text="replaced"
    assert respond(client,ticket,replies) in {"-1","100"}
    assert desktop_status(client)["postings"]["supplier_po:"+number]["state"]=="blocked"


def test_preference_scoped_to_company_document_type_and_active_id(tmp_path):
    request=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(data_dir=tmp_path)))
    r=dict(username="office",file="D:/Test.QBW",company="Trial",verified_at="today")
    session=dict(run="current")
    def row(identity,name):
        return ET.fromstring(f"<ItemServiceRet><ListID>{identity}</ListID><FullName>{name}</FullName></ItemServiceRet>")
    items.save_page(request,r,session,[row("a","Trips:Current name"),row("b","Fuel Surcharge")],0)
    scope=directory.company_scope(r)
    post=dict(scope=scope,kind="invoice",state="created",values={"lines":[dict(code="FEE-ONE",description="Travel",item="Old name")]},ids={"item:Old name":"a"})
    with directory.connection(request) as db:
        def choice(code,desc,kind="invoice"):
            lines=[dict(code=code,description=desc)]
            items.suggestions(db,r,{"items":{"1":post}},kind,lines)
            return lines[0]["match"]
        assert choice("FEE-ONE","Travel")["name"]=="Trips:Current name"
        assert choice("FEE-ONE","Travel","supplier_po") is None
        assert choice("FUEL","Fuel Surcharge")["reason"]=="Exact match"
        post["ids"]["item:Old name"]="inactive"
        assert choice("FEE-ONE","Travel") is None
        post["scope"]="different-company"
        assert choice("FEE-ONE","Travel") is None
    assert items.line_identity({"code":"LABOR","description":"Single Tech Labor"}) != items.line_identity({"code":"LABOR","description":"Crew Tech Labor"})
