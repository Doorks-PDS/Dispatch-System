"""Real release evidence for the previously missing Adams Rite families.

These checks use the packaged PDFs and the actual lookup services. They do not
need a parts import, a production session, or an initialized data directory.
"""
from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
from types import SimpleNamespace
import zipfile

from pypdf import PdfReader
import pytest

from app.services import pds_public_documents as public
from app.services import pds_technical_library as library


ROOT = Path(__file__).resolve().parents[1]
RESOURCES = ROOT / "app/resources"
PARTS_MANUAL = "4acecef6f0454de28bcd27473bac282087781777d865fd60b0b25e74b81792eb"
INSTALL_8600 = "94487c3fa1a4070025d88ca9516fe0e9fd3396bdfd627ba89b4fac2c4a10c69b"
INSTALL_8800 = "2ea1da5a821929e714bd517e1dc36b84e189a244997d9090459482e5cc430020"
PULLMAN_8800 = "6fda86eda2eaa5cc9d67e898a946cce888865f5b44569568e530b411669fcf8d"


def request(root):
    return SimpleNamespace(
        state=SimpleNamespace(auth_user={"id": "reviewer"}, auth_role="tech"),
        session={"active_platform": "pds"},
        app=SimpleNamespace(state=SimpleNamespace(
            data_dir=str(root), pds_technical_seed=str(RESOURCES))),
    )


@pytest.fixture(scope="module")
def increment():
    path = RESOURCES / "pds_technical_seed_606_01.zip"
    with zipfile.ZipFile(path) as archive:
        manifest = json.loads(archive.read("manifest.json"))
    return path, manifest


def test_increment_contains_verified_new_originals_not_copies_of_older_manuals(increment):
    path, manifest = increment
    assert manifest["schema_version"] == 1 and manifest["release"] == 606
    assert len(manifest["documents"]) == 21
    assert sum(d["page_count"] for d in manifest["documents"]) == 60
    older = set()
    for old in RESOURCES.glob("pds_technical_seed_60[24]_*.zip"):
        with zipfile.ZipFile(old) as archive:
            older.update(d["id"] for d in json.loads(archive.read("manifest.json"))["documents"])
    assert len(older) == 192
    with zipfile.ZipFile(path) as archive:
        for doc in manifest["documents"]:
            raw = archive.read(doc["pdf_path"])
            assert raw.startswith(b"%PDF-")
            assert hashlib.sha256(raw).hexdigest() == doc["id"] == doc["sha256"]
            assert len(raw) == doc["byte_size"]
            assert doc["id"] not in older
            assert len(PdfReader(io.BytesIO(raw)).pages) == doc["page_count"]
            pages = json.loads(archive.read(doc["pages_path"]))
            assert [row["page"] for row in pages] == list(range(1, doc["page_count"] + 1))
            assert all(row.get("text", "").strip() for row in pages)
            assert doc["source_url"].startswith("https://")
            assert "local_path" not in doc
    assert path.stat().st_size < 20 * 1024 * 1024


@pytest.mark.parametrize("family", ["8000", "8600", "8800"])
def test_requested_families_are_searchable_before_any_catalog_upload(tmp_path, family):
    req = request(tmp_path)
    result = library.search_for_moses(req, "Adams Rite", family)
    assert result["items"]
    assert PARTS_MANUAL in {doc["id"] for doc in result["items"]}
    assert all(link["manufacturer"] == "Adams Rite" and link["part_number"] == family
               for doc in result["items"] for link in doc["links"])
    assert library.listing(req, q="Adams Rite " + family)["total"] > 0
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("family,pages,installation", [
    ("8600", [49, 50], INSTALL_8600),
    ("8800", [55, 56], INSTALL_8800),
])
def test_parts_breakdown_uses_physical_pdf_pages_and_retains_provenance(tmp_path, family, pages, installation):
    docs, _ = library._seed(request(tmp_path))
    original_path = RESOURCES / "pds_technical_seed_604_01.zip"
    with zipfile.ZipFile(original_path) as archive:
        original = next(doc for doc in json.loads(archive.read("manifest.json"))["documents"]
                        if doc["id"] == PARTS_MANUAL)
    result = library.search_for_moses(request(tmp_path), "Adams Rite", family)
    mapped = {doc["id"]: doc for doc in result["items"]}
    assert installation in mapped
    assert mapped[PARTS_MANUAL]["links"][0]["pages"] == pages
    for key in ("id", "sha256", "source_url", "document_number", "revision", "page_count", "byte_size"):
        assert docs[PARTS_MANUAL][key] == original[key]
    assert Path(docs[PARTS_MANUAL]["_seed_archive"]) == original_path
    assert library.pdf_bytes(request(tmp_path), PARTS_MANUAL).startswith(b"%PDF-")
    assert list(tmp_path.iterdir()) == []


def test_pullman_is_distinct_from_starwheel_and_unknown_suffix_is_not_guessed(tmp_path):
    req = request(tmp_path)
    for number in ("P8800", "P8801-36"):
        mapped = library.search_for_moses(req, "Adams Rite", number)["items"]
        identifiers = {doc["id"] for doc in mapped}
        assert PULLMAN_8800 in identifiers
        assert INSTALL_8800 not in identifiers
        assert PARTS_MANUAL not in identifiers
    for maker, number in (("Adams Rite", "8800-UNKNOWN"), ("Schlage", "8800")):
        assert not library.search_for_moses(req, maker, number)["items"]
        assert not public.documents_for_part(ROOT, maker, number)["documents"]
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("number,pages", [("8611-36", [49, 50]), ("8801-36", [55, 56])])
def test_public_part_dialog_has_useful_model_specific_references_once(number, pages):
    result = public.documents_for_part(ROOT, "Adams Rite", number)
    assert result["available"]
    docs = result["documents"]
    assert len(docs) == len({doc["id"] for doc in docs}) == 5
    types = {doc["document_type"] for doc in docs}
    assert {"installation_manual", "parts_breakdown", "technical_catalog"} <= types
    assert types & {"user_manual", "service_manual"}
    breakdown = next(doc for doc in docs if doc["id"] == PARTS_MANUAL)
    assert breakdown["pages"] == pages
    assert breakdown["source_url"].endswith("#page=" + str(pages[0]))
    assert all(doc["relation"] in {"system_manual", "family_reference"} for doc in docs)
    assert all("_seed_archive" not in doc and "local_path" not in doc for doc in docs)
    assert public.documents_for_part(ROOT, "Adams Rite", number + "-MLR")["documents"] == []


def test_older_templates_and_reviewed_summaries_keep_their_actual_limitations(increment):
    _, manifest = increment
    by_id = {doc["id"]: doc for doc in manifest["documents"]}
    assert by_id[INSTALL_8600]["document_number"] == "80-0180-51"
    assert by_id[INSTALL_8600]["revision"] == "17"
    assert by_id[INSTALL_8800]["document_number"] == "80-0180-41"
    assert by_id[INSTALL_8800]["revision"] == "15"
    templates = [doc for doc in by_id.values() if doc["document_type"] == "template"]
    assert len(templates) == 7
    assert all(doc["publication_date"].startswith(("1992-", "1995-")) for doc in templates)
    assert all(doc["text_status"] == "reviewed_summary" for doc in templates)
    assert all(doc.get("notes") for doc in templates)
