"""Field work retains quantities and upload confirmations, without office costs."""
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.routers import accounting, accounting_ledger, data, pds_catalog_import, pds_office_reports, pds_van_stock, receipts
from test_moses_546_fleet_permissions_audit import Employees, Users


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setenv("DOORKS_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(data, "_parts_path", lambda request: tmp_path / "parts_catalog.json")
    app = FastAPI()
    app.state.data_dir = app.state.project_root = tmp_path
    app.state.employees_store = Employees()
    app.state.users_store = Users()

    @app.middleware("http")
    async def authenticate(request, call_next):
        role = request.headers.get("role", "office_admin")
        request.scope["session"] = {"active_platform": "pds", "accounting_pin_user": "user1",
                                    "pds_office_report_user": "user1"}
        request.state.auth_role = role
        request.state.auth_user = {"id": "user1", "name": "Test Tech",
                                   "role": request.headers.get("account", role)}
        return await call_next(request)

    for module in (accounting, accounting_ledger, pds_catalog_import, pds_office_reports, pds_van_stock, receipts):
        app.include_router(module.router)
    with TestClient(app) as client:
        yield client


@pytest.mark.parametrize("role", ["tech", "lead", "hybrid"])
def test_field_fleet_operations_do_not_disclose_costs(api, tmp_path, role):
    catalog = {"items": [dict(id="part1", part_number="C22", description="Closer $123.45",
                              supplier="Private Vendor", supplier_rate="123.45",
                              product_url="https://example.test/?cost=123.45",
                              image_url="/moses/part-image/pds/sample.webp")]}
    (tmp_path / "parts_catalog.json").write_text(json.dumps(catalog))
    root = "/pds-van-stock"
    api.put(root + "/template", json={"part_id": "part1", "minimum": 1, "target": 3}).raise_for_status()
    api.post(root + "/vans", json={"employee_id": "van1"}).raise_for_status()
    api.put(root + "/vans/van1/vehicle", json={"make": "Ford", "notes": "Tires $123.45",
                                             "insurance_policy": "private-policy"}).raise_for_status()
    api.post(root + "/movements", json={"employee_id": "van1", "part_id": "part1", "quantity": 3,
                                        "movement": "count", "reason": "Restock $123.45",
                                        "request_id": "office-count-01"}).raise_for_status()
    path = tmp_path / "pds_van_stock.json"
    stock = json.loads(path.read_text())
    stock["template"]["part1"]["cost"] = 123.45
    stock["events"][0]["total"] = 123.45
    path.write_text(json.dumps(stock))

    field = {"role": role}
    service = dict(kind="service", date="2026-12-16", provider="Garage",
                   notes="Oil change $123.45", request_id="new-service")
    for retry in (False, True):
        saved = api.post(root + "/vans/van1/service-events", headers=field, json=service)
        saved.raise_for_status()
        assert saved.json()["event"]["notes"] == "Oil change"
        assert saved.json().get("reused", False) == retry
        assert "123.45" not in saved.text
    for suffix in ("", "/events", "/history", "/movements.csv?period=all"):
        response = api.get(root + suffix, headers=field)
        response.raise_for_status()
        assert all(secret not in response.text for secret in
                   ("123.45", "Private Vendor", "product_url", "private-policy"))
        if suffix.endswith("period=all"):
            assert "C22" in response.text and "Restock" in response.text
    view = api.get(root, headers=field).json()
    assert view["catalog"][0]["image_url"] == catalog["items"][0]["image_url"]
    assert view["catalog"][0]["description"] == "Closer"
    van = view["vans"][0]
    assert van["can_edit"] and van["items"][0]["quantity"] == 3
    assert van["vehicle"]["notes"] == "Tires" and van["service_events"][0]["notes"] == "Oil change"
    for office in ("office", "office_admin"):
        original = api.get(root, headers={"role": office}).json()
        assert original["catalog"][0]["supplier"] == "Private Vendor"
        assert original["vans"][0]["service_events"][0]["notes"] == service["notes"]


@pytest.mark.parametrize("role", ["tech", "lead", "hybrid"])
def test_own_receipt_can_be_filed_and_retried_without_exposing_accounting_details(api, role):
    field = {"role": role, "X-Receipt-Request": str(uuid4())}
    form = dict(date="2026-12-16", document_type="Receipt", vendor="Supply", employee="Other",
                amount="123.45", notes="Price $123.45", card_last4="4321",
                expense_lines=json.dumps([{"description": "Part", "amount": 123.45}]))
    pdf = b"%PDF-1.4\n123.45"
    files = {"file": ("part.pdf", pdf, "application/pdf")}
    for _ in range(2):
        response = api.post("/receipts", headers=field, data=form, files=files)
        response.raise_for_status()
        item = response.json()["item"]
        assert item["employee"] == "Test Tech" and item["uploaded_by_id"] == "user1"
        assert not ({"amount", "expense_lines", "notes", "stored_file", "card_last4"} & item.keys())
        assert "123.45" not in response.text
    assert api.get("/receipts", headers=field).json()["items"] == [item]
    url = f"/receipts/{item['id']}/file"
    for path in (url, url + "?inline=1", "/receipts/export.csv", "/receipts/expense-lines.csv"):
        assert api.get(path, headers=field).status_code == 403
    assert api.post("/receipts/extract?kind=supplier_bill", headers=field, files=files).status_code == 403
    office = api.get("/receipts").json()["items"]
    assert len(office) == 1 and office[0]["amount"] == office[0]["expense_lines"][0]["amount"] == 123.45
    assert api.get(url).content == pdf


@pytest.mark.parametrize("headers", [{"role": "tech"}, {"role": "lead"}, {"role": "hybrid"},
                                     {"role": "office_admin", "account": "tech"}])
def test_saved_pin_does_not_override_field_account(api, headers):
    for path in ("/pds-office-reports/access", "/pds-office-reports/sales-tax",
                 "/accounting/statements", "/accounting-ledger/pds/bills",
                 "/pds-van-stock/reconciliation", "/receipts/export.csv", "/pds/import/batches"):
        assert api.get(path, headers=headers).status_code == 403, path


def test_personal_activity_excludes_prices_in_legacy_labels(api):
    api.app.state.calendar_store = SimpleNamespace(list_jobs=lambda: [
        dict(created_by="user1", created_at="2026-12-09T12:00:00Z", customer="Site $123.45",
             job_number="1226-01", total=123.45)])
    response = api.get("/pds-office-reports/my-activity?month=2026-12", headers={"role": "tech"})
    response.raise_for_status()
    assert response.json()["jobs"] == 1
    assert response.json()["items"] == [
        {"kind": "Job entered", "date": "2026-12-09", "job_number": "1226-01", "customer": "Site"}]


def test_receipt_scan_returns_own_total_without_item_costs(api, monkeypatch):
    import httpx

    extraction = {"document_type": "Receipt", "amount": "78.50",
                  "expense_lines": [{"amount": 75.50, "description": "Closer"}]}

    async def scan_stub(*args, **kwargs):
        return httpx.Response(200, request=httpx.Request("POST", "https://example.test/"),
                              json={"output": [{"content": [{"type": "output_text",
                                                             "text": json.dumps(extraction)}]}]})

    monkeypatch.setenv("OPENAI_API_KEY", "offline-test")
    monkeypatch.setattr(httpx.AsyncClient, "post", scan_stub)
    files = {"file": ("receipt.pdf", b"%PDF-1.4", "application/pdf")}
    fields = api.post("/receipts/extract", headers={"role": "tech"}, files=files).json()["fields"]
    assert fields["amount"] == "78.50" and "expense_lines" not in fields
    office = api.post("/receipts/extract", files=files).json()["fields"]
    assert office["expense_lines"][0]["amount"] == 75.50
