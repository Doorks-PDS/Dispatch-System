"""Estimate-only references survive create/edit and never appear on invoices."""
import json
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pypdf import PdfReader
from reportlab.pdfbase.pdfmetrics import stringWidth

from app.routers import documents
from app.services.documents_store import DocumentsStore


@pytest.fixture
def document_api(tmp_path, monkeypatch):
    root = tmp_path / "project"
    root.mkdir()
    monkeypatch.setenv("DOORKS_DATA_DIR", str(tmp_path / "runtime-data"))
    store = DocumentsStore(root)
    app = FastAPI()
    app.state.documents_store = store
    app.state.require_key = lambda key, request: request.headers.get("x-test-role", "office_admin")

    @app.middleware("http")
    async def request_scope(request, call_next):
        request.scope["session"] = {"active_platform": "pds"}
        return await call_next(request)

    app.include_router(documents.router)
    with TestClient(app) as client:
        yield client, store, root


def draft(**overrides):
    return {
        "customer": "Example Property Management",
        "address": "100 Main Street, Escondido, CA 92025",
        "job_id": "existing-job-id",
        "job_number": "1126-76",
        "po_number": "CUSTOMER-PO-10",
        "date": "2026-11-30",
        "completed_by": "Example Estimator",
        "terms": "Net 30",
        "tax_rate": 7.75,
        "work": "Proposal Includes - Entrance Door\n\nReplace the worn door closer and test operation.",
        "items": [{"code": "CLOSER", "description": "Door closer", "qty": 2,
                   "rate": 125, "kind": "part", "taxable": True}],
        **overrides,
    }


def pdf_text(item):
    return "\n".join(page.extract_text() for page in PdfReader(item["path"]).pages)


@pytest.mark.parametrize("reference", [
    "Sales Lead #100026",
    "Job #1126-76",
    "Customer project: Building 2 / North entrance - revision B",
])
def test_reference_is_saved_returned_and_printed_without_relinking(document_api, reference):
    client, store, root = document_api
    result = client.post("/documents/estimate", json=draft(reference=reference))
    assert result.status_code == 200
    item = result.json()["doc"]
    assert item["reference"] == reference
    assert item["job_id"] == "existing-job-id"
    assert item["job_number"] == "1126-76"
    assert item["number"].startswith("RE")
    text = pdf_text(item)
    assert "Reference:" in text and reference in " ".join(text.split())
    assert "$250.00" in text and "$19.38" in text and "$269.38" in text
    reloaded = DocumentsStore(root)
    assert reloaded.get_document(item["filename"])["reference"] == reference
    listing = client.get("/documents", params={"type": "estimate", "job_id": "existing-job-id"})
    assert listing.status_code == 200
    assert listing.json()["items"][0]["reference"] == reference


def test_edit_and_legacy_edit_preserve_reference_and_explicit_blank_clears(document_api):
    client, store, _ = document_api
    item = client.post("/documents/estimate", json=draft(reference="Sales Lead #100026")).json()["doc"]
    url = "/documents/" + item["filename"]
    updated = client.put(url, json=draft(number=item["number"], reference="Revised customer project 45"))
    assert updated.status_code == 200
    assert updated.json()["doc"]["reference"] == "Revised customer project 45"
    assert "Revised customer project 45" in pdf_text(updated.json()["doc"])
    legacy = client.put(url, json=draft(number=item["number"], work="Updated scope"))
    assert legacy.status_code == 200
    assert legacy.json()["doc"]["reference"] == "Revised customer project 45"
    cleared = client.put(url, json=draft(number=item["number"], reference=""))
    assert cleared.status_code == 200
    assert cleared.json()["doc"]["reference"] == ""
    assert "Reference:" not in pdf_text(cleared.json()["doc"])
    assert len(store.list_documents()) == 1


def test_new_estimate_without_reference_keeps_existing_output_and_linkage(document_api):
    client, _, _ = document_api
    response = client.post("/documents/estimate", json=draft())
    assert response.status_code == 200
    item = response.json()["doc"]
    assert item["reference"] == ""
    assert item["job_number"] == "1126-76"
    assert "Reference:" not in pdf_text(item)


def test_invoice_ignores_reference_even_if_a_caller_copies_its_saved_quote(document_api):
    client, store, _ = document_api
    estimate = client.post("/documents/estimate", json=draft(reference="Sales Lead #100026")).json()["doc"]
    invoice = client.post("/documents/invoice", json=draft(reference=estimate["reference"], work="Replaced door closer.")).json()["doc"]
    assert invoice["number"].startswith("JS")
    assert "reference" not in invoice
    assert "Reference:" not in pdf_text(invoice)
    assert "Sales Lead #100026" not in pdf_text(invoice)
    assert invoice["job_id"] == estimate["job_id"]
    assert invoice["job_number"] == estimate["job_number"]
    assert "$269.38" in pdf_text(invoice)
    assert store.get_document(estimate["filename"])["reference"] == "Sales Lead #100026"
    assert len(store.list_documents()) == 2


@pytest.mark.parametrize("include_reference", [False, True])
def test_invoice_edit_never_retains_legacy_or_new_estimate_reference(document_api, include_reference):
    client, store, _ = document_api
    invoice = client.post("/documents/invoice", json=draft(work="Replaced door closer.")).json()["doc"]
    # A legacy/copy-generated field is removed on an explicit invoice edit,
    # without changing any document before the user saves it.
    data = json.loads(store.index_path.read_text())
    data["items"][0]["reference"] = "Sales Lead #100026"
    store.index_path.write_text(json.dumps(data))
    payload = draft(number=invoice["number"], work="Adjusted and tested closer.")
    if include_reference:
        payload["reference"] = "Job #1126-76"
    response = client.put("/documents/" + invoice["filename"], json=payload)
    assert response.status_code == 200
    updated = response.json()["doc"]
    assert "reference" not in updated
    assert "reference" not in store.get_document(invoice["filename"])
    assert "Reference:" not in pdf_text(updated)
    assert "Sales Lead #100026" not in pdf_text(updated)
    assert updated["number"] == invoice["number"]
    assert updated["job_number"] == invoice["job_number"]
    assert "$269.38" in pdf_text(updated)


def test_direct_invoice_render_does_not_draw_an_estimate_reference(document_api):
    _, store, _ = document_api
    path = store.dir / "direct-invoice.pdf"
    store._write_pdf(path, "invoice", draft(reference="Sales Lead #100026"), "JS00099")
    text = "\n".join(page.extract_text() for page in PdfReader(path).pages)
    assert "Reference:" not in text
    assert "Sales Lead #100026" not in text


def test_reference_whitespace_is_normalized_and_markup_remains_plain_text(document_api):
    client, _, _ = document_api
    reference = "  Sales Lead #100026\r\n\t<customer & project>  "
    response = client.post("/documents/estimate", json=draft(reference=reference))
    assert response.status_code == 200
    item = response.json()["doc"]
    assert item["reference"] == "Sales Lead #100026 <customer & project>"
    assert item["reference"] in " ".join(pdf_text(item).split())


@pytest.mark.parametrize("reference", ["W" * 240, ("Building 2 west lobby customer project " * 8)[:240]])
def test_long_reference_is_fully_printed_inside_page_with_scope_below(document_api, reference):
    client, _, _ = document_api
    response = client.post("/documents/estimate", json=draft(reference=reference))
    assert response.status_code == 200
    item = response.json()["doc"]
    page = PdfReader(item["path"]).pages[0]
    drawn = []

    def remember(text, _cm, tm, _font_dict, font_size):
        if text.strip():
            drawn.append((text.strip(), tm[4], tm[5], font_size))

    page.extract_text(visitor_text=remember)
    start = next(i for i, row in enumerate(drawn) if row[0] == "Reference:")
    end = next(i for i, row in enumerate(drawn) if row[0] == "Work Scope")
    reference_rows = drawn[start + 1:end]
    assert len(reference_rows) > 1
    assert "".join("".join(row[0].split()) for row in reference_rows) == "".join(item["reference"].split())
    for text, x, y, size in reference_rows:
        assert x > 360  # Inside the right-hand Document Info box.
        assert x + stringWidth(text, "Helvetica", size) <= 570
        assert y > drawn[end][2] + 10
    assert "$269.38" in pdf_text(item)


@pytest.mark.parametrize("reference", ["x" * 241, "bad\x00reference", "bad\x1breference", "bad\x7freference", {"number": "123"}])
def test_invalid_reference_rejected_before_document_or_counter_write(document_api, reference):
    client, store, _ = document_api
    before = store.index_path.read_bytes()
    response = client.post("/documents/estimate", json=draft(reference=reference))
    assert response.status_code == 422
    assert store.index_path.read_bytes() == before
    assert not list(store.dir.glob("*.pdf"))


def test_direct_store_cannot_write_an_oversized_reference(document_api):
    _, store, _ = document_api
    before = store.index_path.read_bytes()
    with pytest.raises(ValueError, match="240"):
        store.create_pdf("estimate", draft(reference="x" * 241))
    assert store.index_path.read_bytes() == before
    assert not list(store.dir.glob("*.pdf"))


def test_reference_does_not_bypass_existing_document_permissions(document_api):
    client, store, _ = document_api
    before = store.index_path.read_bytes()
    response = client.post("/documents/estimate", headers={"x-test-role": "viewer"}, json=draft(reference="Job #12"))
    assert response.status_code == 403
    assert store.index_path.read_bytes() == before


def test_legacy_store_edit_preserves_metadata_without_reference_in_payload(document_api):
    _, store, _ = document_api
    item = store.create_pdf("estimate", draft(reference="Sales Lead #100026"))
    updated = store.update_document(item["filename"], {"work": "Changed scope only"})
    assert updated["reference"] == item["reference"]
    assert "Sales Lead #100026" in pdf_text(updated)
