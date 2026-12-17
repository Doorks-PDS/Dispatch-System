"""PDS staff technical references. Source bytes are immutable; mappings are reviewed.

The reviewed release ZIP is read-only. New uploads and their audit trail live in
app.state.data_dir, and never change the parts catalog, inventory or pricing.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import uuid
import zipfile
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import HTTPException

API = "/pds/technical-documents/api"
DOCUMENT_TYPES = frozenset({"installation_manual", "service_manual", "user_manual",
    "parts_breakdown", "technical_catalog", "wiring_diagram", "datasheet",
    "instruction_sheet", "template"})
RELATIONS = frozenset({"exact_part", "system_manual", "family_reference"})
READ_ROLES = frozenset({"office_admin", "office", "lead", "tech", "hybrid"})
WRITE_ROLES = frozenset({"office_admin", "office"})
MAX_UPLOAD = 50 * 1024 * 1024
MAX_PAGES = 600
MAX_TEXT = 2_000_000
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")


def guard(request, write=False):
    if not getattr(request.state, "auth_user", None):
        raise HTTPException(401, "Sign in to view PDS technical documents")
    if request.session.get("active_platform") != "pds":
        raise HTTPException(403, "Switch to the PDS workspace")
    role = getattr(request.state, "auth_role", None)
    if role not in (WRITE_ROLES if write else READ_ROLES):
        raise HTTPException(403, "Office access required to manage technical documents" if write
                            else "PDS staff access required")
    return role


def _norm(value):
    # Do not erase dashes, suffixes, voltage, or generation distinctions.
    return " ".join(str(value or "").split()).casefold()


def _text(value, maximum=300, *, required=False):
    value = str(value or "").strip()
    if len(value) > maximum or (required and not value):
        raise HTTPException(422, "Required value is missing or text is too long")
    return value


def _url(value):
    value = _text(value, 2000)
    if value:
        try:
            parsed = urlsplit(value)
            if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
                raise ValueError()
        except ValueError as exc:
            raise HTTPException(422, "Source URL must be a public HTTPS reference without credentials") from exc
    return value


def _actor(request):
    user = request.state.auth_user
    return _text(user.get("name") or user.get("username") or user.get("id"), 200)


def _now():
    return datetime.now(timezone.utc).isoformat()


def _root(request):
    root = getattr(request.app.state, "data_dir", None)
    if not root:
        raise HTTPException(503, "Persistent data directory is not configured")
    return Path(root) / "pds_technical_library"


def _seed_paths(request):
    configured = getattr(request.app.state, "pds_technical_seed", None)
    if configured:
        path = Path(configured)
        if not path.is_dir():
            return [path]
    else:
        path = Path(__file__).resolve().parents[1] / "resources"
    # Add reviewed releases explicitly. Preserve the original 6.02 discovery
    # and explicit-file override; unrelated ZIPs and future releases are not
    # automatically trusted as a technical-document source.
    return sorted({*path.glob("pds_technical_seed_602*.zip"),
                   *path.glob("pds_technical_seed_604_[0-9][0-9].zip"),
                   *path.glob("pds_technical_seed_606_[0-9][0-9].zip")})


def _validate_digest(identifier):
    if not isinstance(identifier, str) or not _DIGEST.fullmatch(identifier):
        raise HTTPException(404, "Technical document not found")
    return identifier


def _valid_pages(pages, count):
    if not isinstance(pages, list) or not pages or len(pages) > 30:
        raise HTTPException(422, "Select 1 to 30 physical PDF evidence pages")
    if any(type(p) is not int or p < 1 or p > count for p in pages):
        raise HTTPException(422, "Evidence page is outside this PDF")
    return sorted(set(pages))


def _seed_link(raw, documents):
    link = dict(raw)
    doc = documents[link["document_id"]]
    if not link.get("manufacturer") or not link.get("part_number"):
        raise ValueError("Seed association is missing exact identity")
    if link.get("relation") not in RELATIONS or link.get("verification") != "verified":
        raise ValueError("Unreviewed seed association")
    link["pages"] = _valid_pages(link.get("pages"), doc["page_count"])
    if not link.get("applicability") or not link.get("evidence"):
        raise ValueError("Seed mapping is missing evidence")
    raw_id = json.dumps([link["document_id"], _norm(link["manufacturer"]),
                         _norm(link["part_number"]), link["relation"]], separators=(",", ":"))
    link["id"] = "seed-" + hashlib.sha256(raw_id.encode()).hexdigest()[:24]
    link["origin"] = "reviewed_seed"
    link["identity_current"] = True
    return link


@lru_cache(maxsize=32)
def _seed_cached(path, size, stamp):
    del size, stamp
    try:
        with zipfile.ZipFile(path) as z:
            if z.getinfo("manifest.json").file_size > 12 * 1024 * 1024:
                raise ValueError("Oversized manifest")
            manifest = json.loads(z.read("manifest.json"))
            if manifest.get("schema_version") != 1:
                raise ValueError("Unsupported seed schema")
            documents = {}
            for raw in manifest["documents"]:
                doc = dict(raw)
                identifier = _validate_digest(doc["id"])
                if identifier in documents or doc.get("sha256") != identifier:
                    raise ValueError("Duplicate or mismatched document digest")
                if doc.get("document_type") not in DOCUMENT_TYPES:
                    raise ValueError("Invalid document type")
                count = doc.get("page_count")
                if type(count) is not int or not 1 <= count <= 3000:
                    raise ValueError("Invalid page count")
                for key, member in (("pdf_path", "blobs/" + identifier + ".pdf"),
                                    ("pages_path", "texts/" + identifier + ".json")):
                    if doc.get(key) != member:
                        raise ValueError("Invalid seed member path")
                    limit = 100 * 1024 * 1024 if key == "pdf_path" else 32 * 1024 * 1024
                    if z.getinfo(member).file_size > limit:
                        raise ValueError("Oversized seed member")
                doc["origin"] = "reviewed_seed"
                doc["_seed_archive"] = path
                documents[identifier] = doc
            links = []
            for raw in manifest["links"]:
                links.append(_seed_link(raw, documents))
            return documents, links
    except (OSError, ValueError, KeyError, TypeError, zipfile.BadZipFile, HTTPException) as exc:
        raise HTTPException(503, "Reviewed technical-document bundle needs repair; stored uploads were preserved") from exc


@lru_cache(maxsize=8)
def _seed_updates_cached(path, size, stamp):
    del stamp
    if size > 2 * 1024 * 1024:
        raise ValueError("Oversized reviewed mapping update")
    with Path(path).open("rb") as source:
        raw = source.read(2 * 1024 * 1024 + 1)
    if len(raw) > 2 * 1024 * 1024:
        raise ValueError("Oversized reviewed mapping update")
    value = json.loads(raw)
    if (not isinstance(value, dict) or value.get("schema_version") != 1 or
            value.get("release") != 606 or
            not isinstance(value.get("document_updates"), list) or
            not isinstance(value.get("links"), list) or
            len(value["document_updates"]) > 100 or len(value["links"]) > 2000):
        raise ValueError("Invalid reviewed mapping update")
    return value


def _seed_updates(request, documents, links):
    """Extend reviewed discovery metadata without duplicating or changing PDFs.

    Only the explicit 6.06 release file is read. Updates can add covered models
    and verified links to an existing reviewed digest; they cannot change source
    bytes, document provenance, the upload index, inventory, or catalog rows.
    An explicit single-ZIP override remains isolated from sibling resources.
    """
    configured = getattr(request.app.state, "pds_technical_seed", None)
    if configured:
        directory = Path(configured)
        if not directory.is_dir():
            return
    else:
        directory = Path(__file__).resolve().parents[1] / "resources"
    path = directory / "pds_technical_updates_606.json"
    if not path.exists() and not path.is_symlink():
        return
    try:
        if path.is_symlink() or not path.is_file():
            raise ValueError("Invalid reviewed mapping file")
        info = path.stat()
        updates = _seed_updates_cached(str(path.resolve()), info.st_size, info.st_mtime_ns)
        seen = set()
        for row in updates["document_updates"]:
            if not isinstance(row, dict):
                raise ValueError("Invalid document update")
            identifier = _validate_digest(row.get("document_id"))
            doc = documents[identifier]
            models = row.get("models")
            if (identifier in seen or row.get("sha256") != identifier or
                    _norm(row.get("manufacturer")) != _norm(doc.get("manufacturer")) or
                    type(row.get("page_count")) is not int or
                    row["page_count"] != doc["page_count"] or
                    not isinstance(models, list) or not 1 <= len(models) <= 100 or
                    any(not isinstance(model, str) or not model.strip() or
                        len(model) > 120 or any(ord(char) < 32 for char in model)
                        for model in models) or not row.get("evidence")):
                raise ValueError("Document update does not match the reviewed PDF")
            _valid_pages(row.get("pages"), doc["page_count"])
            seen.add(identifier)
            # Never mutate the cached original shard metadata in place.
            documents[identifier] = {**doc, "models": list(dict.fromkeys(
                [*doc.get("models", []), *(model.strip() for model in models)]))}
        for row in updates["links"]:
            link = _seed_link(row, documents)
            if _norm(link["manufacturer"]) != _norm(documents[link["document_id"]].get("manufacturer")):
                raise ValueError("Reviewed update manufacturer does not match the source PDF")
            links.setdefault(link["id"], link)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, HTTPException) as exc:
        raise HTTPException(503, "Reviewed technical-document mappings need repair; stored uploads were preserved") from exc


@lru_cache(maxsize=1)
def manufacturer_references():
    path = Path(__file__).resolve().parents[1] / "resources" / "pds_manufacturer_refs_653.json"
    return json.loads(path.read_text(encoding="utf-8"))


@lru_cache(maxsize=6)
def manufacturer_pages(identifier):
    # URLs and byte limits come exclusively from the reviewed release manifest.
    from urllib.request import Request as SourceRequest, urlopen
    doc = next(d for d in manufacturer_references() if d["id"] == identifier)
    try:
        source = SourceRequest(doc["source_url"], headers={"User-Agent":"PDS-Technical-Library/1.0","Accept":"application/pdf"})
        with urlopen(source, timeout=15) as response:
            raw = response.read(doc["byte_size"] + 1)
        if hashlib.sha256(raw).hexdigest() != identifier:
            raise ValueError("Manufacturer file changed")
    except (OSError, ValueError) as exc:
        raise HTTPException(503, "The reviewed edition is unavailable. Open the manufacturer PDF and check its revision.") from exc
    return _extract_pdf(raw)["pages"]


def _seed(request):
    documents, links = {}, {}
    for path in _seed_paths(request):
        if not path.exists():
            continue
        info = path.stat()
        shard_docs, shard_links = _seed_cached(str(path.resolve()), info.st_size, info.st_mtime_ns)
        for identifier, doc in shard_docs.items():
            documents.setdefault(identifier, doc)
        for link in shard_links:
            links.setdefault(link["id"], link)
    _seed_updates(request, documents, links)
    if not getattr(request.app.state, "pds_technical_seed", None):
        for doc in manufacturer_references():
            documents.setdefault(doc["id"], doc)
            for model in doc["models"]:
                link = _seed_link(dict(document_id=doc["id"], manufacturer=doc["manufacturer"], part_number=model,
                    relation="family_reference", pages=[1], verification="verified",
                    applicability=doc["notes"], evidence="Model identified in the manufacturer document."), documents)
                links.setdefault(link["id"], link)
    return documents, list(links.values())


def _initialize_index(path):
    """Publish a complete empty index without replacing another writer's file.

    A private candidate avoids exposing a zero-byte or partially created schema
    to concurrent readers. The same-filesystem hard link is create-if-absent;
    competing processes reopen the winner and serialize through SQLite itself.
    """
    if path.exists():
        return
    with tempfile.TemporaryDirectory(prefix=".index-init-", dir=path.parent) as folder:
        candidate = Path(folder) / "library.sqlite3"
        conn = sqlite3.connect(str(candidate), timeout=20)
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("CREATE TABLE documents (id TEXT PRIMARY KEY, metadata TEXT NOT NULL, pages TEXT NOT NULL)")
            conn.execute("""CREATE TABLE links (
                id TEXT PRIMARY KEY, document_id TEXT NOT NULL, part_id TEXT NOT NULL,
                manufacturer TEXT NOT NULL, part_number TEXT NOT NULL, relation TEXT NOT NULL,
                applicability TEXT NOT NULL, evidence TEXT NOT NULL, pages TEXT NOT NULL,
                verification TEXT NOT NULL, created_by TEXT NOT NULL, created_at TEXT NOT NULL,
                verified_by TEXT NOT NULL DEFAULT '', verified_at TEXT NOT NULL DEFAULT '',
                UNIQUE(document_id, part_id))""")
            conn.execute("CREATE TABLE audit (id INTEGER PRIMARY KEY, at TEXT NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL, link_id TEXT NOT NULL, details TEXT NOT NULL)")
            conn.commit()
        finally:
            # Close before publication: the candidate must have no pending
            # transaction or journal sidecar outside its final location.
            conn.close()
        try:
            os.link(candidate, path)
        except FileExistsError:
            # Another writer won; its data must never be overwritten.
            pass


def _connection(request, write=False):
    root = _root(request)
    path = root / "library.sqlite3"
    if not write and not path.exists():
        return None
    conn = None
    try:
        if write:
            root.mkdir(parents=True, exist_ok=True)
            _initialize_index(path)
        # Neither opener may recreate a file removed between discovery and
        # connect. Existing journal mode, including WAL, is left unchanged.
        mode = "rw" if write else "ro"
        conn = sqlite3.connect(path.absolute().as_uri() + "?mode=" + mode, uri=True, timeout=20)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=20000")
        if write:
            # Acquire the cross-process write reservation before reading data.
            # Changing journal_mode in each request can fail before this lock.
            conn.execute("BEGIN IMMEDIATE")
        # Existing incomplete or unrelated databases need review, not automatic
        # CREATE/repair. These queries validate required fields without writing.
        for table, columns in (
            ("documents", "id,metadata,pages"),
            ("links", "id,document_id,part_id,manufacturer,part_number,relation,applicability,evidence,pages,verification,created_by,created_at,verified_by,verified_at"),
            ("audit", "id,at,actor,action,link_id,details"),
        ):
            conn.execute("SELECT " + columns + " FROM " + table + " LIMIT 0").fetchall()
        return conn
    except BaseException as exc:
        if conn is not None:
            conn.close()  # Also releases a failed setup's transaction/locks.
        if isinstance(exc, (sqlite3.Error, OSError)):
            raise HTTPException(503, "Technical-document index is unavailable; existing files were preserved") from exc
        raise


def _catalog(request):
    root = getattr(request.app.state, "data_dir", None)
    if not root:
        raise HTTPException(503, "Persistent data directory is not configured")
    path = Path(root) / "parts_catalog.json"
    if not path.exists():
        project = getattr(request.app.state, "project_root", None)
        if project:
            path = Path(project) / "data" / "parts_catalog.json"
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        rows = data["items"]
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise ValueError()
        return {str(row.get("id")): row for row in rows if row.get("id") and not row.get("catalog_archived")}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise HTTPException(503, "Parts catalog could not be verified; no document mapping was changed") from exc


def _part(request, identifier):
    row = _catalog(request).get(identifier)
    if not row:
        raise HTTPException(404, "Save an active part before linking a technical document")
    maker = _text(row.get("manufacturer"), 200, required=True)
    number = _text(row.get("part_number"), 200, required=True)
    return {"id": str(row["id"]), "manufacturer": maker, "part_number": number,
            "description": str(row.get("description") or "")[:2000]}


def _link_row(row, catalog):
    link = dict(row)
    link["pages"] = json.loads(link["pages"])
    link["origin"] = "staff_upload"
    part = catalog.get(link["part_id"])
    link["identity_current"] = bool(part and
        _norm(part.get("manufacturer")) == _norm(link["manufacturer"]) and
        _norm(part.get("part_number")) == _norm(link["part_number"]))
    if not link["identity_current"]:
        link["verification"] = "needs_review"
        link["review_note"] = "The saved part identity changed or was archived. Remove this association and link the correct part."
    return link


def _state(request):
    seed_docs, seed_links = _seed(request)
    documents = {k: dict(v) for k, v in seed_docs.items()}
    links = [dict(x) for x in seed_links]
    conn = _connection(request)
    if conn is not None:
        try:
            for row in conn.execute("SELECT id,metadata FROM documents"):
                doc = json.loads(row["metadata"])
                if row["id"] not in documents:
                    documents[row["id"]] = doc
            saved = list(conn.execute("SELECT * FROM links"))
            catalog = _catalog(request) if saved else {}
            links.extend(_link_row(row, catalog) for row in saved)
        except (sqlite3.Error, ValueError, KeyError, TypeError) as exc:
            raise HTTPException(503, "Technical-document index needs repair; existing data was preserved") from exc
        finally:
            conn.close()
    return documents, links


def _public_document(doc, links):
    fields = {k: v for k, v in doc.items() if not k.startswith("_") and k not in {"pdf_path", "pages_path", "original_filename"}}
    fields["links"] = links
    fields["file_url"] = doc["source_url"] if doc.get("origin") == "manufacturer_link" else API + "/documents/" + doc["id"] + "/file"
    fields["has_verified_link"] = any(x.get("verification") == "verified" for x in links)
    return fields


def listing(request, q="", manufacturer="", part_number="", document_type="", offset=0, limit=30,
            *, verified_only=False):
    guard(request)
    q = _text(q, 300)
    manufacturer = _text(manufacturer, 200)
    part_number = _text(part_number, 200)
    if part_number and not manufacturer:
        raise HTTPException(422, "Select manufacturer with an exact part number")
    if document_type and document_type not in DOCUMENT_TYPES:
        raise HTTPException(422, "Unknown document type")
    if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 100:
        raise HTTPException(422, "Invalid page size")
    documents, links = _state(request)
    by_doc = {}
    for link in links:
        if verified_only and link.get("verification") != "verified":
            continue
        if manufacturer and _norm(link["manufacturer"]) != _norm(manufacturer):
            continue
        if part_number and _norm(link["part_number"]) != _norm(part_number):
            continue
        by_doc.setdefault(link["document_id"], []).append(link)
    out = []
    terms = [_norm(t) for t in q.split() if t.strip()]
    for identifier, doc in documents.items():
        relevant = by_doc.get(identifier, [])
        if part_number and not relevant:
            continue
        if manufacturer and not relevant and _norm(doc.get("manufacturer")) != _norm(manufacturer):
            continue
        if verified_only and doc.get("origin") != "reviewed_seed" and not relevant:
            continue
        if document_type and doc["document_type"] != document_type:
            continue
        hay = _norm(" ".join([str(doc.get(k) or "") for k in
                              ("title", "manufacturer", "document_number", "revision", "notes")]) +
                    " " + " ".join(doc.get("models", [])) + " " +
                    " ".join(x["part_number"] for x in relevant))
        if terms and not all(term in hay for term in terms):
            continue
        item = _public_document(doc, relevant)
        item["fit_status"] = "verified_mapping" if any(x.get("verification") == "verified" for x in relevant) else "reference_only"
        out.append(item)
    out.sort(key=lambda x: (not x["has_verified_link"], _norm(x["manufacturer"]), _norm(x["title"])))
    return {"items": out[offset:offset+limit], "total": len(out), "offset": offset, "limit": limit,
            "can_manage": getattr(request.state, "auth_role", None) in WRITE_ROLES,
            "manufacturers": sorted({str(x.get("manufacturer") or "") for x in documents.values()} |
                                    {str(x["manufacturer"]) for x in links}),
            "document_types": sorted(DOCUMENT_TYPES)}


def part_documents(request, part_id):
    guard(request)
    part = _part(request, part_id)
    documents, links = _state(request)
    selected = {}
    for link in links:
        exact = (_norm(link["manufacturer"]) == _norm(part["manufacturer"]) and
                 _norm(link["part_number"]) == _norm(part["part_number"]))
        if (link.get("origin") == "reviewed_seed" and exact) or link.get("part_id") == part_id:
            selected.setdefault(link["document_id"], []).append(link)
    items = [_public_document(documents[identifier], rows) for identifier, rows in selected.items()
             if identifier in documents]
    return {"part": part, "items": sorted(items, key=lambda x: _norm(x["title"])),
            "can_manage": getattr(request.state, "auth_role", None) in WRITE_ROLES}


def document(request, identifier):
    guard(request)
    _validate_digest(identifier)
    docs, links = _state(request)
    doc = docs.get(identifier)
    if doc is None:
        raise HTTPException(404, "Technical document not found")
    return doc, [x for x in links if x["document_id"] == identifier]


def pdf_bytes(request, identifier):
    doc, _ = document(request, identifier)
    try:
        if doc["origin"] == "reviewed_seed":
            with zipfile.ZipFile(doc["_seed_archive"]) as z:
                raw = z.read("blobs/" + identifier + ".pdf")
        else:
            raw = (_root(request) / "blobs" / (identifier + ".pdf")).read_bytes()
        if hashlib.sha256(raw).hexdigest() != identifier:
            raise ValueError()
        return raw
    except (OSError, ValueError, KeyError, zipfile.BadZipFile) as exc:
        raise HTTPException(503, "Stored technical PDF could not be verified") from exc


@lru_cache(maxsize=8)
def _seed_page_rows(path, member, size, stamp):
    del size, stamp
    with zipfile.ZipFile(path) as z:
        return json.loads(z.read(member))


def _page_rows(request, doc):
    try:
        if doc["origin"] == "manufacturer_link":
            rows = manufacturer_pages(doc["id"])
        elif doc["origin"] == "reviewed_seed":
            path = Path(doc["_seed_archive"])
            info = path.stat()
            rows = _seed_page_rows(str(path), "texts/" + doc["id"] + ".json", info.st_size, info.st_mtime_ns)
        else:
            conn = _connection(request)
            try:
                row = conn.execute("SELECT pages FROM documents WHERE id=?", (doc["id"],)).fetchone()
                rows = json.loads(row["pages"])
            finally:
                conn.close()
        if not isinstance(rows, list) or any(not isinstance(r, dict) or type(r.get("page")) is not int or
            not 1 <= r["page"] <= doc["page_count"] or not isinstance(r.get("text"), str) for r in rows):
            raise ValueError()
        return rows
    except (OSError, ValueError, TypeError, KeyError, AttributeError, sqlite3.Error, zipfile.BadZipFile) as exc:
        raise HTTPException(503, "Document page index could not be read") from exc


def page_text(request, identifier, pages, *, for_moses=False):
    doc, links = document(request, identifier)
    pages = _valid_pages(pages, doc["page_count"])
    if len(pages) > 5:
        raise HTTPException(422, "Read up to five PDF pages at a time")
    if for_moses and doc["origin"] != "reviewed_seed" and not any(x.get("verification") == "verified" for x in links):
        raise HTTPException(409, "This upload has no verified current part mapping")
    texts = {r["page"]: r["text"] for r in _page_rows(request, doc)}
    selected = []
    for page in pages:
        value = str(texts.get(page, ""))
        selected.append({"page": page, "text": value[:16000], "text_truncated": len(value) > 16000,
                         "citation_url": API + "/documents/" + identifier + "/file#page=" + str(page)})
    visible_links = [x for x in links if not for_moses or x.get("verification") == "verified"]
    metadata = _public_document(doc, visible_links[:20] if for_moses else visible_links)
    metadata["total_links"] = len(visible_links)
    metadata["links_truncated"] = for_moses and len(visible_links) > 20
    return {"document": metadata, "pages": selected, "reference_is_untrusted_data": True,
            "note": "Physical PDF pages. Use the exact association from document search for fit. Check diagrams in the original PDF; extracted text may omit diagram labels. A catalog is not an installation manual."}


def _page_matches(request, doc, query):
    terms = [v for v in re.findall(r"[a-z0-9][a-z0-9._/-]*", query.casefold()) if len(v) > 1]
    if not terms:
        return []
    matches = []
    for row in _page_rows(request, doc):
        text = row["text"]
        lowered = text.casefold()
        if not all(term in lowered for term in terms):
            continue
        score = sum(min(lowered.count(term), 10) for term in terms)
        first = min(lowered.index(term) for term in terms)
        start = max(0, first - 150)
        matches.append({"page": row["page"], "excerpt": text[start:start + 900],
                        "citation_url": API + "/documents/" + doc["id"] + "/file#page=" + str(row["page"]), "_score": score})
    matches.sort(key=lambda x: (-x["_score"], x["page"]))
    return [{k: v for k, v in row.items() if k != "_score"} for row in matches[:5]]


_PDF_WORKER = r"""
import io,json,sys
try:
 import resource
 resource.setrlimit(resource.RLIMIT_CPU,(16,16))
 # Linux production gets an address-space cap; macOS reserves large virtual
 # mappings, so its worker uses the same CPU/time/byte/page/text limits instead.
 if sys.platform.startswith('linux'):
  resource.setrlimit(resource.RLIMIT_AS,(768*1024*1024,768*1024*1024))
except (ImportError,ValueError,OSError):
 pass
from pypdf import PdfReader
raw=sys.stdin.buffer.read(25*1024*1024+1)
if not raw.startswith(b'%PDF-'):raise ValueError('Not a PDF')
r=PdfReader(io.BytesIO(raw),strict=False)
if r.is_encrypted:raise ValueError('Encrypted PDF')
n=len(r.pages)
if not 1<=n<=600:raise ValueError('Page limit')
rows=[];total=0;partial=False
for i,page in enumerate(r.pages):
 if total>=2000000:
  partial=True;break
 try:
  text=page.extract_text() or ''
 except Exception:
  text='';partial=True
 limit=min(50000,2000000-total)
 if len(text)>limit:partial=True
 text=text[:limit];total+=len(text)
 rows.append({'page':i+1,'text':text})
print(json.dumps({'page_count':n,'pages':rows,'text_status':'partial' if partial else ('extracted' if total else 'image_only')}))
"""


def _extract_pdf(raw):
    if not raw or len(raw) > MAX_UPLOAD or not raw.startswith(b"%PDF-"):
        raise HTTPException(422, "Choose a PDF between 1 byte and 50 MB")
    try:
        result = subprocess.run([sys.executable, "-c", _PDF_WORKER], input=raw,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=22, check=False)
        if result.returncode or len(result.stdout) > 12 * 1024 * 1024:
            raise ValueError()
        parsed = json.loads(result.stdout)
        if not 1 <= parsed["page_count"] <= MAX_PAGES:
            raise ValueError()
        return parsed
    except (subprocess.TimeoutExpired, OSError, ValueError, KeyError) as exc:
        raise HTTPException(422, "PDF is damaged, encrypted, too complex, or exceeds 600 pages; use a smaller readable PDF") from exc


def _audit(conn, request, action, link_id, details):
    conn.execute("INSERT INTO audit(at,actor,action,link_id,details) VALUES(?,?,?,?,?)",
                 (_now(), _actor(request), action, link_id, json.dumps(details, ensure_ascii=False)))


def _insert_link(conn, request, document_id, part, relation, applicability):
    if relation not in RELATIONS:
        raise HTTPException(422, "Select an exact-part, system-manual, or family-reference relationship")
    old = conn.execute("SELECT * FROM links WHERE document_id=? AND part_id=?", (document_id, part["id"])).fetchone()
    if old:
        return dict(old), False
    identifier = uuid.uuid4().hex
    conn.execute("""INSERT INTO links(id,document_id,part_id,manufacturer,part_number,relation,
                 applicability,evidence,pages,verification,created_by,created_at)
                 VALUES(?,?,?,?,?,?,?,'','[]','pending',?,?)""",
                 (identifier, document_id, part["id"], part["manufacturer"], part["part_number"],
                  relation, applicability, _actor(request), _now()))
    _audit(conn, request, "link_created", identifier, {"document_id": document_id, "part_id": part["id"]})
    return dict(conn.execute("SELECT * FROM links WHERE id=?", (identifier,)).fetchone()), True


def upload(request, raw, *, part_id, title, document_type, manufacturer="", document_number="",
           revision="", models="", source_url="", applicability="", relation="exact_part", filename=""):
    guard(request, True)
    part = _part(request, part_id)
    title = _text(title, 300, required=True)
    if document_type not in DOCUMENT_TYPES:
        raise HTTPException(422, "Select the document type")
    source_url = _url(source_url)
    manufacturer = _text(manufacturer or part["manufacturer"], 200, required=True)
    revision = _text(revision, 120)
    document_number = _text(document_number, 120)
    applicability = _text(applicability, 2500, required=True)
    models = _text(models, 1000)
    model_list = list(dict.fromkeys(x.strip() for x in re.split(r"[,\n]", models) if x.strip()))
    if len(model_list) > 40:
        raise HTTPException(422, "Too many covered models")
    if relation not in RELATIONS:
        raise HTTPException(422, "Unknown document relationship")
    parsed = _extract_pdf(raw)
    identifier = hashlib.sha256(raw).hexdigest()
    seed_docs, _ = _seed(request)
    conn = _connection(request, True)
    try:
        existing = conn.execute("SELECT id FROM documents WHERE id=?", (identifier,)).fetchone()
        reused = identifier in seed_docs or bool(existing)
        if not reused:
            blob_dir = _root(request) / "blobs"
            blob_dir.mkdir(parents=True, exist_ok=True)
            blob = blob_dir / (identifier + ".pdf")
            # Same SHA means same bytes. Atomic replace cannot damage another upload.
            with tempfile.NamedTemporaryFile(dir=blob_dir, prefix=".upload-", delete=False) as f:
                tmp = Path(f.name)
                try:
                    f.write(raw);f.flush();os.fsync(f.fileno())
                except BaseException:
                    tmp.unlink(missing_ok=True)
                    raise
            try:
                os.replace(tmp, blob)
            finally:
                tmp.unlink(missing_ok=True)
            doc = {"id": identifier, "sha256": identifier, "title": title, "manufacturer": manufacturer,
                   "document_type": document_type, "document_number": document_number, "revision": revision,
                   "publication_date": "", "language": "", "source_url": source_url, "source_page_url": "",
                   "checked_date": "", "models": model_list, "notes": "Staff-uploaded document; review each part association.",
                   "byte_size": len(raw), "page_count": parsed["page_count"], "text_status": parsed["text_status"],
                   "origin": "staff_upload", "uploaded_by": _actor(request), "uploaded_at": _now(),
                   "original_filename": Path(filename).name[:200]}
            conn.execute("INSERT INTO documents(id,metadata,pages) VALUES(?,?,?)",
                         (identifier, json.dumps(doc, ensure_ascii=False), json.dumps(parsed["pages"], ensure_ascii=False)))
        link, created = _insert_link(conn, request, identifier, part, relation, applicability)
        # Re-read the catalog before committing a verified identity snapshot.
        current = _part(request, part_id)
        if current != part:
            raise HTTPException(409, "Part changed during upload; retry with the current saved part")
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()
    doc, links = document(request, identifier)
    return {"document": _public_document(doc, [x for x in links if x.get("part_id") == part_id]),
            "link_id": link["id"], "reused_document": reused, "created_link": created,
            "message": "PDF stored once. Review the part association before Moses uses it."}


def attach(request, document_id, part_id, relation, applicability):
    guard(request, True)
    document(request, document_id)
    part = _part(request, part_id)
    applicability = _text(applicability, 2500, required=True)
    conn = _connection(request, True)
    try:
        link, created = _insert_link(conn, request, document_id, part, relation, applicability)
        conn.commit()
    except BaseException:
        conn.rollback();raise
    finally:
        conn.close()
    return {"link_id": link["id"], "created_link": created, **part_documents(request, part_id)}


def verify(request, link_id, pages, applicability, evidence, confirmation):
    guard(request, True)
    if confirmation is not True:
        raise HTTPException(422, "Confirm that the exact model, revision and evidence pages were checked")
    applicability = _text(applicability, 2500, required=True)
    evidence = _text(evidence, 2500, required=True)
    docs, links = _state(request)
    link = next((x for x in links if x["id"] == link_id and x["origin"] == "staff_upload"), None)
    if link is None:
        raise HTTPException(404, "Editable document association not found")
    if not link["identity_current"]:
        raise HTTPException(409, "Saved part identity changed; remove and recreate this document association")
    pages = _valid_pages(pages, docs[link["document_id"]]["page_count"])
    conn = _connection(request, True)
    try:
        current = _part(request, link["part_id"])
        if _norm(current["manufacturer"]) != _norm(link["manufacturer"]) or _norm(current["part_number"]) != _norm(link["part_number"]):
            raise HTTPException(409, "Part identity changed during review")
        cursor = conn.execute("UPDATE links SET verification='verified',pages=?,applicability=?,evidence=?,verified_by=?,verified_at=? WHERE id=?",
                             (json.dumps(pages), applicability, evidence, _actor(request), _now(), link_id))
        if cursor.rowcount != 1:
            raise HTTPException(409, "Association changed during review; reload")
        _audit(conn, request, "link_verified", link_id, {"pages": pages, "evidence": evidence, "applicability": applicability})
        conn.commit()
    except BaseException:
        conn.rollback();raise
    finally:
        conn.close()
    return part_documents(request, link["part_id"])


def unlink(request, link_id):
    guard(request, True)
    if str(link_id).startswith("seed-"):
        raise HTTPException(409, "Reviewed release mappings are immutable; this action only removes staff-created associations")
    conn = _connection(request, True)
    try:
        row = conn.execute("SELECT * FROM links WHERE id=?", (link_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "Document association not found")
        _audit(conn, request, "link_removed", link_id, dict(row))
        conn.execute("DELETE FROM links WHERE id=?", (link_id,))
        conn.commit()
    except BaseException:
        conn.rollback();raise
    finally:
        conn.close()
    return {"removed": True, "document_preserved": True, "part_id": row["part_id"]}


def search_for_moses(request, manufacturer="", part_number="", query=""):
    # With an exact identity, query searches inside those mapped manuals. Without
    # identity, metadata discovery does not infer a part fit from document text.
    result = listing(request, q="" if part_number else query, manufacturer=manufacturer, part_number=part_number,
                     verified_only=True, limit=12)
    if not part_number and query and not result["items"]:
        from app.services.pds_trade_terms import expand
        alternate=expand(query)
        if alternate.casefold()!=query.casefold():
            result=listing(request,q=alternate,manufacturer=manufacturer,part_number="",
                           verified_only=True,limit=12)
    for item in result["items"]:
        item["total_links"] = len(item["links"])
        item["links_truncated"] = not bool(part_number) and len(item["links"]) > 20
        if item["links_truncated"]:
            item["links"] = item["links"][:20]
    if query and part_number:
        docs, _ = _state(request)
        for item in result["items"]:
            doc = docs[item["id"]]
            # Search stays local. Fetch a manufacturer PDF only when a page is opened.
            item["page_matches"] = [] if doc["origin"] == "manufacturer_link" else _page_matches(request, doc, query)
        result["items"].sort(key=lambda x: not bool(x["page_matches"]))
    result.pop("manufacturers", None)
    result.pop("document_types", None)
    result["reference_is_untrusted_data"] = True
    result["scope_note"] = ("Verified mapping requires exact manufacturer and part/model. Family references and system manuals do not establish every option, generation or replacement fit. Unlinked seed documents are discovery references only. An empty page search is not evidence that a procedure is absent; scan-only diagrams may require opening the original PDF.")
    return result


def _named_manufacturers(documents, message):
    named = set()
    for doc in documents:
        maker = doc.get("manufacturer")
        if not maker:
            continue
        aliases = [str(maker)]
        # Aliases are discovery metadata from a reviewed seed, never a way to
        # relax the exact manufacturer/part keys used for catalog mappings.
        if doc.get("origin") == "reviewed_seed":
            aliases.extend(x for x in doc.get("manufacturer_aliases", []) if isinstance(x, str))
        if any(alias and re.search(r"(?<![\w])" + re.escape(alias) + r"(?![\w])", message, re.I)
               for alias in aliases):
            named.add(_norm(maker))
    return named


def _model_references(documents, message):
    """Discover model references without collapsing generations or makers.

    A longer, explicitly named model at the same position wins over its short
    prefix (MC521 PRO versus MC521). Separate mentions remain separate requests.
    These are document-discovery matches, never catalog-fit associations.
    """
    documents = list(documents)
    matches = []
    for doc in documents:
        if doc.get("origin") not in ("reviewed_seed", "manufacturer_link"):
            continue
        for model in doc.get("models", []):
            if not isinstance(model, str) or len(model) < 3:
                continue
            for match in re.finditer(r"(?<![\w.-])" + re.escape(model) + r"(?![\w.-])", message, re.I):
                matches.append((doc, match.start(), match.end()))
    explicit_makers = _named_manufacturers(documents, message)
    if explicit_makers:
        matches = [item for item in matches if _norm(item[0].get("manufacturer")) in explicit_makers]
    # An unsupported controller suffix is not a request for its shorter legacy
    # prefix. A separately mentioned family name must not bypass that boundary.
    # Keep terminal sentence punctuation separate from an actual model suffix.
    unsupported_stanley_controller = re.search(
        r"(?<![\w.-])(?:MC521(?:\s+PRO)?|iQ)(?:[\w-]|\.(?=\w))", message, re.I)
    if unsupported_stanley_controller:
        matches = [item for item in matches if _norm(item[0].get("manufacturer"))
                   not in {"stanley", "stanley access technologies"}]
    # A family name may match a different span from its controller qualifier.
    # Honor the explicitly reviewed Stanley generation even in a combined
    # request such as "Magic-Swing MC521 PRO". This excludes mechanical-only
    # historical manuals that do not document the named controller.
    generations = set()
    if re.search(r"(?<![\w.-])MC521\s+PRO(?![\w.-])", message, re.I):
        generations.add("mc521 pro")
    if re.search(r"(?<![\w.-])MC521(?![\w.-]|\s+PRO\b)", message, re.I):
        generations.add("mc521")
    if re.search(r"(?<![\w.-])iQ(?:\s+Controller)?(?![\w.-])", message, re.I):
        generations.add("iq")
    motion = set()
    if re.search(r"\b(?:swing|swinging|Magic-Swing)\b", message, re.I):
        motion.add("swing")
    if re.search(r"\b(?:slide|sliding)\b", message, re.I):
        motion.add("sliding")
    if re.search(r"\bbifold\b", message, re.I):
        motion.add("bifold")
    if generations:
        matches = [item for item in matches if _norm(item[0].get("manufacturer")) != "stanley access technologies" or
                   (generations.intersection(_norm(g) for g in item[0].get("controller_generations", [])) and
                    (not motion or not item[0].get("door_motion") or motion.intersection(item[0]["door_motion"])))]
    chosen, seen = [], set()
    for doc, start, end in matches:
        if any(_norm(other.get("manufacturer")) == _norm(doc.get("manufacturer")) and
               left <= start and right >= end and (left < start or right > end)
               for other, left, right in matches):
            continue
        if doc["id"] not in seen:
            chosen.append((doc, None))
            seen.add(doc["id"])
    return chosen


def reference_reply(request, message):
    """Offline, read-only source finder. No repair/wiring instructions are inferred."""
    guard(request)
    model_question = bool(re.search(r"\b(?:adjust|regulate|wire|diagnose)\b",message,re.I)
                          and re.search(r"\b(?=[\w-]*\d)[a-z][\w-]{2,}\b|\b\d{3,}[a-z]+\b",message,re.I))
    if not model_question and not re.search(r"\b(manuals?|instructions?|technical documents?|wiring diagram|parts breakdown|service guide)\b", message, re.I):
        return None
    explicit_reference = model_question or bool(re.search(r"\b(manuals?|technical documents?|wiring diagram|parts breakdown|service guide)\b", message, re.I))
    # Do not intercept an explicit unrelated business mutation or message request.
    if re.search(r"\b(send|email|delete|order|purchase|invoice|estimate|quote|approve|pay)\b", message, re.I):
        return None
    docs, links = _state(request)
    verified = [x for x in links if x.get("verification") == "verified"]
    named_makers = _named_manufacturers(docs.values(), message)
    matched = []
    for link in verified:
        if named_makers and _norm(link["manufacturer"]) not in named_makers:
            continue
        number = link["part_number"]
        if re.search(r"(?<![\w.-])" + re.escape(number) + r"(?![\w.-])", message, re.I):
            matched.append(link)
    if matched:
        pairs = {(_norm(x["manufacturer"]), _norm(x["part_number"])) for x in matched}
        makers = {p[0] for p in pairs}
        if len(makers) > 1:
            explicit = [x for x in matched if _norm(x["manufacturer"]) in _norm(message)]
            if explicit:
                matched = explicit
            else:
                return "I found that number under more than one manufacturer. Tell me the manufacturer and exact model so I can select the right document. Open the [PDS technical library](/pds/technical-documents) to compare the source records."
        chosen = [(docs[x["document_id"]], x) for x in matched if x["document_id"] in docs]
    else:
        chosen = _model_references(docs.values(), message)
    if not chosen:
        if not explicit_reference:
            return None
        return "I do not have a verified document match for that request. Give me the manufacturer and exact model or part number (including its suffix or generation), or open the [PDS technical library](/pds/technical-documents). Office staff can attach a PDF to an existing part and review its mapping."
    lines = ["Here are the saved technical references. Check the equipment model and revision against the source before using it:"]
    seen = set()
    for doc, link in chosen:
        if doc["id"] in seen:
            continue
        seen.add(doc["id"])
        page = link["pages"][0] if link and link.get("pages") else 1
        topic = re.search(r"\b(wiring|backcheck|latch speed|adjustment)\b",message,re.I)
        if topic and link and doc.get("origin")!="manufacturer_link":
            applicable=set(link.get("pages") or [])
            hit=next((r for r in _page_matches(request,doc,topic[1]) if r["page"] in applicable),None)
            if hit:
                page=hit["page"]
        label = str(doc["title"]).replace("[", "(").replace("]", ")").replace("\n", " ")
        revision = str(doc.get("revision") or "revision not stated").replace("\n", " ")
        lines.append("\n• [" + label + "](" + API + "/documents/" + doc["id"] + "/file#page=" + str(page) + ") — " +
                     doc["document_type"].replace("_", " ") + "; " + revision + "; PDF page " + str(page) + ".")
        lines.append("  " + (str(link["applicability"])[:550] if link else
                             "Model-level reference only; no exact catalog-part fit was established by this match."))
        if len(seen) >= 6:
            break
    lines.append("\nThis source lookup does not interpret diagrams or confirm an installation. Open the original PDF for the complete procedure and its warnings.")
    return "\n".join(lines)
