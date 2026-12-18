"""Admin-finalized documents, fake mail transport and simulated Desktop sessions only."""
import json
from types import SimpleNamespace
from xml.etree import ElementTree as ET

import pytest
from fastapi import HTTPException
from app.routers import pds_purchase_orders as orders
from app.services import moses_pds_document_email as mail
from app.services import pds_desktop_directory as directory, pds_desktop_items as items
from app.services import pds_desktop_posting as posting, pds_quickbooks_bridge as qb
from app.services import pds_desktop_auto as auto, pds_qbwc as desktop, pds_quickbooks_purchase_orders as po_bridge
from test_desktop_auto_802 import (
    BASE, accept, begin, check_replies, client, close, desktop_status, element, invoice,
    link, make_context, poll, ready, respond, response, send, supplier,
)
from test_desktop_learning_800 import paired


PO = "supplier_po:PO-00005"


def allow_admin(client, *, active=True, role="office_admin"):
    client.app.state.users_store = SimpleNamespace(
        get_by_id=lambda ident: dict(id=ident, role=role, active=active))


def order(req):
    return orders.update_order("po1", orders.POInput(data={"status": "Ordered"}), req)


def receive_items(client, auth, entries):
    assert client.post(BASE + "/items/read", json={"confirm": True}).is_success
    ticket, _ = begin(client, auth)
    rs = response(send(client, ticket), iteratorRemainingCount="0", statusSeverity="Info")
    for entity, name, ident in entries:
        element(rs, entity, {"FullName": name, "ListID": ident})
    element(rs, "ItemSalesTaxRet", {"FullName": "Sales Tax", "ListID": "district", "TaxRate": "7.75"})
    return ticket, accept(client, ticket, rs)


def expect_one_add(client, ticket, kind):
    queries = poll(client, ticket)
    assert queries[0].tag == kind + "QueryRq"
    assert respond(client, ticket, check_replies(queries)) == "95"
    add, = poll(client, ticket)
    assert add.tag == kind + "AddRq"
    assert poll(client, ticket) is None


@pytest.mark.parametrize("reference", ["", "work_order", "job_id", "customer_id"])
def test_standalone_po_requires_no_unresolved_job(client, ready, tmp_path, reference):
    req, source = supplier(client, ready, tmp_path)
    source.update(job_id="", work_order="", customer="")
    if reference:
        source[reference] = "missing"
    (tmp_path / "pds_purchase_orders/records.json").write_text(json.dumps([source]))
    if reference in ("work_order", "job_id"):
        with pytest.raises(HTTPException) as rejected:
            order(req)
        assert rejected.value.status_code == 409
        assert not desktop_status(client)["postings"]
        return
    result = order(req)
    assert not desktop_status(client)["awaiting_matches"]
    if reference:
        assert not desktop_status(client)["postings"]
    else:
        assert result["quickbooks"]["state"] == "queued", result
        ticket, _ = begin(client, ready[0])
        expect_one_add(client, ticket, "PurchaseOrder")


@pytest.mark.parametrize("case", ["ready", "stop", "edit", "inactive", "demoted", "replaced", "expired"])
def test_only_unchanged_authorized_orders_resume_after_item_refresh(client, ready, tmp_path, case):
    req, source = supplier(client, ready, tmp_path)
    allow_admin(client, active=case != "inactive", role="office" if case == "demoted" else "office_admin")
    path = tmp_path / "pds_purchase_orders/records.json"
    source["line_items"] = json.dumps([dict(item="Closer", quantity=1, rate=240),
                                       dict(item="Hinge", quantity=1, rate=250)])
    path.write_text(json.dumps([source]))
    result = order(req)
    assert result["quickbooks"]["state"] == "needs_review", result
    status = desktop_status(client)
    assert PO in status["awaiting_matches"], result
    assert PO not in status["postings"]
    if case == "stop":
        url = BASE + "/posting/supplier_po/PO-00005/stop-matching"
        payload = dict(check_id=status["awaiting_matches"][PO]["id"])
        assert client.post(url, json=payload, headers={"office-role":"office"}).status_code == 403
        assert client.post(url, json=dict(check_id="a" * 32)).status_code == 409
        assert client.post(url, json=payload).json() == {"state": "stopped"}
    if case == "expired":
        with directory.profile(req) as (profile_path, record):
            record["awaiting_matches"][PO]["approved"] = "2000-01-01T00:00:00+00:00"
            desktop._store(profile_path, record)
    if case == "edit":
        saved, = json.loads(path.read_text())
        saved.update(notes="Different instructions")
        path.write_text(json.dumps([saved]))
    ticket, progress = receive_items(client, ready[0], [
        ("ItemNonInventoryRet", "Hardware:Closer", "another" if case=="replaced" else "hardware"),
        ("ItemNonInventoryRet", "Hardware:Hinge", "hinge")])
    status = desktop_status(client)
    assert PO not in status["awaiting_matches"]
    if case == "ready":
        assert PO in status["postings"], progress
        assert poll(client, ticket)[0].tag == "PurchaseOrderQueryRq"
    else:
        assert PO not in status["postings"]
        assert progress == "100"
    close(client, ticket)
    if case == "stop":
        saved, = json.loads(path.read_text())
        replay = auto.after_action(req, "supplier_po", saved["po_number"], status["company_scope"], order=saved)
        assert replay["quickbooks"]["state"] == "needs_review"
        assert not desktop_status(client)["postings"]


def test_supplier_link_completes_a_new_order(client, ready, tmp_path):
    req, _ = supplier(client, ready, tmp_path)
    allow_admin(client)
    with directory.connection(req) as db:
        db.execute("DELETE FROM links WHERE kind='suppliers'")
        db.commit()
    result = order(req)
    assert PO in desktop_status(client)["awaiting_matches"], result
    link(client, "suppliers", "s1")
    ticket, _ = begin(client, ready[0])
    assert PO not in desktop_status(client)["awaiting_matches"]
    expect_one_add(client, ticket, "PurchaseOrder")


def test_external_invoice_send_waits_for_active_item_then_checks_before_add(client, ready, make_context):
    ctx, number = invoice(client, ready, make_context, count=0)
    req = ctx.request
    allow_admin(client)
    proposal = mail.propose(req, "invoice", number)["proposal"]
    result = mail.decide(req, proposal["id"], True)
    assert result["sent"] and result["quickbooks"]["state"] == "needs_review"
    assert "invoice:" + number in desktop_status(client)["awaiting_matches"], result
    ticket, progress = receive_items(client, ready[0], [("ItemNonInventoryRet", "Hardware:Closer", "hardware")])
    assert "invoice:" + number in desktop_status(client)["postings"], progress
    assert len(ctx.calls) == 1
    expect_one_add(client, ticket, "Invoice")


@pytest.mark.parametrize("code,description,kind,name,expected", [
    ("LABOR", "Single Tech Labor · Trip 2 · 2026-12-10", "ItemServiceRet", "Labor", True),
    ("LABOR", "Crew Labor · Trip 1 · 2026-12-10", "ItemServiceRet", "Labor", False),
    ("LABOR", "Crew Labor · Trip 1 · 2026-12-10", "ItemServiceRet", "Crew Labor", True),
    ("TRIP", "Visit", "ItemOtherChargeRet", "Trip Charge", True),
    ("FUEL", "Transport", "ItemOtherChargeRet", "Fuel Surcharge", True),
    ("TRIP", "Visit", "ItemNonInventoryRet", "Trip", False),
    ("FUEL", "Transport", "ItemInventoryRet", "Fuel Surcharge", False),
])
def test_service_match_uses_distinct_crew_and_known_charge_types(paired, code, description, kind, name, expected):
    req, record, db, _ = paired
    root = ET.Element("Test")
    node = element(root, kind, dict(ListID="charge", FullName=name))
    items.save_page(req, record, {"run": "r"}, [node], 0)
    line = dict(code=code, description=description)
    items.suggestions(db, record, {"items": {}}, "invoice", [line])
    assert bool(posting.verified_match(line)) is expected, line


def test_generated_invoice_with_taxable_part_and_three_standard_charges(client, ready, make_context):
    ctx, number = invoice(client, ready, make_context)
    req = ctx.request
    entries = [
        ("ItemOtherChargeRet", "Travel:Trip Charge", "trip"),
        ("ItemOtherChargeRet", "Travel:Fuel Surcharge", "fuel"),
        ("ItemServiceRet", "Labor", "labor"),
        ("ItemNonInventoryRet", "Hardware:Closer", "hardware"),
    ]
    ticket, _ = receive_items(client, ready[0], entries)
    close(client, ticket)
    store = req.app.state.documents_store
    source = store.list_documents()[0]
    source["items"].extend([
        dict(item="TRIP", description="Trip Charge", qty=1, rate=25, taxable=False),
        dict(item="FUEL", description="Fuel Surcharge", qty=1, rate=10, taxable=False),
        dict(item="LABOR", description="Single Tech Labor · Trip 1 · 2026-12-10", qty=2, rate=40, taxable=False),
    ])
    store.update_document(source["filename"], source)
    ledger = qb._load(posting.journal(req))
    old = ledger["items"]["invoice:JS00001"]
    old["values"].update(exempt_code="Non")
    old["ids"]["exempt_code"] = "non"
    old["values"]["lines"].append(dict(item="Other", taxable=False))
    qb._save(posting.journal(req), ledger)
    proposal = mail.propose(req, "invoice", number)["proposal"]
    result = mail.decide(req, proposal["id"], True)
    assert result["sent"] and result["quickbooks"]["state"] == "queued", result
    ticket, _ = begin(client, ready[0])
    queries = poll(client, ticket)
    replies = check_replies(queries)
    for rs in replies:
        item = rs.find("ItemNonInventoryRet")
        if item is not None:
            entity, ident = next((kind, ident) for kind, name, ident in entries if name == item.findtext("FullName"))
            item.tag = entity
            item.find("ListID").text = ident
        code = rs.find("SalesTaxCodeRet")
        if code is not None and code.findtext("Name") == "Non":
            code.find("IsTaxable").text = "false"
            code.find("ListID").text = "non"
    assert respond(client, ticket, replies) == "95"
    add, = poll(client, ticket)
    assert add.tag == "InvoiceAddRq"
    assert {x.text for x in add.findall(".//ItemRef/ListID")} == {"trip", "fuel", "labor", "hardware"}
    assert poll(client, ticket) is None


def test_connector_refresh_does_not_pick_up_historical_preparation(client, ready, tmp_path):
    req, source = supplier(client, ready, tmp_path)
    allow_admin(client)
    source.update(status="Ordered")
    (tmp_path / "pds_purchase_orders/records.json").write_text(json.dumps([source]))
    row = po_bridge._rows(req)[source["po_number"]]
    po_bridge.prepare(req, row["number"], row["fingerprint"])
    ticket, progress = receive_items(client, ready[0], [("ItemNonInventoryRet", "Hardware:Closer", "hardware")])
    assert progress == "100"
    assert not desktop_status(client)["postings"]
    assert not desktop_status(client)["awaiting_matches"]
    close(client, ticket)


def test_changed_verified_terms_id_blocks_waiting_invoice(client, ready, make_context):
    ctx, number = invoice(client, ready, make_context, count=0)
    req = ctx.request
    allow_admin(client)
    proposal = mail.propose(req, "invoice", number)["proposal"]
    assert mail.decide(req, proposal["id"], True)["sent"]
    key = "invoice:" + number
    assert key in desktop_status(client)["awaiting_matches"]
    ledger = qb._load(posting.journal(req))
    ledger["items"]["invoice:JS00001"]["ids"]["terms"] = "changed"
    qb._save(posting.journal(req), ledger)
    ticket, progress = receive_items(client, ready[0], [("ItemNonInventoryRet", "Hardware:Closer", "hardware")])
    assert progress == "100"
    assert key not in desktop_status(client)["postings"]
    assert key not in desktop_status(client)["awaiting_matches"]
    close(client, ticket)
