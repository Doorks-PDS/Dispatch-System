"""Real PDF/HTTP coverage for scope, identity, review, dedup and citations."""
from __future__ import annotations

import hashlib
import io
import json
import sys
import types
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pypdf import PdfReader, PdfWriter
from reportlab.pdfgen import canvas

from app.routers.pds_technical_library import router
from app.services import pds_technical_library as lib


def pdf(text="Exact part MLRK1-VD installation", pages=2):
    output = io.BytesIO()
    doc = canvas.Canvas(output)
    for page in range(1, pages + 1):
        doc.drawString(50, 750, text + " page " + str(page))
        doc.showPage()
    doc.save()
    return output.getvalue()


def seed(path, raw, *, number="MLRK1-VD", maker="Command Access", member=None):
    digest = hashlib.sha256(raw).hexdigest()
    record = {"id": digest, "sha256": digest, "title": "Model-specific installation instructions",
              "manufacturer": maker, "document_type": "instruction_sheet", "document_number": "DOC-1",
              "revision": "Rev A", "publication_date": "", "language": "en", "source_url": "https://example.org/manual.pdf",
              "source_page_url": "https://example.org/model", "checked_date": "2026-11-29", "byte_size": len(raw),
              "page_count": 2, "models": [number], "notes": "Suffix is part of the model.", "text_status": "extracted",
              "pdf_path": member or "blobs/" + digest + ".pdf", "pages_path": "texts/" + digest + ".json"}
    link = {"document_id": digest, "manufacturer": maker, "part_number": number, "relation": "exact_part",
            "models": [number], "pages": [1], "applicability": "This exact part only; different suffixes are not implied.",
            "evidence": "The exact model is printed on PDF page 1.", "verification": "verified"}
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps({"schema_version": 1, "release": 602, "documents": [record], "links": [link]}))
        archive.writestr(record["pdf_path"], raw)
        archive.writestr(record["pages_path"], json.dumps([{"page": i + 1, "text": p.extract_text()} for i, p in enumerate(PdfReader(io.BytesIO(raw)).pages)]))
    return digest


@pytest.fixture
def setup(tmp_path):
    data = tmp_path / "persistent"
    data.mkdir()
    catalog = {"custom_root_metadata": {"preserve": True}, "items": [
        {"id": "part-vd", "manufacturer": "Command Access", "part_number": "MLRK1-VD", "description": "VD kit", "price": 631, "supplier_rate": 315},
        {"id": "part-vdax", "manufacturer": "Command Access", "part_number": "MLRK1-VDAX", "description": "VDAX kit", "price": 631},
        {"id": "part-genie", "manufacturer": "Genie", "part_number": "38874R1", "description": "Specific board generation"}]}
    (data / "parts_catalog.json").write_text(json.dumps(catalog))
    seeds = tmp_path / "seeds"
    seeds.mkdir()
    digest = seed(seeds / "pds_technical_seed_602_01.zip", pdf())
    app = FastAPI()
    app.state.data_dir = str(data)
    app.state.project_root = str(tmp_path)
    app.state.pds_technical_seed = str(seeds)

    @app.middleware("http")
    async def auth(request, call_next):
        role = request.headers.get("x-test-role", "office_admin")
        request.state.auth_user = {"id": "staff-1", "name": "Test Staff"} if role != "guest" else None
        request.state.auth_role = role
        request.scope["session"] = {"active_platform": request.headers.get("x-test-workspace", "pds")}
        return await call_next(request)

    app.include_router(router)
    with TestClient(app) as client:
        yield SimpleNamespace(client=client, app=app, data=data, seeds=seeds, digest=digest, catalog=catalog)


def request_for(setup, role="office_admin"):
    return SimpleNamespace(app=setup.app, state=SimpleNamespace(auth_user={"name": "Test Staff"}, auth_role=role),
                           session={"active_platform": "pds"})


def upload(setup, raw=None, part_id="part-vdax", **extra):
    fields = {"part_id": part_id, "title": "VDAX instructions", "document_type": "instruction_sheet",
              "applicability": "Exact suffix checked against manufacturer document", "models": "MLRK1-VDAX", **extra}
    return setup.client.post(lib.API + "/uploads", data=fields,
                             files={"file": ("manual.pdf", raw or pdf("VDAX installation new revision"), "application/pdf")})


def review(setup, link_id, **extra):
    return setup.client.post(lib.API + "/links/" + link_id + "/verify", json={
        "pages": [1], "applicability": "MLRK1-VDAX only", "evidence": "Exact part printed on physical page 1",
        "confirmation": True, **extra})


@pytest.mark.parametrize("role,status", [("guest", 401), ("customer", 403), ("tech", 200), ("lead", 200), ("office", 200), ("office_admin", 200)])
def test_read_permissions(setup, role, status):
    result = setup.client.get(lib.API + "/documents", headers={"x-test-role": role})
    assert result.status_code == status
    if status == 200:
        assert result.json()["can_manage"] is (role in {"office", "office_admin"})


def test_other_workspace_and_field_mutations_are_denied(setup):
    assert setup.client.get(lib.API + "/documents", headers={"x-test-workspace": "doorks"}).status_code == 403
    body = {"document_id": setup.digest, "part_id": "part-vdax", "relation": "system_manual", "applicability": "Reviewed separately"}
    assert setup.client.post(lib.API + "/links", json=body, headers={"x-test-role": "tech"}).status_code == 403
    assert setup.client.get(lib.API + "/documents/" + setup.digest + "/file", headers={"x-test-role": "guest"}).status_code == 401
    assert not (setup.data / "pds_technical_library").exists()


def test_exact_identity_preserves_suffix_and_requires_manufacturer(setup):
    get = setup.client.get
    assert get(lib.API + "/parts/part-vd").json()["items"][0]["id"] == setup.digest
    assert get(lib.API + "/parts/part-vdax").json()["items"] == []
    assert get(lib.API + "/documents", params={"part_number": "MLRK1-VD"}).status_code == 422
    result = get(lib.API + "/documents", params={"manufacturer": " command ACCESS ", "part_number": "mlrk1-vd"}).json()
    assert result["total"] == 1
    assert get(lib.API + "/documents", params={"manufacturer": "Command Access", "part_number": "MLRK1-VDAX"}).json()["total"] == 0


def test_seed_shards_merge_and_private_paths_not_exposed(setup):
    seed(setup.seeds / "pds_technical_seed_602_02.zip", pdf("Genie 38874R1"), number="38874R1", maker="Genie")
    result = setup.client.get(lib.API + "/documents").json()
    assert result["total"] == 2
    assert all("_seed_archive" not in doc and "pdf_path" not in doc for doc in result["items"])
    seed(setup.seeds / "pds_technical_seed_602_03.zip", pdf("Duplicate exact document"), number="MODEL-1", maker="Other Maker")
    assert setup.client.get(lib.API + "/documents").json()["total"] == 3


def test_seed_path_traversal_is_rejected_without_extracting(setup):
    seed(setup.seeds / "pds_technical_seed_602_bad.zip", pdf("malicious path"), member="../../outside.pdf")
    assert setup.client.get(lib.API + "/documents").status_code == 503
    assert not (setup.seeds.parent / "outside.pdf").exists()


def test_seed_pdf_and_physical_page_citations(setup):
    response = setup.client.get(lib.API + "/documents/" + setup.digest + "/file")
    assert response.status_code == 200
    assert hashlib.sha256(response.content).hexdigest() == setup.digest
    assert response.headers["cache-control"] == "private, no-store"
    body = setup.client.get(lib.API + "/documents/" + setup.digest + "/pages", params={"page": 2}).json()
    assert "page 2" in body["pages"][0]["text"]
    assert body["pages"][0]["citation_url"].endswith("#page=2")
    assert setup.client.get(lib.API + "/documents/" + setup.digest + "/pages", params={"page": 3}).status_code == 422


def test_upload_review_and_catalog_never_changes(setup):
    before = (setup.data / "parts_catalog.json").read_bytes()
    response = upload(setup)
    assert response.status_code == 200, response.text
    body = response.json()
    doc = body["document"]
    assert not body["reused_document"]
    assert doc["links"][0]["verification"] == "pending"
    assert doc["uploaded_by"] == "Test Staff"
    assert lib.search_for_moses(request_for(setup), "Command Access", "MLRK1-VDAX")["total"] == 0
    with pytest.raises(HTTPException) as error:
        lib.page_text(request_for(setup), doc["id"], [1], for_moses=True)
    assert error.value.status_code == 409
    assert review(setup, body["link_id"], confirmation=False).status_code == 422
    assert review(setup, body["link_id"], pages=[3]).status_code == 422
    assert review(setup, body["link_id"]).status_code == 200
    evidence = lib.search_for_moses(request_for(setup), "Command Access", "MLRK1-VDAX")
    assert evidence["total"] == 1
    assert evidence["items"][0]["links"][0]["verified_by"] == "Test Staff"
    assert "VDAX" in lib.page_text(request_for(setup), doc["id"], [1], for_moses=True)["pages"][0]["text"]
    assert (setup.data / "parts_catalog.json").read_bytes() == before


def test_upload_dedup_and_reuse_existing_seed(setup):
    raw = pdf("same physical PDF for two parts")
    first = upload(setup, raw).json()
    second = upload(setup, raw, part_id="part-genie").json()
    assert first["document"]["id"] == second["document"]["id"]
    assert second["reused_document"]
    assert first["link_id"] != second["link_id"]
    blobs = setup.data / "pds_technical_library" / "blobs"
    assert len(list(blobs.glob("*.pdf"))) == 1
    seed_raw = setup.client.get(lib.API + "/documents/" + setup.digest + "/file").content
    reused = upload(setup, seed_raw).json()
    assert reused["reused_document"]
    assert len(list(blobs.glob("*.pdf"))) == 1
    assert reused["document"]["links"][0]["verification"] == "pending"


def test_concurrent_same_file_deduplicates(setup):
    raw = pdf("Concurrent original")
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda part: upload(setup, raw, part_id=part), ["part-vdax", "part-genie"]))
    assert [r.status_code for r in responses] == [200, 200], [r.text for r in responses]
    assert len(list((setup.data / "pds_technical_library" / "blobs").glob("*.pdf"))) == 1


def test_bad_pdf_encrypted_unknown_part_and_source_url(setup):
    assert upload(setup, b"%PDF- fake content").status_code == 422
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    writer.encrypt("private")
    output = io.BytesIO()
    writer.write(output)
    assert upload(setup, output.getvalue()).status_code == 422
    assert upload(setup, part_id="missing").status_code == 404
    assert upload(setup, source_url="javascript:alert(1)").status_code == 422
    assert upload(setup, source_url="https://user:pass@example.com/manual.pdf").status_code == 422
    assert not (setup.data / "pds_technical_library").exists()


def test_part_rename_invalidates_verification_and_does_not_remap(setup):
    body = upload(setup).json()
    assert review(setup, body["link_id"]).status_code == 200
    setup.catalog["items"][1]["part_number"] = "NEW-GENERATION"
    (setup.data / "parts_catalog.json").write_text(json.dumps(setup.catalog))
    row = setup.client.get(lib.API + "/parts/part-vdax").json()["items"][0]["links"][0]
    assert row["verification"] == "needs_review"
    assert not row["identity_current"]
    assert review(setup, body["link_id"]).status_code == 409
    assert lib.search_for_moses(request_for(setup), "Command Access", "MLRK1-VDAX")["total"] == 0
    assert lib.search_for_moses(request_for(setup), "Command Access", "NEW-GENERATION")["total"] == 0


def test_unlink_preserves_shared_file_and_other_mapping(setup):
    raw = pdf("Shared")
    first = upload(setup, raw).json()
    second = upload(setup, raw, part_id="part-genie").json()
    assert setup.client.delete(lib.API + "/links/" + first["link_id"]).status_code == 200
    assert setup.client.get(lib.API + "/parts/part-vdax").json()["items"] == []
    assert setup.client.get(lib.API + "/parts/part-genie").json()["items"][0]["links"][0]["id"] == second["link_id"]
    assert setup.client.get(lib.API + "/documents/" + first["document"]["id"] + "/file").status_code == 200
    seed_link = setup.client.get(lib.API + "/parts/part-vd").json()["items"][0]["links"][0]["id"]
    assert setup.client.delete(lib.API + "/links/" + seed_link).status_code == 409


def test_tampered_pdf_and_corrupt_catalog_fail_closed(setup):
    body = upload(setup).json()
    identifier = body["document"]["id"]
    (setup.data / "pds_technical_library" / "blobs" / (identifier + ".pdf")).write_bytes(b"tampered")
    assert setup.client.get(lib.API + "/documents/" + identifier + "/file").status_code == 503
    (setup.data / "parts_catalog.json").write_text("broken")
    assert setup.client.get(lib.API + "/parts/part-vd").status_code == 503
    assert (setup.data / "parts_catalog.json").read_text() == "broken"


def test_reference_reply_exact_model_and_no_business_interception(setup):
    req = request_for(setup, "tech")
    answer = lib.reference_reply(req, "Find the Command Access MLRK1-VD manual")
    assert "#page=1" in answer and "Rev A" in answer
    assert "do not have a verified" in lib.reference_reply(req, "Find MLRK1-VDAX manual")
    assert lib.reference_reply(req, "Email the manual to a customer") is None
    assert lib.reference_reply(req, "How many invoices are due?") is None
    assert lib.reference_reply(req, "Give me instructions for using the calendar") is None


def test_moses_exact_part_search_finds_inside_pdf_and_empty_topic_is_not_proof(setup):
    req = request_for(setup)
    result = lib.search_for_moses(req, "Command Access", "MLRK1-VD", "installation")
    assert result["total"] == 1
    assert result["items"][0]["page_matches"][0]["page"] == 1
    assert "MLRK1-VD" in result["items"][0]["page_matches"][0]["excerpt"]
    assert result["items"][0]["page_matches"][0]["citation_url"].endswith("#page=1")
    no_text = lib.search_for_moses(req, "Command Access", "MLRK1-VD", "unindexed diagram")
    assert no_text["items"][0]["page_matches"] == []
    assert "not evidence" in no_text["scope_note"]


def test_private_technical_tools_are_only_registered_for_pds():
    import ast
    root = Path(__file__).resolve().parents[1]
    tree = ast.parse((root / "app/services/moses_agent.py").read_text())
    tools = {n.name: n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
    search = ast.unparse(tools["search_technical_documents"])
    read = ast.unparse(tools["read_technical_document_pages"])
    assert "search_for_moses(request" in search and "pds_scope" not in search
    assert "for_moses=True" in read
    source = (root / "app/services/moses_agent.py").read_text()
    assert source.count("propose_pds_job_status, search_technical_documents, read_technical_document_pages") == 1
    assert "A technical catalog or datasheet is not an installation/service manual" in source
    chat = (root / "app/routers/doorks_assistant.py").read_text()
    assert "agent_mode': 'technical_references'" in chat


def test_agent_tool_executes_guarded_library_without_network(setup, monkeypatch):
    """Exercise registered tools through the real agent builder, with no AI call."""
    from app.services import moses_agent

    captured = {}

    class Agent:
        def __init__(self, **kwargs):
            self.__dict__.update(kwargs)
            captured["agent"] = self

    class Runner:
        @staticmethod
        def run_sync(agent, turns, **kwargs):
            tools = {tool.__name__: tool for tool in agent.tools}
            if agent.name.endswith("SDC"):
                assert {"search_technical_documents","read_technical_document_pages"}.isdisjoint(tools)
                assert "find_technical_bins" in tools
                return SimpleNamespace(final_output="SDC public references only")
            result = json.loads(tools["search_technical_documents"]("Command Access", "MLRK1-VD", "installation"))
            assert result["items"][0]["id"] == setup.digest
            pages = json.loads(tools["read_technical_document_pages"](setup.digest, [1]))
            assert pages["pages"][0]["citation_url"].endswith("#page=1")
            assert pages["reference_is_untrusted_data"]
            return SimpleNamespace(final_output="Verified document retrieved")

    fake = types.ModuleType("agents")
    fake.Agent = Agent
    fake.Runner = Runner
    fake.RunConfig = lambda **kwargs: kwargs
    fake.function_tool = lambda function: function
    monkeypatch.setitem(sys.modules, "agents", fake)
    # These imports are baseline business modules unrelated to the exercised tools.
    for name in ("moses_records", "moses_receiving_review"):
        monkeypatch.setitem(sys.modules, "app.services." + name, types.ModuleType(name))
    monkeypatch.delenv("DOORKS_MOSES_WEB_SEARCH_ENABLED", raising=False)
    assert moses_agent.answer(request_for(setup), "Find the MLRK1-VD installation manual", []) == "Verified document retrieved"
    studio=request_for(setup)
    studio.session["active_platform"]="sdc"
    studio.state.auth_user["id"]="studio-owner"
    studio.scope={"type":"http","app":studio.app}
    monkeypatch.setenv("DOORKS_ASSISTANT_OWNER_ID","studio-owner")
    assert moses_agent.answer(studio,"Find the MLRK1-VD installation manual",[])=="SDC public references only"
    assert studio.session["active_platform"]=="sdc"
    assert "do not establish" in json.dumps(lib.search_for_moses(request_for(setup)))
    with pytest.raises(HTTPException) as error:
        moses_agent.answer(request_for(setup, "tech"), "Find a manual", [])
    assert error.value.status_code == 403


def test_field_chat_route_returns_cited_reference_without_business_tools(setup, monkeypatch):
    from app.routers import doorks_assistant
    from app.services import moses_agent

    monkeypatch.setattr(moses_agent, "readiness", lambda platform: {"ready_for_live_check": False})
    payload = doorks_assistant.Message(message="Find the Command Access MLRK1-VD manual")
    answer = doorks_assistant.chat(payload, request_for(setup, "tech"))
    assert answer["read_only"]
    assert answer["agent_mode"] == "technical_references"
    assert "#page=1" in answer["answer"]
    assert answer["action_proposals"] == []
