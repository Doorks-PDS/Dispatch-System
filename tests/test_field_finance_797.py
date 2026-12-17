"""Field research and job paperwork use read-only, unpriced records."""
import json
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from app.routers import data, moses, pds_field_scope, pds_supplier_quotes, pricing
from app.services.pds_roles import effective_role, scope_text

FIELD = ["hybrid", "tech", "lead"]


@pytest.fixture
def site(tmp_path, monkeypatch):
    import main
    monkeypatch.setattr(main, "DATA_DIR", tmp_path)
    monkeypatch.setenv("DOORKS_DATA_DIR", str(tmp_path))
    app = FastAPI()
    app.state.data_dir = app.state.project_root = tmp_path
    app.state.require_key = lambda _: "office_admin"  # a key cannot elevate a signed-in user
    app.state.pricing_store = SimpleNamespace(path=tmp_path/"prices", load=lambda: {"labor": 991, "tax": 7.7},
                                              versions=lambda: [{"revision": 7}])
    app.include_router(data.router)
    app.include_router(pds_field_scope.router)
    app.include_router(pds_supplier_quotes.router)
    app.include_router(pricing.router)
    app.get("/parts/list")(main.parts_list)
    app.post("/atlas/chat")(main.atlas_chat)
    app.include_router(moses.router)
    jobs = [{"id": "j", "customer": "Test & Co", "job_number": "1126-17"}]
    app.state.calendar_store = SimpleNamespace(get_job=lambda i: next((r for r in jobs if r["id"] == i), None),
                                               list_jobs=lambda: jobs)
    (tmp_path/"parts_list.csv").write_text("Item,Description,Preferred Vendor,Price,Cost\nC100,Closer $998,Distributor,998,991\n")
    part = dict(id="p", manufacturer="Example", part_number="C100", description="Closer · $998",
                notes="991", supplier_rate=991, price=998, core_charge=992, list_price_reference=995,
                supplier_quote_number="PRIVATE", price_source_url="https://example.test/PRIVATE", opening_quantity=0)
    (tmp_path/"parts_catalog.json").write_text(json.dumps({"items": [part]}))
    line = dict(description="Door closer • $998.00", qty=2, rate=998, cost=991)
    invoice = dict(type="invoice", number="I7", job_id="j", work="Replace closer\nSales tax 7.7%\nTotal $998",
                   items=[line, dict(description="Install", quantity="1 @ $998", rate=998)], filename="PRIVATE.pdf")
    docs = [invoice, dict(invoice, type="estimate", number="E1", job_id="", job_number="1126-17", customer="test & co"),
            dict(invoice, job_id="other", number="PRIVATE", job_number="1126-17"), dict(invoice, number="PRIVATE", platform="sdc"),
            dict(invoice, number="PRIVATE", customer="Unrelated"), dict(invoice, number="PRIVATE", status="Draft")]
    app.state.documents_store = SimpleNamespace(list_indexed_documents=lambda: docs)
    records = tmp_path/"document_vault"/"pds"/"records.json"
    records.parent.mkdir(parents=True)
    upload = dict(job_number="1126-17", document_number="PO9", document_type="purchase_order", library_scope="business",
                  extracted=dict(scope="Install hinge. Price $998", items=[line], subtotal=998), attachment="PRIVATE.pdf")
    records.write_text(json.dumps([upload, dict(upload, document_number="PRIVATE", library_scope="accounting")]))

    @app.middleware("http")
    async def assign(request, next_handler):
        role = request.headers.get("role")
        request.state.auth_user = {"id": "staff", "role": role} if role else None
        request.state.auth_role = request.headers.get("effective", effective_role(role))
        request.scope["session"] = {"active_platform": request.headers.get("platform", "pds")}
        return await next_handler(request)

    with TestClient(app) as client:
        yield client, jobs


@pytest.mark.parametrize("role", FIELD)
def test_job_scope_and_uploads(site, role):
    client, jobs = site
    client.headers["role"] = role
    path = "/documents/job-scope/j"
    response = client.get(path)
    assert response.status_code == 200 and "no-store" in response.headers["cache-control"]
    rows = response.json()["items"]
    assert [row["number"] for row in rows] == ["I7", "E1", "PO9"]
    assert rows[0]["scope"] == "Replace closer"
    assert rows[0]["items"] == [{"description": "Door closer", "quantity": "2"}, {"description": "Install", "quantity": None}]
    assert rows[2]["scope"] == "Install hinge."
    assert all(word not in response.text for word in ["PRIVATE", "998", "991", "7.7", "rate", "total", "tax", "pdf"])
    jobs.append(dict(jobs[0], id="other-job"))
    assert [d["number"] for d in client.get(path).json()["items"]] == ["I7"]
    assert client.get(path, headers={"platform": "sdc"}).status_code == 403
    assert client.get(path+"404").status_code == 404
    client.headers.pop("role")
    assert client.get(path).status_code == 401


@pytest.mark.parametrize("role", FIELD)
def test_search_and_no_price_management(site, role):
    client, _ = site
    client.headers["role"] = role
    for url in ("/parts/list", "/data/parts"):
        result = client.get(url, params={"q": "closer"})
        assert result.status_code == 200
        item, = result.json()["items"]
        assert item["Item"] == "C100" and item["Description"] == "Closer"
        assert not any(k in result.text.lower() for k in ("price", "quote", "cost", "rate", "charge", "private", "99"))
        assert client.get(url, params={"q": "998"}).json()["items"] == []
        assert "Price" not in client.get(url, headers={"effective": "office"}).json()["items"][0]
    assert client.get("/pricing").json() == {}
    assert client.get("/pds-supplier-quotes").status_code == 403
    assert client.post("/atlas/chat", json={"mode": "Office", "q": "find parts"}).status_code == 403
    for kind in ("estimate", "invoice", "purchase_order"):
        assert client.post("/moses/document-assist", json={"document_type": kind, "transcript": "closer"}).status_code == 403
        assert client.post("/moses/document-upload", data={"document_type": kind},
                           files={"file": ("source.pdf", b"fixture", "application/pdf")}).status_code == 403
    for verb, url in (("post", "/data/parts"), ("put", "/data/parts/p"), ("delete", "/data/parts/p")):
        assert client.request(verb, url, json={"price": 1}).status_code == 403


@pytest.mark.parametrize("role", ["office", "office_admin"])
def test_office_pricing_intact(site, role):
    client, _ = site
    client.headers["role"] = role
    assert client.get("/pricing").json()["labor"] == 991
    assert client.get("/data/parts").json()["items"][0]["supplier_rate"] == 991
    assert client.get("/parts/list").json()["items"][0]["Cost"] == "991"
    assert client.get("/pds-supplier-quotes").status_code == 200


def test_measurements_and_work_numbers_are_not_money():
    assert scope_text('Fit (2x) 36.00" doors\nJob 1226-21\nTrip #2 · 12/20') == 'Fit (2x) 36.00" doors\nJob 1226-21\nTrip #2 · 12/20'
    assert scope_text("Labor: 2 hours\nParts: 2x closers • COGS 995") == "Labor: 2 hours\nParts: 2x closers"
    assert scope_text('{"unit_price":998,"qty":2}') == ""
