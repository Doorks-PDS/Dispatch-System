"""Offline Desktop recovery, exact receipt identity and no duplicate writes."""
import json
from types import SimpleNamespace as NS
from xml.etree import ElementTree as ET

import pytest
from fastapi import HTTPException

from app.routers import data, pds_purchase_orders as po
from app.services import pds_desktop_auto as auto, pds_desktop_directory as directory
from app.services import pds_desktop_items as items, pds_desktop_masters as masters
from app.services import pds_desktop_numbers as numbers, pds_desktop_posting as posting
from app.services import pds_desktop_stock as stock
from test_pds_desktop_masters_650 import BASE, accept, begin, checks, client, close, element, poll, ready, respond, response, seed


@pytest.mark.parametrize("kind", ["suppliers", "vendors"])
@pytest.mark.parametrize("case", ["exact", "inactive", "duplicate", "changed", "wrong_entity"])
def test_lost_vendor_response_recovers_only_after_current_directory(client, ready, tmp_path, kind, case):
    auth, body = seed(client, ready, tmp_path, kind)
    path = BASE + "/masters"
    assert client.post(path, json=body).json()["status"] == "queued"
    ticket, _ = begin(client, auth)
    assert respond(client, ticket, checks(poll(client, ticket))) == "80"
    add, = poll(client, ticket)
    assert add.tag == "VendorAddRq"
    close(client, ticket)  # Simulate a lost response after Add.
    ticket, progress = begin(client, auth)
    assert progress == "100"
    close(client, ticket)
    if case == "changed":
        folder = "pds_suppliers" if kind == "suppliers" else "pds_service_vendors"
        records = tmp_path / folder / "records.json"
        rows = json.loads(records.read_text())
        for row in rows:
            if row["id"] == body["local"]:
                row["name"] += " (edited)"
        records.write_text(json.dumps(rows))
    assert client.post(BASE + "/directory/read", json={"confirm": True}).is_success
    ticket, _ = begin(client, auth)
    query, = poll(client, ticket)
    rs = response(query, iteratorRemainingCount="0", statusSeverity="Info")
    if case == "wrong_entity":
        element(rs, "CustomerRet", dict(ListID="customer", FullName=body["name"]))
    assert accept(client, ticket, rs) == "50"
    assert client.get(path, params={"kind": kind, "history_only": True}).json()["recent"][0]["state"] == "issued"
    query, = poll(client, ticket)
    rs = response(query, iteratorRemainingCount="0", statusSeverity="Info")
    if case != "wrong_entity":
        element(rs, "VendorRet", dict(ListID="found", FullName=body["name"],
                                      IsActive="false" if case == "inactive" else "true"))
    if case == "duplicate":
        element(rs, "VendorRet", dict(ListID="other", FullName=body["name"]))
    assert accept(client, ticket, rs) == "100"
    assert poll(client, ticket) is None
    close(client, ticket)
    activity = client.get(path, params={"kind": kind, "history_only": True}).json()["recent"][0]
    assert (activity["state"], activity["list_id"]) == (("linked", "found") if case == "exact" else ("issued", ""))


@pytest.fixture
def site(tmp_path, monkeypatch):
    req = NS(app=NS(state=NS(data_dir=tmp_path, project_root=tmp_path)))
    record = dict(username="desk", company="Sample", file="Sample.QBW", verified_at="today")
    scope = directory.company_scope(record)
    path = tmp_path / "catalog.json"
    monkeypatch.setattr(data, "_parts_path", lambda _: path)
    path.write_text(json.dumps(dict(items=[dict(id="physical", part_number="DC-01", item_type="part")])))
    item = ET.fromstring("<ItemInventoryRet><ListID>remote</ListID><FullName>DC-01</FullName></ItemInventoryRet>")
    items.save_page(req, record, dict(run="list"), [item], 0)
    identity = "code:dc-01"
    owner = "line-" + numbers.digest(identity.encode())
    row = dict(id="request", scope=scope, local=owner, kind="parts", entity="ItemInventory",
               name="DC-01", state="created", source=dict(name="DC-01"), origin=dict(kind="invoice"),
               source_type="part", line_identity=identity, actor="office", received_at="today",
               list_id="remote", detail="Created")
    record["master_queue"] = {masters.queue_key(scope, "parts", owner): row}
    with directory.connection(req) as db:
        masters.bind_desktop_id(req, db, row, "remote")

    def receive(count):
        order = dict(id="order", txn="transaction", po_number="100", vendor_id="vendor", supplier="Store",
                     status="Received" if count == 5 else "Partially received" if count else "On order",
                     lines=[dict(item="DC-01", item_id="remote", quantity=5, received=count)])
        stock.sync(req, record, [], [order])
        with directory.connection(req) as db:
            return dict(db.execute("SELECT local,remote FROM links WHERE company=? AND kind='parts'", (scope,)))
    receive(0)
    return req, record, row, receive, path


def test_confirmed_typed_item_then_catalog_arrival_and_repeat_sync(site):
    req, record, row, receive, path = site
    initial = path.read_bytes()
    assert receive(2) == {"physical": "remote"}
    for count in (2, 4, 5, 5):
        assert receive(count) == {"physical": "remote"}
        assert data._pds_stock_balances(req) == {"physical": count}
    assert path.read_bytes() == initial
    assert len(po._receive_events(req, "pds")) == 3
    with directory.connection(req) as db:
        assert db.execute("SELECT remote FROM desktop_charge_matches WHERE company=? AND identity=?",
                          (row["scope"], row["line_identity"])).fetchone()[0] == "remote"
        for local in ("", "physical"):
            line = dict(code="DC-01", local_id=local, source_type="part")
            items.catalog_aliases([line], masters.sources(req, "parts"))
            payload, _ = auto.choices(req, db, record, dict(items={}), "supplier_po", {}, dict(lines=[line]))
            assert payload.item_ids == ["remote"] and payload.master_requests == [""]


@pytest.mark.parametrize("case", ["no_receipt", "stale", "foreign", "service", "different_code",
                                   "removed", "skipped", "conflict", "duplicate", "reassigned", "actor"])
def test_typed_link_not_recovered_without_all_evidence(site, case):
    req, record, row, receive, path = site
    if case == "no_receipt":
        row.pop("received_at")
    elif case == "stale":
        row["state"] = "issued"
    elif case == "foreign":
        row["scope"] = "other"
    elif case == "service":
        row["source_type"] = "service"
    elif case == "different_code":
        row["source"]["name"] = "DC-02"
    elif case == "duplicate":
        catalog = json.loads(path.read_text())
        catalog["items"].append(dict(id="second", part_number="DC-01"))
        path.write_text(json.dumps(catalog))
    elif case == "actor":
        row["actor"] = "another"
    else:
        with directory.connection(req) as db:
            if case == "removed":
                db.execute("DELETE FROM desktop_charge_matches")
            elif case == "skipped":
                db.execute("INSERT INTO desktop_unlinked VALUES (?,?,?)", (row["scope"], "parts", "physical"))
            elif case == "conflict":
                db.execute("INSERT INTO desktop_charge_matches VALUES (?,?,?,?,?)",
                           (row["scope"], "code:another", "remote", "office", "today"))
            elif case == "reassigned":
                db.execute("UPDATE desktop_charge_matches SET remote='other'")
    assert receive(5) == {row["local"]: "remote"}
    assert len(po._read(stock.path(req), {})["review"]) == 1
    assert not data._pds_stock_balances(req)


@pytest.mark.parametrize("change", ["renamed", "duplicate", "inactive", "wrong_type", "removed", "duplicate_remote"])
def test_auto_stock_links_need_current_identity(site, change):
    req, record, row, receive, path = site
    receive(2)
    catalog = json.loads(path.read_text())
    part = catalog["items"][0]
    if change == "renamed":
        part["part_number"] = "DC-02"
    elif change == "inactive":
        part["active"] = False
    elif change == "duplicate":
        catalog["items"].append(dict(part, id="second"))
    elif change == "wrong_type":
        part["item_type"] = "service"
    elif change == "removed":
        catalog["items"].clear()
    else:
        with directory.connection(req) as db:
            db.execute("INSERT INTO desktop_items SELECT run,'new','Other:DC-01','other:dc-01',"
                       "leaf_key,part,part_key,category,tax_rate,description,description_key FROM desktop_items")
            db.execute("INSERT INTO desktop_item_types VALUES ('list','new','ItemInventoryRet')")
    path.write_text(json.dumps(catalog))
    receive(5)
    assert len(po._read(stock.path(req), {})["review"]) == 1
    assert [e["quantity"] for e in po._receive_events(req, "pds")] == [2]
    if change == "renamed":
        req.state = NS(auth_user={"id": "office"})
        with directory.connection(req) as db:
            directory.save_link(req, db, record, "parts", "physical", dict(id="remote", name="DC-01"), "remote")
        receive(5)
        receive(5)
        assert data._pds_stock_balances(req) == {"physical": 5}


@pytest.mark.parametrize("change", ["none", "converted", "renamed", "different_type", "duplicate"])
def test_post_rechecks_catalog_and_live_item_type(client, ready, tmp_path, monkeypatch, change):
    from test_desktop_auto_802 import supplier, check_replies, desktop_status

    req, source = supplier(client, ready, tmp_path)
    path = tmp_path / "catalog.json"
    monkeypatch.setattr(data, "_parts_path", lambda _: path)
    part = dict(id="part", part_number="Closer", item_type="part")
    path.write_text(json.dumps(dict(items=[part])))
    result = po.update_order("po1", po.POInput(data={"status": "Ordered"}), req)
    assert result["quickbooks"]["state"] == "queued", result
    ticket, _ = begin(client, ready[0])
    replies = check_replies(poll(client, ticket))
    if change == "converted":
        replies.find(".//ItemNonInventoryRet").tag = "ItemServiceRet"
    respond(client, ticket, replies)
    if change == "renamed":
        part["part_number"] = "Other"
    if change == "different_type":
        part["item_type"] = "service"
    parts = [part, dict(part, id="second")] if change == "duplicate" else [part]
    path.write_text(json.dumps(dict(items=parts)))
    command = poll(client, ticket)
    if change == "none":
        assert command[0].tag == "PurchaseOrderAddRq"
        assert not poll(client, ticket)
    else:
        assert not command
        assert desktop_status(client)["postings"]["supplier_po:" + source["po_number"]]["state"] == "blocked"
    close(client, ticket)


def test_local_order_cannot_silently_replace_removed_part():
    order = dict(id="local", status="Ordered", po_number="po",
                 line_items=[dict(item="DC-01", quantity=2, part_id="removed")])
    remote = dict(id="remote", po_number="100", status="Received", supplier="Sample",
                  lines=[dict(item_id="item", received=2, quantity=2)])
    with pytest.raises(ValueError, match="inactive part"):
        stock.reconcile(remote, order, [], {"physical": dict(part_number="DC-01")},
                        {"item": ["physical"]}, {}, "scope", "today")


def test_mixed_partial_receipts_through_real_stock_journal(tmp_path, monkeypatch):
    """240 orders over six complete snapshots including replays and corrections."""
    import random
    rng = random.Random(806)
    req = NS(app=NS(state=NS(data_dir=tmp_path, project_root=tmp_path)))
    record = dict(username="desk", company="Sample", file="Sample.QBW", verified_at="today", master_queue={})
    scope = directory.company_scope(record)
    path = tmp_path / "parts.json"
    monkeypatch.setattr(data, "_parts_path", lambda _: path)
    local, remote, orders, eligible = [], [], [], {}
    with directory.connection(req) as db:
        for i in range(240):
            sku, pid, lid = f"DC-{i:04d}", f"part-{i}", f"desktop-{i}"
            identity = "code:" + sku.casefold()
            owner = "line-" + numbers.digest(identity.encode())
            part = dict(id=pid, part_number=sku, item_type="part")
            row = dict(id=f"line-request-{i}", scope=scope, local=owner, kind="parts", entity="ItemInventory",
                       name=sku, state="created", source=dict(name=sku), origin=dict(kind="invoice"),
                       source_type="part", line_identity=identity, actor="office", received_at="today",
                       list_id=lid, detail="Created")
            record["master_queue"][masters.queue_key(scope, "parts", owner)] = row
            masters.bind_desktop_id(req, db, row, lid)
            case = i % 12
            if case == 0:
                local.append(dict(part, id="duplicate-" + pid))
            elif case == 1:
                row.pop("received_at")
            elif case == 2:
                row["scope"] = "other"
            elif case == 3:
                part["supplier_quote_number"] = "Q"
            elif case == 4:
                part["active"] = False
            elif case == 5:
                row["actor"] = "changed"
            elif case == 6:
                part["item_type"] = "service"
            elif case == 7:
                db.execute("INSERT INTO desktop_unlinked VALUES (?,?,?)", (scope, "parts", pid))
            local.append(part)
            remote.append(ET.fromstring(
                f"<ItemInventoryRet><ListID>{lid}</ListID><FullName>{sku}</FullName></ItemInventoryRet>"))
            amount = rng.randint(5, 45)
            orders.append(dict(id=f"order-{i}", txn=f"txn-{i}", po_number=str(1000+i), vendor_id="vendor",
                               supplier="Store", status="On order",
                               lines=[dict(item=sku, item_id=lid, quantity=amount, received=0)]))
            if case >= 8:
                eligible[pid] = amount
    path.write_text(json.dumps(dict(items=local)))
    items.save_page(req, record, dict(run="verified"), remote, 0)
    for phase in ("initial", "partial", "retry", "complete", "retry", "decrease"):
        rng.shuffle(orders)
        for order in orders:
            line = order["lines"][0]
            if phase == "partial":
                order["status"] = "Partially received"
                line["received"] = rng.randint(1, line["quantity"] - 1)
            elif phase == "complete":
                order["status"] = "Received"
                line["received"] = line["quantity"]
            elif phase == "decrease":
                order["status"] = "Partially received"
                line["received"] -= 1
        stock.sync(req, record, [], orders)
        state = po._read(stock.path(req), {})
        if phase == "initial":
            assert not state["review"]
        elif phase == "decrease":
            assert len(state["review"]) == 240
        else:
            assert len(state["review"]) == 160
        if phase in ("retry", "decrease"):
            assert state["added"] == 0
    assert data._pds_stock_balances(req) == eligible
    assert len(po._receive_events(req, "pds")) == len(eligible) * 2


def test_hub_and_document_review_show_the_same_link_and_warning(site, monkeypatch):
    from contextlib import nullcontext

    req, record, row, receive, path = site
    receive(2)
    monkeypatch.setattr(directory, "profile", lambda *args, **kwargs: nullcontext((None, record)))
    monkeypatch.setattr(masters, "quoted_parts", lambda _: [])
    catalog = masters.browse(req, "parts", "")
    assert catalog["items"][0]["status"] == "linked"
    assert catalog["recent"][0]["local"] == "physical"
    assert catalog["recent"][0]["queue_local"] == row["local"]
    path.write_text(json.dumps(dict(items=[dict(id="physical", part_number="DC-02", item_type="part")])))
    assert masters.browse(req, "parts", "")["items"][0]["status"] == "review"
    with directory.connection(req) as db:
        line = dict(local_id="physical", source_type="part", code="DC-01")
        posting.checked_suggestions(req, db, record, {"items": {}}, "supplier_po", [line])
        assert line["ambiguous"] and not line["match"] and "changed" in line["match_detail"]
        with pytest.raises(HTTPException, match="catalog match changed"):
            auto.choices(req, db, record, {"items": {}}, "supplier_po", {}, dict(lines=[
                dict(local_id="physical", source_type="part", code="DC-01")]))


def test_lost_vendor_response_with_conflicting_email_stays_issued(client, ready, tmp_path):
    auth, body = seed(client, ready, tmp_path, "suppliers")
    assert client.post(BASE + "/masters", json=body).json()["status"] == "queued"
    ticket, _ = begin(client, auth)
    assert respond(client, ticket, checks(poll(client, ticket))) == "80"
    assert poll(client, ticket)[0].tag == "VendorAddRq"
    close(client, ticket)
    assert client.post(BASE + "/directory/read", json={"confirm": True}).is_success
    ticket, _ = begin(client, auth)
    for entity, progress in (("Customer", "50"), ("Vendor", "100")):
        query, = poll(client, ticket)
        rs = response(query, iteratorRemainingCount="0", statusSeverity="Info")
        if entity == "Vendor":
            element(rs, "VendorRet", dict(ListID="foreign", FullName=body["name"], Email="unrelated@another.test"))
        assert accept(client, ticket, rs) == progress
    assert not poll(client, ticket)
    close(client, ticket)
    status = client.get(BASE + "/masters", params={"kind": "suppliers", "history_only": True}).json()
    assert status["recent"][0]["state"] == "issued"
