"""HTTP boundaries for reversible Doorks retirement and continued PDS/SDC use."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import base64
import hashlib
import hmac
import importlib.util
import json
from pathlib import Path
import shutil
import sys
import time
from types import SimpleNamespace

from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
import pytest
from starlette.middleware.sessions import SessionMiddleware
from itsdangerous import TimestampSigner

from app.routers import platforms, workspaces, document_vault, accounting_ledger
from app.routers import doorks_assistant, doorks_storefront
from app.routers.doorks_portals import stripe_webhook
from app.services import moses_estimate_acceptance as acceptance
from app.services.workspace_retirement import retirement_response


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def snapshot(root):
    return {str(path.relative_to(root)): path.read_bytes()
            for path in root.rglob("*") if path.is_file()}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("SDC_PLATFORM_PIN", "6037")
    app = FastAPI()
    app.state.data_dir = str(tmp_path)
    app.state.project_root = str(Path(__file__).resolve().parents[1])
    write(tmp_path / "business_workspaces/doorks/orders.json", [{"id": "old-secret"}])
    write(tmp_path / "business_workspaces/sdc/orders.json", [{"id": "sdc-order", "order_id": "SDC-101"}])
    write(tmp_path / "document_vault/doorks/records.json", [{"id": "old-document"}])

    @app.middleware("http")
    async def auth_and_retirement(request: Request, call_next):
        role = request.headers.get("x-test-role", "office_admin")
        request.state.auth_user = None if role == "anonymous" else {"id": "u1", "name": "Test staff", "role": role}
        request.state.auth_role = None if role == "anonymous" else role
        blocked = retirement_response(request)
        return blocked if blocked is not None else await call_next(request)

    app.add_middleware(SessionMiddleware, secret_key="isolated-retirement-test")
    for router in (platforms.router, workspaces.router, document_vault.router,
                   accounting_ledger.router, doorks_assistant.router, doorks_storefront.router):
        app.include_router(router)
    app.add_api_route("/doorks-portals/stripe/webhook", stripe_webhook, methods=["POST"], include_in_schema=False)

    @app.get("/__session__")
    def set_session(request: Request, platform: str = "pds"):
        request.session.clear()
        request.session.update(active_platform=platform, user_id="u1", accounting_pin_user="u1")
        return {"ok": True}

    @app.get("/__context__")
    def context(request: Request):
        return {"platform": request.session.get("active_platform"),
                "role": request.state.auth_role, "session": dict(request.session)}

    @app.post("/__write__")
    def mutation(request: Request):
        write(tmp_path / "request_was_applied.json", {"platform": request.session.get("active_platform")})
        return {"saved": True}

    @app.api_route("/future/{platform}/records", methods=["GET", "POST"])
    def future(platform: str):
        return {"platform": platform}

    @app.get("/static/{name}")
    def static_name(name: str):
        return {"asset": name}

    with TestClient(app) as value:
        value.root = tmp_path
        yield value


def test_selector_lists_only_active_workspaces_and_rejects_old_choice(client):
    assert client.get("/platforms/current").json()["available"] == ["pds", "sdc"]
    result = client.post("/platforms/switch", json={"platform": "Doorks", "pin": "0404"})
    assert result.status_code == 410
    assert client.get("/platforms/current").json()["platform"] == "pds"


def test_sdc_requires_admin_role_without_an_extra_pin(client):
    assert client.post("/platforms/switch", headers={"x-test-role": "office"},
                       json={"platform": "sdc", "pin": "6037"}).status_code == 403
    assert client.post("/platforms/switch", json={"platform": "sdc"}).status_code == 200
    assert client.get("/platforms/current").json()["platform"] == "sdc"
    assert client.get("/workspaces/sdc/orders").json()["items"][0]["id"] == "sdc-order"
    assert client.get("/document-vault/pds").status_code == 403


def test_staff_permissions_stay_pds_only(client):
    result = client.get("/platforms/current", headers={"x-test-role": "tech"}).json()
    assert result["available"] == ["pds"] and result["can_switch"] is False
    assert client.get("/workspaces/sdc/orders", headers={"x-test-role": "tech"}).status_code == 403
    assert client.get("/platforms/current", headers={"x-test-role": "anonymous"}).status_code == 401


def test_stale_selection_resets_without_changing_role_or_business_files(client):
    before = snapshot(client.root)
    client.get("/__session__", params={"platform": "doorks"})
    result = client.get("/__context__").json()
    assert result["platform"] == "pds" and result["role"] == "office_admin"
    assert "accounting_pin_user" not in result["session"]
    assert result["session"]["user_id"] == "u1"
    current = client.get("/platforms/current").json()
    assert current["retired_workspace"] == "doorks" and "retired" in current["notice"]
    assert "notice" not in client.get("/platforms/current").json()
    assert snapshot(client.root) == before


def test_stale_writes_are_blocked_until_client_refreshes_workspace(client):
    before = snapshot(client.root)
    client.get("/__session__", params={"platform": "doorks"})
    for _ in range(2):
        response = client.post("/__write__", json={})
        assert response.status_code == 409 and response.json()["reload_required"] is True
        assert client.get("/__context__").json()["platform"] == "pds"
    assert snapshot(client.root) == before
    assert client.get("/platforms/current").json()["platform"] == "pds"
    assert client.post("/__write__", json={}).json()["saved"] is True
    assert json.loads((client.root / "request_was_applied.json").read_text())["platform"] == "pds"


def test_valid_explicit_switch_clears_stale_barrier(client):
    client.get("/__session__", params={"platform": "doorks"})
    assert client.post("/platforms/switch", json={"platform": "sdc", "pin": "6037"}).status_code == 200
    assert client.post("/__write__", json={}).status_code == 200
    assert json.loads((client.root / "request_was_applied.json").read_text())["platform"] == "sdc"


@pytest.mark.parametrize("path", [
    "/workspaces/doorks/work_orders", "/workspaces/doorks/jobs/j1/records",
    "/workspaces/%64oorks/orders", "/doorks-portals/access", "/doorks-portals/accounts/checkout",
    "/doorks-accounting/receipts", "/doorks-workflow/overview", "/doorks-operations/timecards",
    "/document-vault/doorks", "/accounting-ledger/doorks/summary",
    "/ai-data-import/doorks/vendors/approve", "/workspace-ai/doorks/work_orders/extract",
    "/doorks-assistant/doorks/actions/pending", "/pds-purchase-orders/receiving/doorks",
    "/pds-purchase-orders/manage/doorks/po1", "/pds-purchase-orders/ai-po/doorks",
    "/moses/part-image", "/moses/part-image/aabb.jpg",
    "/static/doorks_home.html", "/static/doorks_portal.html", "/static/doorks_request_service.html",
    "/static/doorks_workflow_review.html", "/static/%64oorks_portal.html",
    "/future/doorks/records",
])
def test_retired_paths_cannot_read_or_write_any_workspace(client, path):
    client.get("/__session__", params={"platform": "sdc"})
    before = snapshot(client.root)
    for method in ("GET", "POST", "PATCH", "DELETE"):
        response = client.request(method, path, json={"data": {"notes": "should never be saved"}})
        assert response.status_code == 410, (method, path, response.text)
    assert client.get("/__context__").json()["platform"] == "sdc"
    assert snapshot(client.root) == before


def test_shared_moses_software_and_assets_remain_available(client):
    for platform in ("pds", "sdc"):
        client.get("/__session__", params={"platform": platform})
        result = client.get("/doorks-assistant/permissions")
        assert result.status_code == 200 and result.json()["workspace"] == platform
        assert client.get("/future/" + platform + "/records").status_code == 200
    assert client.get("/api/software/packages").status_code == 200
    assert client.get("/static/doorks_shared_ticket.js").status_code == 200


def test_generic_moses_approval_cannot_replay_archived_doorks_proposal(client, monkeypatch):
    monkeypatch.setenv("DOORKS_SDC_MOSES_ACTIONS_ENABLED", "true")
    monkeypatch.setenv("DOORKS_MOSES_WORK_ORDER_ACTIONS_ENABLED", "true")
    retired = client.root / "business_workspaces/doorks"
    identifier = "c" * 32
    write(retired / "moses_action_proposals.json", [{"id": identifier, "kind": "draft_purchase_order", "state": "pending", "record_id": "legacy-vendor"}])
    client.get("/__session__", params={"platform": "sdc"})
    before = snapshot(retired)
    assert client.get("/doorks-assistant/butler/actions/purchase_order/" + identifier + "/receipt").status_code == 404
    assert client.post("/doorks-assistant/butler/actions/purchase_order/" + identifier + "/decide",
                       json={"approve": True}).status_code == 404
    assert client.post("/doorks-assistant/sdc/actions/" + identifier + "/decide",
                       json={"approve": True}).status_code == 404
    assert snapshot(retired) == before
    assert not (client.root / "business_workspaces/sdc/purchase_orders.json").exists()


def test_generic_action_does_not_accept_a_workspace_in_action_details(client):
    client.get("/__session__", params={"platform": "sdc"})
    before = snapshot(client.root)
    response = client.post("/doorks-assistant/butler/actions/prepare", json={
        "kind": "purchase_order", "record_id": "legacy-vendor",
        "details": {"platform": "doorks", "description": "Part", "quantity": 1, "unit_cost": 20}})
    assert response.status_code == 422
    assert snapshot(client.root) == before


def test_chat_cannot_resume_a_retired_action_context(client):
    client.get("/__session__", params={"platform": "sdc"})
    before = snapshot(client.root)
    response = client.post("/doorks-assistant/chat", json={"message": "What happened to that action?",
        "action_context": {"kind": "purchase_order", "proposal_id": "c" * 32, "workspace": "doorks"}})
    assert response.status_code == 200
    result = response.json()
    assert result["read_only"] is True and result["action_verified"] is False
    assert "retired Doorks workspace" in result["answer"]
    assert snapshot(client.root) == before


def test_retired_estimate_links_stop_but_sdc_acceptance_still_works(client):
    expires = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    tokens = {"doorks": "a" * 40, "sdc": "b" * 40}
    for platform, token in tokens.items():
        row = {"id": platform + "-est", "document_type": "estimate", "document_number": platform + "-100",
               "status": "Sent", "amount": "125.00", "customer": "Test customer",
               "line_items": [{"description": "Install a replacement pivot.", "quantity": 1, "rate": 125, "taxable": False}]}
        base = client.root / "business_workspaces" / platform
        write(base / "estimates_invoices.json", [row])
        write(base / "estimate_acceptance_links.json", [{"id": platform + "-link", "record_id": row["id"],
              "platform": platform, "token_hash": hashlib.sha256(token.encode()).hexdigest(), "state": "active",
              "expires_at": expires, "document_fingerprint": acceptance._fingerprint(row),
              "document_number": row["document_number"], "total": "125.00"}])
    retired = client.root / "business_workspaces/doorks"
    old = snapshot(retired)
    for method in ("GET", "POST"):
        response = client.request(method, "/doorks-assistant/public/estimates/accept/" + tokens["doorks"],
                                  headers={"x-test-role": "anonymous"}, json={"signer_name": "Test signer"})
        assert response.status_code == 404
    assert snapshot(retired) == old
    response = client.get("/doorks-assistant/public/estimates/accept/" + tokens["sdc"], headers={"x-test-role": "anonymous"})
    assert response.status_code == 200 and response.json()["business"] == "Saddleback Design Co."
    response = client.post("/doorks-assistant/public/estimates/accept/" + tokens["sdc"],
                           headers={"x-test-role": "anonymous"}, json={"signer_name": "Test signer"})
    assert response.status_code == 200 and response.json()["accepted"] is True
    assert snapshot(retired) == old


def test_only_verified_legacy_payment_callback_is_retained(client, monkeypatch):
    secret = "whsec_retirement_fixture_only"
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", secret)
    assert client.post("/doorks-portals/stripe/webhook", json={}).status_code == 400
    assert client.get("/doorks-portals/stripe/webhook").status_code == 410
    base = client.root / "business_workspaces/doorks"
    write(base / "estimates_invoices.json", [{"id": "invoice-1", "customer_id": "customer-1", "document_type": "Invoice", "amount": 125, "paid": 0}])
    write(base / "portal_access.json", {"invites": [], "submissions": [], "stripe_events": [],
          "checkout_sessions": [{"id": "cs_fixture", "invoice_id": "invoice-1", "customer_id": "customer-1", "amount_cents": 12500, "status": "created"}]})
    event = {"id": "evt_fixture", "type": "checkout.session.completed", "data": {"object": {
        "id": "cs_fixture", "payment_status": "paid", "amount_total": 12500, "currency": "usd", "payment_intent": "pi_fixture"}}}
    body = json.dumps(event).encode()
    stamp = str(int(time.time()))
    signature = hmac.new(secret.encode(), stamp.encode() + b"." + body, hashlib.sha256).hexdigest()
    headers = {"stripe-signature": "t=" + stamp + ",v1=" + signature, "content-type": "application/json", "x-test-role": "anonymous"}
    response = client.post("/doorks-portals/stripe/webhook", content=body, headers=headers)
    assert response.status_code == 200 and response.json()["received"] is True
    assert json.loads((base / "estimates_invoices.json").read_text())[0]["paid"] == 125
    assert client.post("/doorks-portals/stripe/webhook", content=body, headers=headers).json()["duplicate"] is True
    assert json.loads((base / "estimates_invoices.json").read_text())[0]["paid"] == 125


def test_direct_workspace_guard_cannot_reopen_retired_store(tmp_path):
    request = SimpleNamespace(state=SimpleNamespace(auth_user={"id": "u1"}, auth_role="office_admin"),
                              session={"active_platform": "doorks"}, app=SimpleNamespace(state=SimpleNamespace(data_dir=str(tmp_path))))
    with pytest.raises(HTTPException) as err:
        workspaces.guard(request, "doorks", "work_orders")
    assert getattr(err.value, "status_code", None) == 410
    assert not list(tmp_path.iterdir())


def test_actual_main_integrates_retirement_before_dispatch(tmp_path, monkeypatch):
    """Exercise installed middleware/order, not only the isolated route harness."""
    root = Path(__file__).resolve().parents[1]
    local_main = tmp_path / "main.py"
    shutil.copyfile(root / "main.py", local_main)
    (tmp_path / "static").symlink_to(root / "static", target_is_directory=True)
    (tmp_path / "templates").symlink_to(root / "templates", target_is_directory=True)
    monkeypatch.setenv("DOORKS_DATA_DIR", str(tmp_path / "runtime"))
    monkeypatch.setenv("DOORKS_SESSION_SECRET", "actual-main-retirement-test")
    monkeypatch.setenv("SDC_PLATFORM_PIN", "6037")
    spec = importlib.util.spec_from_file_location("_retirement_main_test_603", local_main)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    store=module.app.state.users_store
    for name in ("qa-backup","qa-admin"):
        account=store.create_user(username=name,name=name,email="",role="office_admin",password="retirement-test-only",pin="4321")
    @module.app.get("/fixture/legacy-selection")
    def legacy_selection(request:Request):
        request.session["active_platform"]="doorks"
        return {"ok":True}
    routes = {getattr(route, "path", "") for route in module.app.routes}
    assert "/doorks-portals/stripe/webhook" in routes
    assert not any(path.startswith(("/doorks-accounting/", "/doorks-workflow/", "/doorks-operations/")) for path in routes)
    assert not any(path.startswith("/doorks-portals/") and path != "/doorks-portals/stripe/webhook" for path in routes)
    assert not any(path.startswith("/workspaces/doorks/jobs/") for path in routes)
    with TestClient(module.app) as actual:
        assert actual.post("/auth/login",json={"username":"qa-admin","password":"retirement-test-only"}).status_code==200
        assert actual.post("/auth/login-pin",json={"pin":"4321"}).status_code==200
        assert actual.get("/fixture/legacy-selection").status_code==200
        result = actual.post("/doorks-assistant/chat", json={"message": "Save a change"})
        assert result.status_code == 409 and result.json()["reload_required"] is True
        assert actual.get("/platforms/current").json()["available"] == ["pds", "sdc"]
        assert actual.get("/workspaces/doorks/customers").status_code == 410
        assert actual.get("/static/doorks_home.html").status_code == 410
        assert actual.get("/doorks-assistant/permissions").json()["workspace"] == "pds"
        assert actual.post("/platforms/switch", json={"platform": "sdc"}).status_code == 200
        assert actual.get("/workspaces/sdc/orders").status_code == 200
        assert actual.get("/doorks-assistant/permissions").json()["workspace"] == "sdc"
        assert actual.get("/accounting-ledger/sdc/summary").status_code == 200
        assert actual.get("/sdc/accounting/spending", params={"period": "all"}).status_code == 200
        assert actual.get("/accounting/access").status_code == 403
        # The real authentication middleware reloads current roles; an old SDC
        # session cannot retain private access after a user's role is changed.
        store.update_user(account["id"],role="office")
        assert actual.get("/workspaces/sdc/purchase_orders").status_code == 403
        assert actual.get("/document-vault/sdc").status_code == 403
        assert actual.get("/pds-purchase-orders/receiving/sdc").status_code == 403
        assert actual.get("/saddleback").status_code == 403
        assert actual.get("/sdc/accounting/spending").status_code == 403
        assert actual.post("/doorks-assistant/chat", json={"message": "Show SDC orders"}).status_code == 403
        assert actual.get("/platforms/current").json()["platform"] == "pds"
