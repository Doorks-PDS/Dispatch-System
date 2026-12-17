"""Exercise the actual PDS purchasing and pickup HTTP routes against temporary records."""
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.routers import data, pds_purchase_orders as po, pds_task_pickups as pickups
from app.services.pds_roles import effective_role


BASE = "/pds-purchase-orders"


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setenv("DOORKS_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(data, "_parts_path", lambda _: tmp_path / "parts_catalog.json")
    app = FastAPI()
    app.state.data_dir = app.state.project_root = tmp_path
    app.state.employees_store = SimpleNamespace(list=lambda: [
        dict(id="worker", login_user_id="user", name="Assigned", role="tech")])
    app.include_router(po.router)
    app.include_router(pickups.router)

    @app.middleware("http")
    async def identify(request, handler):
        role = request.headers["role"]
        request.state.auth_user = dict(id="user", name="Assigned", role=role)
        request.state.auth_role = effective_role(role)
        request.scope["session"] = {"active_platform": "pds"}
        return await handler(request)

    path = tmp_path / "pds_purchase_orders" / "records.json"
    path.parent.mkdir()
    lines = [dict(item="C-10", description="Concealed closer · $891.00 each", quantity="2.00",
                  rate=891, taxable=True, source=dict(cost=891), estimate_source='{"rate":891}')]
    order = dict(id="order", po_number="PO-123", vendor="Supplier", status="Ordered",
                 quantity=2, description="Install two closers\nTax: 77.32", line_items=json.dumps(lines),
                 unit_cost=891, tax=77.32, total=1859.32, payment_status="Unpaid", invoice_reference="private",
                 cost_history=[dict(amount=891)], notes="private", new_field=dict(profit=891))
    path.write_text(json.dumps([order, dict(order, id="legacy", po_number="PO-124", line_items=lines)]))
    suppliers = tmp_path / "pds_suppliers"
    suppliers.mkdir()
    (suppliers / "records.json").write_text(json.dumps([dict(id="v", name="Supplier", notes="private")]))
    (tmp_path / "parts_catalog.json").write_text(json.dumps({"items": [
        dict(id="p", part_number="C-10", description="Closer", supplier_id="v", supplier_rate=891)]}))
    task = str(uuid4())
    (tmp_path / "pds_calendar_tasks.json").write_text(json.dumps({
        task: dict(employee_id="worker", po_id="order", job_number="1226-2")}))
    with TestClient(app) as client:
        yield client, path, task


@pytest.mark.parametrize("role", ["lead", "tech", "hybrid"])
def test_field_po_lists_and_pickups_are_quantity_only_and_direct_writes_are_blocked(api, role):
    client, path, task = api
    before = path.read_bytes()
    client.headers["role"] = role
    orders = client.get(BASE).raise_for_status().json()["items"]
    assert len(orders) == 2
    for order in orders:
        assert order["quantity"] == 2 and order["description"] == "Install two closers"
        lines = order["line_items"]
        assert (json.loads(lines) if isinstance(lines, str) else lines) == [
            {"item":"C-10", "description":"Concealed closer", "quantity":"2.00"}]
    pickup = client.get(f"/tasks/{task}/purchase-order").raise_for_status().json()
    assert pickup["items"] == [{"part":"C-10", "description":"Concealed closer", "quantity":"2.00"}]
    supplier = client.get(BASE + "/suppliers").raise_for_status().json()
    parts = client.get(BASE + "/suppliers/v/parts").raise_for_status().json()
    assert parts["items"][0]["part_number"] == "C-10"
    exposed = json.dumps([orders, pickup, supplier, parts])
    for token in ("891", "77.32", "1859", "private", "cost", "tax", "total", "price", "rate", "payment", "profit"):
        assert token not in exposed
    for route in ("?payables=true", "/order/document.pdf", "/estimate-parts", "/sales-estimate-parts",
                  "/jobs/job/estimate-parts", "/editor-drafts/po"):
        assert client.get(BASE + route).status_code == 403
    assert client.put(BASE + "/editor-drafts/po", json={"content":{"rate":1}}).status_code == 403
    assert client.post(BASE + "/ai-po/pds", data={"email_text":"Prepare order"}).status_code == 403
    assert client.post(BASE, json={"data":{"vendor":"Supplier"}}).status_code == 403
    assert client.patch(BASE + "/order", json={"data":{"status":"Ordered"}}).status_code == 403
    assert path.read_bytes() == before


@pytest.mark.parametrize("role", ["office", "office_admin"])
def test_office_retains_prices_and_pdf(api, role):
    client, _, _ = api
    client.headers["role"] = role
    item = client.get(BASE).raise_for_status().json()["items"][0]
    assert item["total"] == 1859.32 and json.loads(item["line_items"])[0]["rate"] == 891
    assert client.get(BASE + "/order/document.pdf").raise_for_status().content.startswith(b"%PDF")
    parts = client.get(BASE + "/suppliers/v/parts").raise_for_status().json()
    assert parts["items"][0]["supplier_rate"] == 891


def test_hybrid_delivery_counts_and_retries_without_cost_history_or_notes(api):
    client, _, _ = api
    client.headers["role"] = "hybrid"
    def receiving():
        response = client.get(BASE + "/receiving/pds").raise_for_status()
        assert "$891" not in response.text and "77.32" not in response.text and "cost_history" not in response.text
        return response.json()
    [line] = receiving()["orders"][0]["lines"]
    assert line["remaining"] == 2 and line["description"] == "Concealed closer"
    assert line["part_id"] == "p"
    payload = {"request_id":str(uuid4()), "lines":[{"key":line["key"], "quantity":1, "catalog_id":line["part_id"]}]}
    stock = dict(payload, lines=[dict(payload["lines"][0], stock=True)])
    assert client.post(BASE + "/delivery/order", json=stock).status_code == 403
    legacy = dict(quantity=1, request_id="stock", to_inventory=True, sku="C-10")
    assert client.post(BASE + "/receiving/pds/legacy", json=legacy).status_code == 403
    for duplicate in (False, True):
        response = client.post(BASE + "/delivery/order", json=payload).raise_for_status()
        assert response.json() == {"received":1, "duplicate":duplicate}
    assert receiving()["orders"][0]["lines"][0]["remaining"] == 1
    client.headers["role"] = "office"
    receipt = dict(quantity=1, request_id="previous", notes="private")
    client.post(BASE + "/receiving/pds/legacy", json=receipt).raise_for_status()
    client.headers["role"] = "hybrid"
    assert "private" not in str(receiving())
    retry = client.post(BASE + "/receiving/pds/legacy", json=receipt).raise_for_status()
    assert retry.json()["duplicate"] and "private" not in retry.text


def test_hybrid_cannot_receive_unissued_drafts(api):
    client, path, _ = api
    rows = json.loads(path.read_text())
    rows[0]["status"] = "Draft"
    path.write_text(json.dumps(rows))
    client.headers["role"] = "office"
    line = client.get(BASE + "/receiving/pds").raise_for_status().json()["orders"][0]["lines"][0]
    client.headers["role"] = "hybrid"
    orders = client.get(BASE + "/receiving/pds").raise_for_status().json()["orders"]
    assert [order["po_id"] for order in orders] == ["legacy"]
    payload = {"request_id":str(uuid4()), "lines":[{"key":line["key"], "quantity":1}]}
    assert client.post(BASE + "/delivery/order", json=payload).status_code == 403
    legacy = dict(quantity=1, request_id="unissued")
    assert client.post(BASE + "/receiving/pds/order", json=legacy).status_code == 403
    assert not client.get(BASE + "/receiving/pds").json()["events"]
