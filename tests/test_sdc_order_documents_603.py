"""Ticket/document behavior with the real workspace and vault HTTP routes."""
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from app.routers import document_vault, sdc_order_documents, workspaces


@pytest.fixture
def client(tmp_path):
    app = FastAPI()
    app.state.data_dir = tmp_path

    @app.middleware("http")
    async def auth(request: Request, call_next):
        request.state.auth_user = {"id": "tester", "name": "Office Admin"} if request.headers.get("x-user", "yes") == "yes" else None
        request.state.auth_role = request.headers.get("x-role", "office_admin")
        request.scope["session"] = {"active_platform": request.headers.get("x-workspace", "sdc")}
        return await call_next(request)

    app.include_router(sdc_order_documents.router)
    app.include_router(workspaces.router)
    app.include_router(document_vault.router)
    with TestClient(app) as test:
        test.data_dir = tmp_path
        yield test


def seed(client, kind, rows, platform="sdc"):
    path = client.data_dir / "business_workspaces" / platform / (kind + ".json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rows), encoding="utf-8")
    return path


def order(client, reference="SDC-100", customer="Oak House"):
    response = client.post("/workspaces/sdc/orders", json={"data": {"ref": reference, "customer": customer, "item": "Rattan door", "status": "Open"}})
    assert response.status_code == 200, response.text
    return response.json()["item"]


def native(client, kind, order_id, **fields):
    response = client.post("/workspaces/sdc/" + kind, json={"data": {"source_order_id": order_id, **fields}})
    assert response.status_code == 200, response.text
    return response.json()["item"]


def test_ticket_combines_native_and_uploaded_documents_without_posting_expenses(client):
    o = order(client)
    estimate = native(client, "estimates_invoices", o["id"], document_type="Estimate", customer=o["customer"], amount="320")
    invoice = native(client, "estimates_invoices", o["id"], document_type="Invoice", customer=o["customer"], amount="320")
    po = native(client, "purchase_orders", o["id"], vendor="Hardware supplier", customer=o["customer"], amount="42")
    expense = native(client, "expenses", o["id"], vendor="Lumber supplier", amount="18")
    response = client.post(f'/sdc/order-tickets/{o["id"]}/documents', data={"document_type": "receipt", "vendor": "Lumber supplier"}, files={"file": ("receipt.pdf", b"%PDF-1.4 test receipt", "application/pdf")})
    assert response.status_code == 200, response.text
    uploaded = response.json()["item"]
    assert uploaded["source_order_id"] == o["id"]
    assert uploaded["library_scope"] == "accounting"
    context = client.get(f'/sdc/order-tickets/{o["id"]}').json()
    assert len(context["documents"]) == 5
    assert {row["id"] for row in context["documents"]} == {estimate["id"], invoice["id"], po["id"], expense["id"], uploaded["id"]}
    assert len(client.get("/workspaces/sdc/expenses").json()["items"]) == 1
    assert client.get(f'/document-vault/sdc/{uploaded["id"]}/file').content == b"%PDF-1.4 test receipt"
    assert client.get("/document-vault/sdc?library_scope=accounting").json()["items"][0]["id"] == uploaded["id"]


def test_ambiguous_legacy_numbers_are_not_automatically_linked(client):
    a = order(client, "SAME")
    b = order(client, "SAME")
    seed(client, "purchase_orders", [{"id": "legacy-po", "work_order_number": "SAME", "po_number": "PO-OLD"}])
    for o in (a, b):
        context = client.get(f'/sdc/order-tickets/{o["id"]}').json()
        assert context["documents"] == []
        assert context["ambiguous_references"] == 1
    linked = client.post(f'/sdc/order-tickets/{a["id"]}/link', json={"collection": "purchase_orders", "record_id": "legacy-po"})
    assert linked.status_code == 200, linked.text
    assert len(client.get(f'/sdc/order-tickets/{a["id"]}').json()["documents"]) == 1
    assert client.get(f'/sdc/order-tickets/{b["id"]}').json()["documents"] == []
    assert client.post(f'/sdc/order-tickets/{b["id"]}/link', json={"collection": "purchase_orders", "record_id": "legacy-po"}).status_code == 409


def test_unique_legacy_number_and_estimate_conversion_links_are_preserved(client):
    seed(client, "orders", [{"id": "o1", "ref": "100", "source_estimate_id": "est-old"}, {"id": "o2", "ref": "200"}])
    seed(client, "estimates_invoices", [{"id": "est-old", "document_type": "Estimate"}, {"id": "invoice-old", "document_type": "Invoice", "source_estimate_id": "est-old"}, {"id": "not-linked", "document_type": "Invoice", "customer": "Same Name"}])
    seed(client, "purchase_orders", [{"id": "po-old", "work_order_number": "100"}, {"id": "other-po", "work_order_number": "200", "source_order_id": "o2"}])
    context = client.get("/sdc/order-tickets/o1").json()
    assert {row["id"] for row in context["documents"]} == {"est-old", "invoice-old", "po-old"}
    assert {row["match"] for row in context["documents"]} == {"source_estimate", "unique_order_number"}


@pytest.mark.parametrize("headers,status", [({"x-workspace": "pds"}, 403), ({"x-workspace": "doorks"}, 403), ({"x-role": "tech"}, 403), ({"x-role": "office"}, 403), ({"x-user": "no"}, 401)])
def test_ticket_access_stays_sdc_office_admin_only(client, headers, status):
    o = order(client)
    assert client.get(f'/sdc/order-tickets/{o["id"]}', headers=headers).status_code == status
    assert client.get(f'/sdc/order-tickets/{o["id"]}/brief', headers=headers).status_code == status
    assert client.post(f'/sdc/order-tickets/{o["id"]}/documents', headers=headers, data={"document_type": "receipt", "notes": "test"}).status_code == status


def test_source_order_is_validated_and_cannot_be_repointed(client):
    a = order(client)
    b = order(client, "SDC-200", "Another customer")
    seed(client, "orders", [{"id": "pds-only", "ref": "PDS"}], platform="pds")
    assert client.post("/workspaces/sdc/expenses", json={"data": {"source_order_id": "pds-only"}}).status_code == 404
    assert client.post("/workspaces/sdc/expenses", json={"data": {"source_order_id": a["id"], "work_order_number": "wrong"}}).status_code == 409
    record = native(client, "expenses", a["id"], amount="20")
    assert client.patch(f'/workspaces/sdc/expenses/{record["id"]}', json={"data": {"source_order_id": b["id"]}}).status_code == 409
    assert client.patch(f'/workspaces/sdc/expenses/{record["id"]}', json={"data": {"source_order_id": ""}}).status_code == 409
    result = client.patch(f'/workspaces/sdc/expenses/{record["id"]}', json={"data": {"notes": "Reviewed"}})
    assert result.status_code == 200
    assert result.json()["item"]["source_order_id"] == a["id"]


def test_order_and_document_identity_are_immutable(client):
    o = order(client)
    changed = client.patch(f'/workspaces/sdc/orders/{o["id"]}', json={"data": {"id": "spoofed", "created_at": "fake", "item": "Updated door"}}).json()["item"]
    assert changed["id"] == o["id"] and changed["created_at"] == o["created_at"]
    doc = native(client, "estimates_invoices", o["id"], document_type="Invoice", amount="10", document_number="spoofed")
    assert doc["document_number"] == "INV-00001"
    changed = client.patch(f'/workspaces/sdc/estimates_invoices/{doc["id"]}', json={"data": {"document_number": "spoofed", "notes": "Edit"}}).json()["item"]
    assert changed["document_number"] == doc["document_number"]
    assert client.patch(f'/workspaces/sdc/estimates_invoices/{doc["id"]}', json={"data": {"document_type": "Estimate"}}).status_code == 409


def test_exact_links_preserve_historical_invoice_snapshot_after_order_correction(client):
    o = order(client)
    invoice = native(client, "estimates_invoices", o["id"], document_type="Invoice", customer=o["customer"], work_order_number=o["ref"], amount="50")
    changed = client.patch(f'/workspaces/sdc/orders/{o["id"]}', json={"data": {"ref": "SDC-CORRECTED", "customer": "Corrected customer name"}})
    assert changed.status_code == 200
    saved = client.patch(f'/workspaces/sdc/estimates_invoices/{invoice["id"]}', json={"data": {"customer": o["customer"], "work_order_number": o["ref"], "notes": "Review original billed name"}})
    assert saved.status_code == 200, saved.text
    assert saved.json()["item"]["work_order_number"] == o["ref"]
    assert client.get(f'/sdc/order-tickets/{o["id"]}').json()["documents"][0]["id"] == invoice["id"]


def test_sdc_sequence_uses_existing_floor_and_is_unique_under_concurrent_creation(client):
    seed(client, "estimates_invoices", [{"id": "existing", "document_type": "Invoice", "document_number": "INV-00123"}])
    def create(_):
        response = client.post("/workspaces/sdc/estimates_invoices", json={"data": {"document_type": "Invoice", "amount": "25"}})
        assert response.status_code == 200, response.text
        return response.json()["item"]["document_number"]
    with ThreadPoolExecutor(max_workers=4) as pool:
        numbers = list(pool.map(create, range(8)))
    assert set(numbers) == {f"INV-{i:05d}" for i in range(124, 132)}


def test_approved_estimate_invoice_conversion_keeps_link_and_sequence(client):
    o = order(client)
    estimate = native(client, "estimates_invoices", o["id"], document_type="Estimate", status="Approved", amount="100")
    first = client.post(f'/workspaces/sdc/estimates/{estimate["id"]}/convert-to-invoice')
    assert first.status_code == 200
    invoice = first.json()["item"]
    assert invoice["source_order_id"] == o["id"]
    assert invoice["status"] == "Draft" and invoice["document_number"] == "INV-00001"
    assert client.post(f'/workspaces/sdc/estimates/{estimate["id"]}/convert-to-invoice').json()["already_exists"]
    second = native(client, "estimates_invoices", o["id"], document_type="Invoice", amount="200")
    assert second["document_number"] == "INV-00002"
    fulfillment = client.post(f'/workspaces/sdc/estimates/{estimate["id"]}/create-fulfillment').json()
    assert fulfillment["already_exists"] and fulfillment["item"]["id"] == o["id"]
    assert len(client.get("/workspaces/sdc/orders").json()["items"]) == 1


def test_delete_preserves_orders_with_documents_and_blocks_corrupt_storage(client):
    o = order(client)
    native(client, "expenses", o["id"], amount="10")
    assert client.delete(f'/workspaces/sdc/orders/{o["id"]}').status_code == 409
    p = client.data_dir / "business_workspaces" / "sdc" / "purchase_orders.json"
    p.write_text("not json")
    assert client.get(f'/sdc/order-tickets/{o["id"]}').status_code == 500
    assert client.delete(f'/workspaces/sdc/orders/{o["id"]}').status_code == 500
    assert p.read_text() == "not json"


def test_moses_brief_reads_saved_evidence_and_never_treats_missing_as_zero(client):
    o = order(client)
    native(client, "estimates_invoices", o["id"], document_type="Estimate", amount="100")
    before = {str(p.relative_to(client.data_dir)): p.read_bytes() for p in client.data_dir.rglob("*") if p.is_file()}
    brief = client.get(f'/sdc/order-tickets/{o["id"]}/brief').json()
    assert brief["read_only"] is True
    assert brief["document_counts"]["estimate"] == 1 and brief["document_counts"]["invoice"] == 0
    assert any("Unverified order breakdown" in item for item in brief["review_items"])
    after = {str(p.relative_to(client.data_dir)): p.read_bytes() for p in client.data_dir.rglob("*") if p.is_file()}
    assert before == after


def test_upload_rejects_unknown_order_unsupported_file_and_large_file(client):
    o = order(client)
    assert client.post("/sdc/order-tickets/missing/documents", data={"document_type": "receipt", "notes": "test"}).status_code == 404
    for filename, data in (("bad.exe", b"bad"), ("huge.pdf", b"a" * (12 * 1024 * 1024 + 1))):
        response = client.post(f'/sdc/order-tickets/{o["id"]}/documents', data={"document_type": "receipt"}, files={"file": (filename, data)})
        assert response.status_code == 400
    assert not (client.data_dir / "document_vault" / "sdc" / "records.json").exists()


def test_pds_vault_upload_behavior_unchanged_and_rejects_sdc_order_link(client):
    response = client.post("/document-vault/pds", headers={"x-workspace": "pds"}, data={"document_type": "receipt", "notes": "PDS test"})
    assert response.status_code == 200, response.text
    assert "source_order_id" not in response.json()["item"]
    response = client.post("/document-vault/pds", headers={"x-workspace": "pds"}, data={"document_type": "receipt", "notes": "test", "source_order_id": "sdc-id"})
    assert response.status_code == 422
