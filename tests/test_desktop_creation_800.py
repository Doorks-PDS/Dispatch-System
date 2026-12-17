"""A live Desktop preflight can match, reject or add. Never duplicate the ListID or local catalog."""
import json
from types import SimpleNamespace

import pytest

from app.routers import pds_parts_store
from app.services import pds_desktop_masters as masters
from test_pds_desktop_masters_650 import BASE, client, ready, seed, checks, begin, close, poll, respond, element, accept, response
from test_pds_desktop_posting_640 import setup_post
from test_office_revision_692 import read_empty_items


@pytest.mark.parametrize("kind,entity", [("customers","Customer"), ("parts","ItemNonInventory")])
def test_exact_live_match_eliminates_add(client,ready,tmp_path,kind,entity):
    auth, payload = seed(client, ready, tmp_path, kind)
    path = BASE+"/masters"
    assert client.post(path,json=payload).json()["status"] == "queued"
    ticket, _ = begin(client,auth)
    results = checks(poll(client,ticket))
    element(results[0],entity+"Ret",dict(ListID="current",FullName=payload["name"],IsActive="true"))
    assert respond(client,ticket,results) == "100"
    assert poll(client,ticket) is None
    close(client,ticket)
    view = client.get(path,params={"kind":kind,"term":payload["name"]}).json()
    assert view["items"][0]["status"] == "linked"
    saved = view["recent"][0]
    assert saved["state"] == "linked" and saved["list_id"] == "current"
    assert saved["queued_at"] and saved["received_at"] and not saved["issued_at"]
    assert not view["account_defaults"]


@pytest.mark.parametrize("kind,entity,extra", [
    ("parts", "ItemNonInventory", dict(IsActive="false")),
    ("parts", "ItemService", {}),
    ("customers", "Customer", dict(Email="different@example.test")),
    ("customers", "Customer", dict(Sublevel="1")),
])
def test_unsafe_match_blocks_duplicate(client,ready,tmp_path,kind,entity,extra):
    auth,payload = seed(client,ready,tmp_path,kind)
    assert client.post(BASE+"/masters",json=payload).is_success
    ticket,_ = begin(client,auth)
    results = checks(poll(client,ticket))
    element(results[0],entity+"Ret",dict(ListID="current",FullName=payload["name"],**extra))
    assert respond(client,ticket,results) == "100"
    assert poll(client,ticket) is None
    close(client,ticket)
    saved = client.get(BASE+"/masters",params={"kind":kind}).json()["recent"][0]
    assert saved["state"] == "blocked" and not saved["list_id"]


@pytest.mark.parametrize("prior", [None, "part", "service"])
def test_private_catalog_saved_only_after_receipt_and_prices_preserved(client,ready,tmp_path,prior):
    auth,_,url,_ = setup_post(client, ready, "supplier_po")
    client.app.state.project_root = tmp_path
    path = tmp_path/"parts_catalog.json"
    existing = [dict(id="one",part_number="Closer",description="Old",item_type=prior,
                     supplier_rate=100,price=200)] if prior else []
    path.write_text(json.dumps(dict(items=existing)))
    read_empty_items(client,auth)
    review = client.get(url).json()
    payload = dict(token=review["token"],item_run=review["item_catalog"]["run"],index=0,
                   item_type="part",name="Closer",income_account="Sales",expense_account="COGS",confirm=True)
    assert client.post(url+"/create-item",json=payload).json() == {"status":"queued"}
    ticket,_ = begin(client,auth)
    results = checks(poll(client,ticket))
    element(results[0],"ItemNonInventoryRet",dict(ListID="other",FullName="Closer XL",IsActive="true"))
    assert respond(client,ticket,results) == "80"
    add, = poll(client,ticket)
    assert add.tag == "ItemNonInventoryAddRq"
    assert json.loads(path.read_text())["items"] == existing
    assert not client.get(BASE+"/masters",params={"kind":"parts"}).json()["account_defaults"]
    result = response(add,statusSeverity="Info")
    element(result,"ItemNonInventoryRet",dict(ListID="new-id",Name="Closer",IsActive="true"))
    assert accept(client,ticket,result) == "100"
    assert accept(client,ticket,result) == "100"
    close(client,ticket)
    rows = json.loads(path.read_text())["items"]
    assert len(rows) == 1
    if prior:
        assert rows == existing
    else:
        assert rows[0]["price"] == "" and float(rows[0]["supplier_rate"]) == 490
        assert not pds_parts_store._raw_items(SimpleNamespace(app=client.app))
    masters_view = client.get(BASE+"/masters",params={"kind":"parts"}).json()
    recent = masters_view["recent"][0]
    assert recent["state"] == "created" and recent["list_id"] == "new-id"
    assert recent["queued_at"] and recent["issued_at"] and recent["received_at"]
    if prior != "service":
        assert masters_view["items"][0]["status"] == "linked"
        assert recent["local"] == rows[0]["id"]
    assert masters_view["account_defaults"] == {"ItemNonInventory":{"income":"Sales","expense":"COGS"}}
    assert client.get(url).json()["lines"][0]["match"]["id"] == "new-id"


def test_unproven_conflicting_company_accounts_are_not_suggested():
    from app.services.pds_desktop_directory import company_scope
    record = dict(username="user",file="demo",company="demo",master_queue={})
    scope = company_scope(record)
    def add(key,expense,owner=scope):
        record["master_queue"][key]=dict(scope=owner,state="created",kind="parts",entity="ItemNonInventory",
            list_id=key,accounts={"income":"Sales","expense":expense},account_ids={"income":"s","expense":key})
    add("a","expense A","other company")
    assert not masters.account_defaults(record)
    add("b","expense B")
    assert masters.account_defaults(record)["ItemNonInventory"]["expense"]=="expense B"
    add("c","expense C")
    assert not masters.account_defaults(record)


@pytest.mark.parametrize("scenario", ["item","customer","ambiguous","different_type","inactive","changed","billing_conflict"])
def test_lost_receipt_waits_for_complete_verified_match(client,ready,tmp_path,scenario,monkeypatch):
    kind = "customers" if scenario in ("customer","billing_conflict") else "parts"
    auth,payload = seed(client,ready,tmp_path,kind)
    assert client.post(BASE+"/masters",json=payload).is_success
    ticket,_ = begin(client,auth)
    assert respond(client,ticket,checks(poll(client,ticket))) == "80"
    add, = poll(client,ticket)
    assert add.tag.endswith("AddRq")
    close(client,ticket)
    previous = client.get(BASE+"/masters",params={"kind":kind}).json()
    assert previous["recent"][0]["state"] == "issued"
    ticket,progress = begin(client,auth)
    assert progress == "100"  # Missing receipt must not cause a replay.
    close(client,ticket)
    if scenario == "changed":
        path = tmp_path/"parts_catalog.json"
        path.write_text(path.read_text().replace("120.50","111.00"))
    path = BASE+("/directory/read" if kind == "customers" else "/items/read")
    assert client.post(path,json={"confirm":True}).is_success
    ticket,_ = begin(client,auth)
    query, = poll(client,ticket)
    rs = response(query,iteratorRemainingCount="0",statusSeverity="Info")
    typ = "ItemServiceRet" if scenario=="different_type" else add.tag.replace("AddRq","Ret")
    element(rs,typ,dict(ListID="found",FullName=payload["name"],IsActive="false" if scenario=="inactive" else "true",
                        Email="conflict@example.test" if scenario=="billing_conflict" else ""))
    if scenario=="ambiguous":
        element(rs,typ,dict(ListID="other",FullName="Parent:"+payload["name"]))
    if kind=="customers":
        assert accept(client,ticket,rs)=="50"
        query, = poll(client,ticket)
        rs = response(query,iteratorRemainingCount="0",statusSeverity="Info")
    assert accept(client,ticket,rs) == "100"
    close(client,ticket)
    current = client.get(BASE+"/masters",params={"kind":kind,"term":payload["name"]}).json()
    entry = current["recent"][0]
    if scenario in ("item","customer"):
        assert entry["list_id"] == "found" and entry["state"]=="linked"
        assert current["items"][0]["status"]=="linked"
    else:
        assert entry["state"]=="issued" and not entry["list_id"]
    monkeypatch.setattr(masters,"sources",lambda *_:pytest.fail("Activity should not read the catalog"))
    status = client.get(BASE+"/masters",params={"kind":kind,"history_only":"true"}).json()
    assert not status["items"] and status["recent"]==current["recent"] and status["scope"]==previous["scope"]


def test_unanimous_imported_accounts_need_two_active_examples():
    from app.services.pds_desktop_directory import company_scope
    record = dict(username="user", file="demo", company="fixture", verified_at="now")
    example = dict(income="Income", expense="Expense", count=1)
    record["item_catalog"] = dict(scope=company_scope(record), run="a", account_examples=[example])
    assert not masters.account_defaults(record)
    example["count"] = 2
    assert masters.account_defaults(record) == {"ItemNonInventory":{"income":"Income","expense":"Expense"}}
    assert not masters.account_defaults(dict(record,company="other"))
    record["item_catalog"]["account_examples"].append(dict(income="Different",expense="Expense",count=1))
    assert not masters.account_defaults(record)
