"""Exercise real PDF, revision, approval and draft routes on isolated data."""
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.routers import document_approvals, documents, moses_drafts
from app.services.document_approvals_store import DocumentApprovalsStore
from app.services.documents_store import DocumentsStore


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setenv("DOORKS_DATA_DIR", str(tmp_path))
    app = FastAPI()
    app.state.data_dir = tmp_path
    app.state.documents_store = DocumentsStore(tmp_path)
    app.state.document_approvals_store = DocumentApprovalsStore(tmp_path)
    job = {"id": "job1", "job_number": "1226-11", "customer": "Sample Company"}
    attachments = []
    app.state.calendar_store = SimpleNamespace(
        get_job=lambda key: job if key == job["id"] else None, list_jobs=lambda: [job],
        attachments=attachments, attach_signoff=lambda key, filename: attachments.append((key, filename)),
    )

    def require_key(key, request):
        if key == "test-office":
            return "office_admin"
        if not request.state.auth_role:
            raise HTTPException(401, "Login required")
        return request.state.auth_role

    app.state.require_key = require_key

    @app.middleware("http")
    async def session(request, call_next):
        role = request.headers.get("role")
        request.scope["session"] = {"active_platform": request.headers.get("workspace", "pds")}
        request.state.auth_role = role
        request.state.auth_user = {"id": "user1", "role": request.headers.get("account", role)} if role else None
        return await call_next(request)

    for router in (documents.router, document_approvals.router, moses_drafts.router):
        app.include_router(router)
    with TestClient(app) as client:
        yield client


PAYLOAD = {
    "customer": "Sample Company", "work": "Repair entry door", "job_id": "job1",
    "job_number": "1226-11", "items": [{"description": "Part", "qty": 2, "rate": 184.28}],
}


@pytest.mark.parametrize("role", ["office", "office_admin"])
@pytest.mark.parametrize("kind", ["estimate", "invoice"])
def test_office_creates_changes_and_reads_both_pdf_revisions(api, role, kind):
    api.headers["role"] = role
    number = api.get("/documents/next-number/" + kind).json()["number"]
    saved = api.post("/documents/" + kind, json=PAYLOAD).json()["doc"]
    assert saved["number"] == number
    assert api.get("/documents", params={"job_id": "job1", "type": kind}).json()["items"][0]["items"] == PAYLOAD["items"]
    original = api.get(saved["download_url"])
    assert original.content.startswith(b"%PDF") and "no-store" in original.headers["cache-control"]
    assert api.get(saved["open_url"]).content == original.content
    filename = saved["filename"]
    assert api.put("/documents/" + filename, json={**PAYLOAD, "work": "Replace entry door"}).is_success
    revisions = "/documents/revisions/" + filename
    version = api.get(revisions).json()["items"][0]["id"]
    assert api.get(revisions + "/" + version).content == original.content
    assert api.get(saved["open_url"]).content != original.content
    if kind == "estimate":
        key = "estimate:" + number
        assert api.put("/document-approvals/" + key, json={"approved": True}).is_success
        assert api.get("/document-approvals").json()["approvals"]["items"][key]["approved"]
        assert api.get("/documents/estimate-tabs/job1").is_success
        assert api.get("/moses-drafts").is_success


@pytest.mark.parametrize("role,account", [
    ("tech", "tech"), ("lead", "lead"), ("hybrid", "hybrid"), ("lead", "hybrid"),
    ("office", "hybrid"), ("admin", "admin"), ("unknown", "unknown"),
])
def test_nonoffice_users_cannot_read_or_change_priced_documents(api, tmp_path, role, account):
    api.headers["role"] = "office"
    saved = [api.post("/documents/" + kind, json=PAYLOAD).json()["doc"] for kind in ("estimate", "invoice")]
    estimate = saved[0]["number"]
    approvals = "/document-approvals/estimate:" + estimate
    assert api.put(approvals, json={"approved": True}).is_success
    actions = [
        ("GET", "/documents", None), ("GET", "/documents?job_id=job1", None),
        ("GET", "/document-approvals", None), ("PUT", approvals, {"approved": False}),
        ("GET", approvals + "/purchase-plan", None),
        ("GET", "/documents/estimate-tabs/job1", None),
        ("GET", "/documents/estimate-progress/job1", None),
        ("PUT", "/documents/estimate-tabs/job1", {"revision": 0, "rows": [{"id": "a"*16, "editor": PAYLOAD}]}),
        ("POST", "/documents/auto-description", {"job_id": "job1", "include_suggested_lines": True}),
        ("GET", f"/documents/estimate/{estimate}/remaining-lines", None),
        ("GET", f"/documents/estimate/{estimate}/materials-deposit", None),
        ("POST", f"/documents/estimate/{estimate}/materials-deposit", {"digest": "f"*64}),
        ("GET", "/moses-drafts", None), ("POST", "/moses-drafts/prepare", None),
        ("POST", "/moses-drafts/prepare-job", {"record_id": "job1"}),
        ("PUT", "/moses-drafts/" + "a"*32, {"version": 1, "scope": "New scope"}),
    ]
    for doc in saved:
        kind = doc["type"]
        filename = doc["filename"]
        assert api.put("/documents/" + filename, json=PAYLOAD).is_success
        revisions = "/documents/revisions/" + filename
        version = api.get(revisions).json()["items"][0]["id"]
        actions.extend([
            ("GET", "/documents?type=" + kind, None), ("GET", "/documents/next-number/" + kind, None),
            ("GET", doc["download_url"], None), ("GET", doc["open_url"], None),
            ("GET", revisions, None), ("GET", revisions + "/" + version, None),
            ("POST", "/documents/" + kind, PAYLOAD), ("PUT", "/documents/" + filename, PAYLOAD),
            ("DELETE", "/documents/" + filename, None),
        ])

    def snapshot():
        return {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}

    before = snapshot()
    api.headers.update({"role": role, "account": account})
    for method, path, payload in actions:
        denied = api.request(method, path, json=payload)
        assert denied.status_code == 403, (method, path, denied.text[:100])
        assert "184.28" not in denied.text
    # A field login cannot inherit office access via a header or a workspace change.
    assert api.get(saved[0]["open_url"], headers={"x-api-key": "test-office"}).status_code == 403
    assert api.post("/documents/invoice", json=PAYLOAD, headers={"workspace": "sdc"}).status_code == 403
    assert snapshot() == before


@pytest.mark.parametrize("role", ["tech", "lead", "hybrid"])
def test_field_author_can_still_submit_and_view_job_signoff(api, role):
    api.headers["role"] = role
    saved = api.post("/documents/signoff", json={"job_id": "job1"}).json()["doc"]
    assert api.app.state.calendar_store.attachments == [("job1", saved["filename"])]
    for path in ("/documents/job-signoffs/job1", "/documents?type=signoff&job_id=job1"):
        assert [d["filename"] for d in api.get(path).json()["items"]] == [saved["filename"]]
    assert api.get(saved["open_url"]).content.startswith(b"%PDF")
    assert api.get(saved["download_url"]).content.startswith(b"%PDF")


def test_existing_office_key_still_requires_authentication(api):
    assert api.get("/documents").status_code == 401
    assert api.get("/documents", headers={"x-api-key": "test-office"}).status_code == 200
