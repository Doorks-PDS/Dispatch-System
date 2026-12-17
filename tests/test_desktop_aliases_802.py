"""The same document can use an existing Desktop link without opening the Hub."""
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.services import pds_desktop_dependencies as dependencies
from app.services import pds_desktop_directory as directory
from app.services import pds_desktop_items as items
from app.services import pds_desktop_masters as masters
from app.services import pds_desktop_numbers as numbers
from app.services import pds_desktop_posting as posting

from test_desktop_learning_800 import paired
from test_pds_desktop_masters_650 import (
    BASE, begin, checks, client, close, element, poll, prepare, ready, respond, seed, catalog,
)


def test_invoice_inline_match_without_hub_and_respect_deliberate_unlink(client, ready):
    auth, customer = ready
    run = catalog(client, auth)
    number = prepare(client, "invoice")
    path = BASE + "/posting/invoice/" + number
    # Customer name alone with a different email is not enough.
    assert client.get(path).status_code == 409
    client.app.state.crm_store.update_customer(customer["id"], {"email": "office@example.test"})
    assert client.get(path).json()["party"] == "cu1"
    assert client.post(BASE + "/directory/customers/unlink", json=dict(
        local=customer["id"], remote="cu1", run=run)).is_success
    assert client.get(path).status_code == 409


@pytest.mark.parametrize("kind,conflict", [("suppliers", False), ("vendors", False), ("suppliers", True)])
def test_live_vendor_probe_links_once_or_reviews(client, ready, tmp_path, kind, conflict):
    auth, body = seed(client, ready, tmp_path, kind)
    path = BASE + "/masters"
    assert client.post(path, json=body).json()["status"] == "queued"
    ticket, _ = begin(client, auth)
    queries = poll(client, ticket)
    vendor = next(i for i, query in enumerate(queries) if query.tag == "VendorQueryRq")
    assert "VendorAddress" in [node.text for node in queries[vendor].findall("IncludeRetElement")]
    results = checks(queries)
    data = dict(ListID="new-vendor", Name=body["name"], IsActive="true")
    if conflict:
        data["Email"] = "unexpected@example.test"
    element(results[vendor], "VendorRet", data)
    assert respond(client, ticket, results) == "100"
    assert poll(client, ticket) is None
    close(client, ticket)
    result = client.get(path, params={"kind": kind}).json()["recent"][0]
    assert result["state"] == ("blocked" if conflict else "linked")
    assert result["list_id"] == ("" if conflict else "new-vendor")


def matched(paired, line, rows=None, ledger=None):
    req, record, db, scope = paired
    if rows is None:
        rows = [dict(id="p", part_number="D-80", item_type="part")]
    items.catalog_aliases([line], rows)
    items.suggestions(db, record, ledger or {"items": {}}, "invoice", [line])
    posting.annotate_requests(record, [line])
    return line


def test_typed_sku_can_reuse_catalog_list_id_and_vice_versa(paired):
    _, record, db, scope = paired
    db.execute("INSERT INTO links VALUES (?,?,?,?,?,?)", (scope, "parts", "p", "a", "office", "today"))
    assert matched(paired, dict(code="d-80"))["match"]["id"] == "a"
    db.execute("DELETE FROM links")
    db.execute("INSERT INTO desktop_charge_matches VALUES (?,?,?,?,?)",
               (scope, "code:d-80", "b", "office", "today"))
    assert matched(paired, dict(code="D-80", local_id="p"))["match"]["id"] == "b"
    db.execute("INSERT INTO links VALUES (?,?,?,?,?,?)", (scope, "parts", "p", "a", "office", "today"))
    assert matched(paired, dict(code="D-80", local_id="p"))["ambiguous"]
    assert not matched(paired, dict(code="D-80"))["match"]


def test_typed_sku_carries_only_exact_unambiguous_catalog_history_across_doc_types(paired):
    _, record, db, scope = paired
    old = dict(scope=scope, kind="supplier_po", state="created", ids={"item:Former": "a"},
               values=dict(lines=[dict(code="D-80", local_id="p", item="Former")]))
    ledger = {"items": {"old": old}}
    assert matched(paired, dict(code="D-80"), ledger=ledger)["match"]["id"] == "a"
    duplicate = [dict(id=ident, part_number="D-80") for ident in ("p", "q")]
    assert not matched(paired, dict(code="D-80"), duplicate, ledger)["match"]
    assert not matched(paired, dict(code="D-80", source_type="quote"), ledger=ledger)["match"]
    assert not matched(paired, dict(code="D-80", source_type="service"), ledger=ledger)["match"]
    assert not matched(paired, dict(code="D-80", local_id="different"), ledger=ledger)["match"]
    old["scope"] = "another-company"
    missing = matched(paired, dict(code="D-80"), ledger=ledger)
    assert missing["suggest_create"] and "create" in missing["match_detail"]


@pytest.mark.parametrize("typed", [True, False])
def test_pending_item_requests_follow_a_unique_alias_and_block_another_add(paired, typed):
    _, record, db, scope = paired
    local = "p" if typed else "line-" + numbers.digest(b"code:d-80")
    key = masters.queue_key(scope, "parts", local)
    row = dict(scope=scope, kind="parts", name="D80 short", entity="ItemNonInventory",
               state="queued", id="req", local=local, source=dict(name="D-80"), detail="Waiting")
    if not typed:
        row["line_identity"] = "code:d-80"
    record["master_queue"] = {key: row}
    line = matched(paired, dict(code="D-80", local_id="" if typed else "p", item="D80 short"))
    assert line["master_request"] == "req" and not line.get("suggest_create")
    state, detail = masters.catalog_state(db, record, "parts", "other", "d-80")
    assert state == "review" and "waiting" in detail
    payload = SimpleNamespace(item_ids=[""], master_requests=["req"], use_saved_matches=False, item_run="r")
    assert dependencies.dependencies(record, [line], payload)[0]["local"] == local
    row["entity"] = "ItemService"
    with pytest.raises(HTTPException):
        dependencies.dependencies(record, [line], payload)
    row["entity"] = "ItemNonInventory"
    row["id"] = "replacement"
    with pytest.raises(HTTPException):
        dependencies.dependencies(record, [line], payload)


def test_conflicting_aliases_cannot_follow_an_unrelated_request(paired):
    _, record, db, scope = paired
    record["master_queue"] = {}
    for local in ("p", "line-" + numbers.digest(b"code:d-80")):
        record["master_queue"][masters.queue_key(scope, "parts", local)] = dict(
            scope=scope, kind="parts", name="D-80", entity="ItemNonInventory",
            id=local, state="issued", local=local, line_identity="code:d-80", detail="Waiting")
    line = matched(paired, dict(code="D-80"))
    assert line["ambiguous"] and not line.get("master_request") and not line.get("suggest_create")


def test_catalog_alias_rechecked_when_desktop_replies(paired, monkeypatch):
    req, record, db, scope = paired
    key = masters.queue_key(scope, "parts", "p")
    row = dict(scope=scope, kind="parts", name="Closers:DC-01", entity="ItemNonInventory",
               state="queued", id="req", local="p", source=dict(name="D-80"), detail="Waiting")
    record["master_queue"] = {key: row}
    rows = [dict(id="p", part_number="D-80", item_type="part")]
    monkeypatch.setattr(masters, "sources", lambda *_: rows)
    line = matched(paired, dict(code="D-80", item=row["name"]), rows)
    payload = SimpleNamespace(item_ids=[""], master_requests=["req"], use_saved_matches=False, item_run="r")
    waiting = dependencies.dependencies(record, [line], payload)
    post = dict(scope=scope, kind="invoice", waiting_items=waiting, values=dict(lines=[line], expected_ids={}))
    assert dependencies.resolve(req, record, post) is False
    row.update(state="created", list_id="a")
    db.execute("INSERT INTO links VALUES (?,?,?,?,?,?)", (scope, "parts", "p", "a", "office", "today"))
    db.commit()
    rows.append(dict(id="another", part_number="D-80"))
    with pytest.raises(ValueError, match="catalog entry"):
        dependencies.resolve(req, record, post)
    rows.pop()
    assert dependencies.resolve(req, record, post)
    assert post["values"]["expected_ids"] == {"item:Closers:DC-01": "a"}


def test_prior_typed_code_receipt_reused_by_picked_catalog_item(paired):
    _, _, _, scope = paired
    prior = dict(scope=scope, kind="supplier_po", state="created", ids={"item:Short": "b"},
                 values=dict(lines=[dict(code="D-80", item="Short")]))
    line = matched(paired, dict(local_id="p", code="D-80"), ledger={"items": {"doc": prior}})
    assert line["match"]["id"] == "b"


def test_manufacturer_reference_alone_needs_review(paired):
    _, record, db, scope = paired
    db.execute("UPDATE desktop_items SET part_key='manufacturer' WHERE id='a'")
    line = matched(paired, dict(code="Manufacturer"))
    assert line["match"]["id"] == "a" and not posting.verified_match(line)
