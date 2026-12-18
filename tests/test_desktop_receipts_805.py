"""Simulated Web Connector snapshots. No live accounting records or sends."""
import json
from types import SimpleNamespace as NS
from xml.etree import ElementTree as ET

import pytest

from app.routers import data, pds_purchase_orders as po
from app.services import pds_desktop_directory as directory, pds_desktop_items as items
from app.services import pds_desktop_stock as stock, pds_native_purchase_orders as native


def setup_site(tmp_path, monkeypatch, case="exact"):
    req = NS(app=NS(state=NS(data_dir=tmp_path, project_root=tmp_path)))
    record = dict(username="desk", company="Sample", file="Sample.QBW", verified_at="today")
    scope = directory.company_scope(record)
    parts = [dict(id="one", part_number="dc-01", item_type="part"),
             dict(id="other", part_number="DC-02", item_type="part")]
    if case == "duplicate_local":
        parts.append(dict(parts[0], id="another"))
    if case in ("quote", "saved_quote"):
        parts[0]["supplier_quote_number"] = "Q1"
    if case == "saved_quote_id":
        parts[0]["supplier_quote_id"] = "rfq-1"
    if case == "saved_quote_type":
        parts[0]["item_type"] = "quote"
    if case in ("inactive", "saved_inactive"):
        parts[0]["active"] = False
    catalog = tmp_path / "catalog.json"
    catalog.write_text(json.dumps(dict(items=parts)))
    monkeypatch.setattr(data, "_parts_path", lambda r: catalog)

    def item(ident, name, entity="ItemInventoryRet"):
        return ET.fromstring(f"<{entity}><ListID>{ident}</ListID><FullName>{name}</FullName></{entity}>")

    name = "Hardware:DC-01"
    entity = "ItemServiceRet" if case in ("service", "saved_service") else "ItemInventoryRet"
    rows = [item("a", name, entity), item("b", "DC-02")]
    if case == "duplicate_remote":
        rows.append(item("c", "Other:DC-01"))
    items.save_page(req, record, dict(run="list"), rows, 0)
    if case in ("scope", "saved_scope"):
        record["item_catalog"]["scope"] = "other"
    if case in ("saved_missing", "saved_legacy_auto"):
        record.pop("item_catalog")
    if case == "saved_legacy_auto":
        record.pop("verified_at")
    with directory.connection(req) as db:
        if case == "unlinked":
            db.execute("INSERT INTO desktop_unlinked VALUES (?,?,?)", (scope, "parts", "one"))
        if case.startswith("saved_"):
            actor = "automatic-exact" if case == "saved_legacy_auto" else "office"
            db.execute("INSERT INTO links VALUES (?,?,?,?,?,?)", (scope, "parts", "one", "a", actor, "today"))
    if case in ("renamed", "saved_renamed"):
        name = "Hardware:Changed"

    def refresh(count, *, orders=1):
        session = {}
        native.start(session)
        root = ET.fromstring('<QBXML><QBXMLMsgsRs><PurchaseOrderQueryRs requestID="ap-1" '
                             'statusCode="0"/></QBXMLMsgsRs></QBXML>')
        for i in range(orders):
            root[0][0].append(ET.fromstring(f"""<PurchaseOrderRet>
                <TxnID>txn{i}</TxnID><TxnDate>2026-12-01</TxnDate><RefNumber>{1000+i}</RefNumber>
                <VendorRef><ListID>v</ListID><FullName>Store</FullName></VendorRef>
                <TotalAmount>60</TotalAmount><IsFullyReceived>{str(count == 6).lower()}</IsFullyReceived>
                <PurchaseOrderLineRet><ItemRef><ListID>a</ListID><FullName>{name}</FullName></ItemRef>
                <Quantity>6</Quantity><ReceivedQuantity>{count}</ReceivedQuantity></PurchaseOrderLineRet>
                </PurchaseOrderRet>"""))
        assert native.consume(req, record, session, root) == "100"
        assert not record.get("stock_sync_error")
        with directory.connection(req) as db:
            return dict(db.execute("SELECT local, remote FROM links WHERE company=? AND kind='parts'", (scope,)))
    return req, refresh


def test_batch_receipts_link_only_requested_part_once(tmp_path, monkeypatch):
    req, refresh = setup_site(tmp_path, monkeypatch)
    assert refresh(0, orders=100) == {}
    for received in (2, 2, 5, 6, 6):
        assert refresh(received, orders=100) == {"one": "a"}
        assert data._pds_stock_balances(req) == {"one": received * 100}
        assert not po._read(stock.path(req), {})["review"]
    assert len(po._receive_events(req, "pds")) == 300
    refresh(4, orders=100)
    assert len(po._read(stock.path(req), {})["review"]) == 100
    assert data._pds_stock_balances(req) == {"one": 600}


@pytest.mark.parametrize("case", ["duplicate_local", "duplicate_remote", "service", "saved_service", "inactive",
                                   "scope", "quote", "unlinked", "renamed", "saved_inactive", "saved_quote",
                                   "saved_quote_id", "saved_quote_type", "saved_scope", "saved_missing",
                                   "saved_legacy_auto", "saved_renamed"])
def test_receipt_needs_office_review(tmp_path, monkeypatch, case):
    req, refresh = setup_site(tmp_path, monkeypatch, case)
    before = refresh(0)
    assert refresh(6) == before
    assert not data._pds_stock_balances(req)
    assert len(po._read(stock.path(req), {})["review"]) == 1


def test_new_link_does_not_recount_opening_history(tmp_path, monkeypatch):
    req, refresh = setup_site(tmp_path, monkeypatch)
    assert refresh(4) == {"one": "a"}
    assert not data._pds_stock_balances(req)
    refresh(6)
    refresh(6)
    assert data._pds_stock_balances(req) == {"one": 2}


@pytest.mark.parametrize("source,label,accepted", [
    ("30 Days", "Net 30", True), ("Net-30", "30 Days", True),
    ("Net 30", "60 Days", False), ("2% 10 Net 30", "Net 30", False),
])
def test_queue_uses_confirmed_equivalent_day_terms(tmp_path, source, label, accepted):
    from fastapi import HTTPException
    from app.services import pds_desktop_auto as auto

    req = NS(app=NS(state=NS(data_dir=tmp_path)))
    record = dict(username="desk", company="Sample", file="Sample.QBW", verified_at="today")
    scope = directory.company_scope(record)
    item = ET.fromstring("<ItemInventoryRet><ListID>p</ListID><FullName>DC-01</FullName></ItemInventoryRet>")
    items.save_page(req, record, dict(run="list"), [item], 0)
    check = dict(party="payer")
    old = dict(kind="invoice", scope=scope, state="created", txn="ref", reference="1", check=check,
               ids=dict(terms="t", exempt_code="e"), values=dict(source_terms=source, terms=label,
               exempt_code="Non", lines=[dict(taxable=False, item="Other")]))
    values = dict(terms="Net 30", lines=[dict(code="DC-01", taxable=False)])
    with directory.connection(req) as db:
        def choose():
            return auto.choices(req, db, record, dict(items=dict(previous=old)), "invoice", check, values)
        if accepted:
            payload, ids = choose()
            assert payload.terms == label and payload.item_ids == ["p"]
            assert ids == dict(terms="t", exempt_code="e")
        else:
            with pytest.raises(HTTPException, match="Confirm QuickBooks terms"):
                choose()
