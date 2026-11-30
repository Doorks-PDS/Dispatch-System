"""Real HTTP authorization checks for SDC access without a second PIN."""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from starlette.middleware.sessions import SessionMiddleware

from app.routers import (
    accounting, accounting_ledger, document_vault, doorks_assistant,
    pds_purchase_orders, platforms, saddleback, sdc_order_documents, workspaces,
)
from app.services.workspace_retirement import retirement_response


def write(root, relative, value):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def snapshot(root):
    return {str(path.relative_to(root)): path.read_bytes()
            for path in root.rglob("*") if path.is_file()}


class LegacyStore:
    def __init__(self):
        self.rows = {"orders": [{"id": "legacy-order", "ref": "OLD-1", "customer": "Historical customer"}],
                     "expenses": [{"id": "legacy-expense", "category": "Materials", "amount": 22}],
                     "purchases": [{"id": "legacy-purchase", "item": "Hinges", "amount": 18}]}

    def get_all(self):
        return copy.deepcopy(self.rows)

    def replace_all(self, rows):
        self.rows = copy.deepcopy(rows)
        return self.get_all()


@pytest.fixture
def client(tmp_path, monkeypatch):
    # An obsolete deployment setting must not continue requiring an SDC PIN.
    monkeypatch.setenv("SDC_PLATFORM_PIN", "obsolete-pin")
    monkeypatch.setenv("DOORKS_ACCOUNTING_PIN", "6041")
    app = FastAPI()
    app.state.data_dir = str(tmp_path)
    app.state.project_root = str(Path(__file__).resolve().parents[1])
    app.state.saddleback_store = LegacyStore()

    def require_key(key=None, request=None):
        if request is None or not getattr(request.state, "auth_user", None):
            raise HTTPException(401, "Login required")
        return request.state.auth_role

    app.state.require_key = require_key
    write(tmp_path, "business_workspaces/sdc/orders.json", [{"id": "sdc-order", "ref": "SDC-101", "customer": "SDC customer"}])
    write(tmp_path, "business_workspaces/sdc/purchase_orders.json", [{"id": "sdc-po", "quantity": 2, "vendor": "SDC supplier"}])
    write(tmp_path, "pds_purchase_orders/records.json", [{"id": "pds-po", "quantity": 1, "vendor": "PDS supplier"}])
    for platform in ("sdc", "pds"):
        write(tmp_path, f"document_vault/{platform}/records.json", [{"id": platform + "-doc", "document_type": "estimate", "library_scope": "business"}])

    @app.middleware("http")
    async def authenticate(request: Request, call_next):
        role = request.headers.get("x-test-role", "office_admin")
        request.state.auth_user = None if role == "anonymous" else {"id": "u1", "name": "Test staff", "role": role}
        request.state.auth_role = None if role == "anonymous" else role
        blocked = retirement_response(request)
        return blocked if blocked is not None else await call_next(request)

    app.add_middleware(SessionMiddleware, secret_key="isolated-sdc-604-test")
    for module in (platforms, workspaces, document_vault, accounting, accounting_ledger,
                   pds_purchase_orders, doorks_assistant, sdc_order_documents, saddleback):
        app.include_router(module.router)

    @app.get("/__session__")
    def set_session(request: Request, platform: str = "pds"):
        request.session.clear()
        request.session.update(active_platform=platform, user_id="u1")
        return dict(request.session)

    @app.get("/__context__")
    def context(request: Request):
        return dict(request.session)

    with TestClient(app) as value:
        value.root = tmp_path
        value.legacy = app.state.saddleback_store
        yield value


def test_admin_enters_sdc_and_uses_business_accounting_without_pin(client):
    before = snapshot(client.root)
    response = client.post("/platforms/switch", json={"platform": "sdc"})
    assert response.status_code == 200, response.text
    assert response.json()["platform"] == "sdc"
    assert "accounting_pin_user" not in client.get("/__context__").json()
    assert client.get("/platforms/current").json()["available"] == ["pds", "sdc"]
    for path in ("/workspaces/sdc/orders", "/workspaces/sdc/purchase_orders", "/document-vault/sdc",
                 "/accounting-ledger/sdc/summary", "/pds-purchase-orders/receiving/sdc",
                 "/sdc/order-tickets/sdc-order/brief", "/saddleback"):
        response = client.get(path)
        assert response.status_code == 200, (path, response.text)
    assert snapshot(client.root) == before


def test_legacy_client_pin_is_ignored_without_granting_other_privileges(client):
    assert client.post("/platforms/switch", json={"platform": "sdc", "pin": "not-the-obsolete-pin"}).status_code == 200
    assert client.get("/accounting/access").status_code == 403
    assert client.post("/platforms/switch", json={"platform": "pds"}).status_code == 200
    assert client.get("/accounting/access").json()["unlocked"] is False
    assert client.get("/accounting/receiving").status_code == 403
    assert "accounting_pin_user" not in client.get("/__context__").json()


@pytest.mark.parametrize("role", ["office", "lead", "tech", "technician", "admin", "anonymous"])
def test_only_logged_in_office_admin_can_select_sdc(client, role):
    client.get("/__session__")
    before = snapshot(client.root)
    response = client.post("/platforms/switch", headers={"x-test-role": role},
                           json={"platform": "sdc", "pin": "obsolete-pin"})
    assert response.status_code == 403
    assert client.get("/__context__").json()["active_platform"] == "pds"
    assert snapshot(client.root) == before


@pytest.mark.parametrize("role", ["office", "lead", "tech", "technician", "admin", "anonymous"])
def test_stale_sdc_session_cannot_keep_read_or_write_access_after_role_change(client, role):
    client.get("/__session__", params={"platform": "sdc"})
    headers = {"x-test-role": role}
    expected = 401 if role == "anonymous" else 403
    before = snapshot(client.root)
    original = client.legacy.get_all()
    for path in ("/workspaces/sdc/orders", "/workspaces/sdc/purchase_orders", "/document-vault/sdc",
                 "/document-vault/sdc/sdc-doc/file", "/accounting-ledger/sdc/summary",
                 "/pds-purchase-orders/receiving/sdc", "/sdc/order-tickets/sdc-order/brief",
                 "/doorks-assistant/permissions", "/saddleback", "/saddleback/migration-preview"):
        response = client.get(path, headers=headers)
        assert response.status_code == expected, (role, path, response.text)
    writes = [
        ("POST", "/workspaces/sdc/purchase_orders", {"json": {"data": {"vendor": "Denied vendor"}}}),
        ("POST", "/document-vault/sdc", {"data": {"document_type": "receipt", "notes": "Denied receipt"}}),
        ("POST", "/pds-purchase-orders/receiving/sdc/sdc-po", {"json": {"quantity": 1}}),
        ("DELETE", "/pds-purchase-orders/manage/sdc/sdc-po", {}),
        ("POST", "/pds-purchase-orders/ai-po/sdc", {"data": {"email_text": "Draft a purchase order"}}),
        ("POST", "/doorks-assistant/chat", {"json": {"message": "Show SDC orders"}}),
        ("PUT", "/saddleback", {"json": {"orders": []}}),
        ("POST", "/saddleback/migrate-to-sdc", {}),
    ]
    for method, path, kwargs in writes:
        response = client.request(method, path, headers=headers, **kwargs)
        assert response.status_code == expected, (role, method, path, response.text)
    assert snapshot(client.root) == before
    assert client.legacy.get_all() == original


def test_current_reconciles_stale_non_admin_selection_to_pds(client):
    client.get("/__session__", params={"platform": "sdc"})
    response = client.get("/platforms/current", headers={"x-test-role": "office"})
    assert response.json() == {"platform": "pds", "can_switch": False, "available": ["pds"]}
    assert "accounting_pin_user" not in client.get("/__context__").json()


def test_workspace_selection_does_not_unlock_pds_accounting(client):
    for platform in ("sdc", "pds"):
        assert client.post("/platforms/switch", json={"platform": platform}).status_code == 200
    assert client.get("/accounting/access").json()["unlocked"] is False
    assert client.get("/accounting/receiving").status_code == 403
    assert client.get("/accounting-ledger/pds/summary").status_code == 403
    assert client.post("/accounting/unlock", json={"pin": "wrong"}).status_code == 403
    assert client.post("/accounting/unlock", json={"pin": "6041"}).status_code == 200
    assert client.get("/accounting/receiving").status_code == 200
    assert client.get("/accounting-ledger/pds/summary").status_code == 200
    assert client.post("/accounting/lock").status_code == 200
    assert client.get("/accounting-ledger/pds/summary").status_code == 403


@pytest.mark.parametrize("role", ["office", "lead", "tech"])
def test_pds_purchase_order_and_business_document_permissions_are_unchanged(client, role):
    client.get("/__session__")
    headers = {"x-test-role": role}
    assert client.get("/pds-purchase-orders", headers=headers).status_code == 200
    result = client.get("/document-vault/pds", params={"library_scope": "business"}, headers=headers)
    assert result.status_code == 200
    assert [row["id"] for row in result.json()["items"]] == ["pds-doc"]


def test_destination_guards_prevent_cross_workspace_reads_and_mutations(client):
    before = snapshot(client.root)
    client.get("/__session__", params={"platform": "pds"})
    for path in ("/workspaces/sdc/orders", "/workspaces/sdc/purchase_orders", "/document-vault/sdc",
                 "/accounting-ledger/sdc/summary", "/pds-purchase-orders/receiving/sdc", "/saddleback"):
        assert client.get(path).status_code == 403, path
    assert client.post("/document-vault/sdc", data={"document_type": "receipt", "notes": "Wrong workspace"}).status_code == 403
    assert client.post("/saddleback/migrate-to-sdc").status_code == 403
    client.get("/__session__", params={"platform": "sdc"})
    for path in ("/pds-purchase-orders", "/pds-purchase-orders/receiving/pds", "/document-vault/pds", "/accounting-ledger/pds/summary"):
        assert client.get(path).status_code == 403, path
    assert client.post("/pds-purchase-orders", json={"data": {"vendor": "Wrong workspace"}}).status_code == 403
    assert client.post("/document-vault/pds", data={"document_type": "receipt", "notes": "Wrong workspace"}).status_code == 403
    assert snapshot(client.root) == before


def test_retired_doorks_is_not_reenabled_and_admin_can_move_to_sdc_without_pin(client):
    before = snapshot(client.root)
    assert client.post("/platforms/switch", json={"platform": "doorks"}).status_code == 410
    assert client.get("/workspaces/doorks/orders").status_code == 410
    client.get("/__session__", params={"platform": "doorks"})
    assert client.post("/platforms/switch", json={"platform": "sdc"}).status_code == 200
    assert client.get("/platforms/current").json()["platform"] == "sdc"
    assert snapshot(client.root) == before


def test_authorized_legacy_migration_still_works_and_preserves_original_records(client):
    client.post("/platforms/switch", json={"platform": "sdc"})
    original = client.legacy.get_all()
    preview = client.get("/saddleback/migration-preview")
    assert preview.status_code == 200, preview.text
    assert preview.json()["preview"]["orders"]["to_import"] == 1
    result = client.post("/saddleback/migrate-to-sdc")
    assert result.status_code == 200, result.text
    assert result.json()["imported"] == {"orders": 1, "expenses": 1, "purchases": 1}
    repeated = client.post("/saddleback/migrate-to-sdc")
    assert repeated.json()["imported"] == {"orders": 0, "expenses": 0, "purchases": 0}
    assert client.legacy.get_all() == original
    rows = client.get("/workspaces/sdc/orders").json()["items"]
    assert rows[0]["id"] == "sdc-order"
    assert rows[1]["legacy_saddleback_key"] == "orders:legacy-order"
