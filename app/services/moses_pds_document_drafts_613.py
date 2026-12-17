"""Durable PDS working drafts. Never allocate numbers, send, order or post money.

Source builders re-read exact saved records; a handoff refuses changed evidence.
Updates use optimistic versions and process-safe locks, so a conversation retry
or two open editors cannot silently replace somebody else's work.
"""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import uuid

from fastapi import HTTPException
from app.services.pds_roles import can_view_prices

DOCUMENT_TYPES = frozenset(("estimate", "invoice", "purchase_order"))


def _guard(request):
    if not getattr(request.state, "auth_user", None):
        raise HTTPException(401, "Sign in to use Moses drafts")
    if (request.session.get("active_platform") != "pds" or not can_view_prices(request) or
            getattr(request.state, "auth_role", None) != "office_admin"):
        raise HTTPException(403, "PDS office-admin access required")


def _actor(request):
    user = request.state.auth_user
    if isinstance(user, dict):
        return str(user.get("id") or user.get("username") or user.get("email") or "office_admin")[:100]
    return str(user)[:100]


def _path(request):
    return Path(request.app.state.data_dir) / "moses_pds" / "document_drafts_613.json"


@contextmanager
def _lock(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a+b") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _hash(value):
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


def _read(path):
    if not path.exists():
        return []
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(rows, list) or len(rows) > 5000:
            raise ValueError("invalid root")
        ids = []
        for row in rows:
            if (not isinstance(row, dict) or not re.fullmatch(r"[a-f0-9]{32}", str(row.get("id", "")))
                    or row.get("document_type") not in DOCUMENT_TYPES
                    or type(row.get("version")) is not int or row["version"] < 1
                    or row.get("state") not in ("draft", "archived", "filed")
                    or not isinstance(row.get("details"), dict)
                    or not isinstance(row.get("built"), dict)):
                raise ValueError("invalid row")
            ids.append(row["id"])
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate draft identifiers")
        _json(rows)
        return rows
    except (OSError, ValueError, TypeError, UnicodeError) as exc:
        raise HTTPException(503, "Moses document draft storage needs review; no records were replaced") from exc


def _write(path, rows):
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with temporary.open("w", encoding="utf-8") as handle:
            handle.write(_json(rows) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        descriptor = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    finally:
        temporary.unlink(missing_ok=True)


def _now():
    return datetime.now(timezone.utc).isoformat()


def _job(request, job_id):
    if not isinstance(job_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", job_id):
        raise HTTPException(422, "Choose an exact saved PDS job")
    store = getattr(request.app.state, "calendar_store", None)
    if store is None:
        raise HTTPException(503, "PDS job records unavailable")
    try:
        source = getattr(store, "path", None)
        if source is not None:
            document = json.loads(Path(source).read_text(encoding="utf-8"))
            jobs = document.get("jobs") if isinstance(document, dict) else None
            if not isinstance(jobs, list) or any(not isinstance(item, dict) for item in jobs):
                raise ValueError("invalid job store")
            matches = [item for item in jobs if str(item.get("id") or "") == job_id]
            if len(matches) > 1:
                raise ValueError("duplicate job identifier")
            row = matches[0] if matches else None
        else:
            row = store.get_job(job_id)
    except (OSError, ValueError, TypeError) as exc:
        raise HTTPException(503, "PDS job could not be verified") from exc
    if not isinstance(row, dict) or str(row.get("id") or "") != job_id:
        raise HTTPException(404, "Saved PDS job not found")
    return row


def _details(details):
    if not isinstance(details, dict):
        raise HTTPException(422, "Draft details must be an object")
    try:
        encoded = _json(details)
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, "Draft details must contain finite, ordinary JSON values") from exc
    if len(encoded) > 24000:
        raise HTTPException(422, "Draft details are too large")
    return json.loads(encoded)


def _evidence(request):
    inputs = getattr(request.state, "moses_user_inputs", [])
    if isinstance(inputs, str):
        inputs = [inputs]
    return [value[:3000] for value in inputs[-12:] if isinstance(value, str)] if isinstance(inputs, list) else []


def _draft_job(request,kind,job_id):
    if kind=="purchase_order" and job_id=="":
        return None
    return _job(request,job_id)


def _build(request, document_type, job, details, evidence, human_details=None):
    previous = getattr(request.state, "moses_user_inputs", [])
    previous_human = getattr(request.state, "moses_document_human_details", {})
    request.state.moses_user_inputs = evidence
    request.state.moses_document_human_details = human_details or {}
    try:
        if document_type == "purchase_order":
            from app.services.moses_pds_po_sources_613 import build_purchase_order, build_stock_order
            result = build_stock_order(request, details) if job is None else build_purchase_order(request, job, details)
        else:
            from app.services.moses_pds_document_sources_613 import build_document
            result = build_document(request, job, document_type, details)
    finally:
        request.state.moses_user_inputs = previous
        request.state.moses_document_human_details = previous_human
    if (not isinstance(result, dict) or not isinstance(result.get("editor"), dict)
            or not isinstance(result.get("sources"), dict)
            or not isinstance(result.get("missing_fields"), list)):
        raise HTTPException(503, "Document sources could not be verified")
    _json(result)
    return deepcopy(result)


def _card(row):
    built = row["built"]
    editor = built["editor"]
    return {
        "id": row["id"], "version": row["version"], "document_type": row["document_type"],
        "state": row["state"], "job_id": row["job_id"],
        "job_number": str(editor.get("job_number") or editor.get("work_order_number") or ""),
        "customer": str(editor.get("customer") or ""),
        "summary": str(built.get("summary") or "Saved document draft")[:1200],
        "missing_fields": built["missing_fields"],
        "recommendations": built.get("recommendations", []),
        "created_by": row["created_by"], "created_at": row["created_at"],
        "updated_at": row["updated_at"], "numbered": row["state"] == "filed", "sent": False,
        "saved_document": deepcopy(row.get("saved_document")),
    }


def _public(row):
    return {**_card(row), "details": deepcopy(row["details"]), **deepcopy(row["built"])}


def _record_save(request, row):
    cards = getattr(request.state, "moses_document_drafts", None)
    if not isinstance(cards, list):
        cards = []
    cards = [card for card in cards if card.get("id") != row["id"]]
    cards.append(_card(row))
    request.state.moses_document_drafts = cards


def _find(rows, draft_id):
    if not isinstance(draft_id, str) or not re.fullmatch(r"[a-f0-9]{32}", draft_id):
        raise HTTPException(422, "Exact saved draft ID required")
    row = next((item for item in rows if item["id"] == draft_id), None)
    if row is None:
        raise HTTPException(404, "Saved Moses draft not found")
    return row


def _version(row, version):
    if type(version) is not int or version != row["version"]:
        raise HTTPException(409, "This draft changed. Open its latest saved version before editing")
    if row["state"] != "draft":
        raise HTTPException(409, "This draft was archived. Prepare a new draft to continue")


def prepare(request, document_type, job_id, details):
    _guard(request)
    if document_type not in DOCUMENT_TYPES:
        raise HTTPException(422, "Choose estimate, invoice or purchase_order")
    details = _details(details)
    evidence = _evidence(request)
    human_details = _details(getattr(request.state, "moses_document_human_details", {}) or {})
    actor = _actor(request)
    path = _path(request)
    with _lock(path):
        rows = _read(path)
        job = _draft_job(request,document_type,job_id)
        built = _build(request, document_type, job, details, evidence, human_details)
        fingerprint = _hash({"type": document_type, "job": job_id, "details": details,
                             "built": built, "actor": actor})
        duplicate = next((row for row in rows if row["state"] == "draft" and row.get("fingerprint") == fingerprint), None)
        if duplicate is not None:
            _record_save(request, duplicate)
            return {"workspace": "pds", "draft": _public(duplicate), "created": False,
                    "saved": True, "numbered": False, "sent": False}
        if len(rows) >= 5000:
            raise HTTPException(409, "Draft storage is full; contact the office administrator")
        now = _now()
        row = {"id": uuid.uuid4().hex, "version": 1, "document_type": document_type,
               "job_id": job_id, "state": "draft", "details": details, "built": built,
               "evidence": evidence, "human_details": human_details, "fingerprint": fingerprint,
               "source_digest": _hash(built["sources"]), "created_by": actor,
               "updated_by": actor, "created_at": now, "updated_at": now}
        rows.append(row)
        _write(path, rows)
        _record_save(request, row)
        return {"workspace": "pds", "draft": _public(row), "created": True,
                "saved": True, "numbered": False, "sent": False}


def list_drafts(request):
    _guard(request)
    path = _path(request)
    with _lock(path):
        rows = _read(path)
    from app.services.pds_document_queue import active_draft, job_index
    rows=[row for row in rows if row["state"]=="draft"]
    jobs = job_index(request,rows) if rows else {}
    active = sorted((row for row in rows if row["state"] == "draft" and active_draft(jobs.get(str(row["job_id"])),row)),
                    key=lambda row: row["updated_at"], reverse=True)
    return {"workspace": "pds", "items": [_card(row) for row in active[:100]],
            "count": len(active), "limit": 100, "read_only": True}


def get_draft(request, draft_id):
    _guard(request)
    path = _path(request)
    with _lock(path):
        row = _find(_read(path), draft_id)
        public = _public(row)
        if row["state"] == "filed":
            public["saved_document"] = _saved_document(request, row, row["saved_document"]["id"])
        return {"workspace": "pds", "draft": public, "read_only": True}


def update_draft(request, draft_id, version, details):
    _guard(request)
    patch = _details(details)
    path = _path(request)
    with _lock(path):
        rows = _read(path)
        row = _find(rows, draft_id)
        _version(row, version)
        merged = _details({**row["details"], **patch})
        evidence = (row.get("evidence", []) + _evidence(request))[-24:]
        human_details = {key: value for key, value in row.get("human_details", {}).items() if key not in patch}
        human_details.update(_details(getattr(request.state, "moses_document_human_details", {}) or {}))
        job = _draft_job(request,row["document_type"],row["job_id"])
        built = _build(request, row["document_type"], job, merged, evidence, human_details)
        row.update(details=merged, built=built, evidence=evidence, version=row["version"] + 1,
                   human_details=human_details, updated_at=_now(), updated_by=_actor(request), source_digest=_hash(built["sources"]))
        row["fingerprint"] = _hash({"type": row["document_type"], "job": row["job_id"],
                                    "details": merged, "built": built, "actor": row["created_by"]})
        _write(path, rows)
        _record_save(request, row)
        return {"workspace": "pds", "draft": _public(row), "saved": True,
                "numbered": False, "sent": False}


def handoff(request, draft_id):
    _guard(request)
    path = _path(request)
    with _lock(path):
        row = _find(_read(path), draft_id)
        _version(row, row["version"])
        job = _draft_job(request,row["document_type"],row["job_id"])
        from app.services.pds_document_queue import active_draft
        if not active_draft(job,row):
            raise HTTPException(409,"Job Flow has already advanced this work. Open the current ticket.")
        current = _build(request, row["document_type"], job, row["details"], row.get("evidence", []), row.get("human_details", {}))
        if _hash(current["sources"]) != row["source_digest"] or _hash(current["editor"]) != _hash(row["built"]["editor"]):
            raise HTTPException(409, "Job, parts, pricing or supplier information changed. Ask Moses to refresh this draft before opening the generator")
        return {"workspace": "pds", "verified": True, "draft_id": row["id"],
                "version": row["version"], "document_type": row["document_type"],
                "job_id": row["job_id"], **deepcopy(current),
                "numbered": False, "sent": False,
                "note": "Review and finish this draft in the generator. Saving and sending remain separate actions."}


def archive_draft(request, draft_id, version):
    _guard(request)
    path = _path(request)
    with _lock(path):
        rows = _read(path)
        row = _find(rows, draft_id)
        _version(row, version)
        row.update(state="archived", version=row["version"] + 1,
                   updated_at=_now(), updated_by=_actor(request))
        _write(path, rows)
    return {"workspace": "pds", "draft": _card(row), "archived": True,
            "note": "Working draft archived. Jobs, issued documents and orders were not changed."}


def _saved_document(request, row, document_id):
    if not isinstance(document_id, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,200}", document_id):
        raise HTTPException(422, "Choose the exact saved document identifier")
    if row["document_type"] == "purchase_order":
        source = Path(request.app.state.data_dir) / "pds_purchase_orders" / "records.json"
        try:
            records = json.loads(source.read_text(encoding="utf-8"))
            if not isinstance(records, list) or any(not isinstance(item, dict) for item in records):
                raise ValueError("invalid purchase orders")
        except (OSError, ValueError, UnicodeError) as exc:
            raise HTTPException(503, "Saved purchase order could not be verified") from exc
        matches = [item for item in records if item.get("id") == document_id]
        record = matches[0] if len(matches) == 1 else None
        number = record.get("po_number") if record else None
    else:
        store = getattr(request.app.state, "documents_store", None)
        if store is None:
            raise HTTPException(503, "Saved document index unavailable")
        try:
            record = store.get_document(document_id)
        except (OSError, ValueError, TypeError) as exc:
            raise HTTPException(503, "Saved document could not be verified") from exc
        if isinstance(record, dict) and record.get("type") != row["document_type"]:
            record = None
        number = record.get("number") if record else None
    if not isinstance(record, dict) or record.get("job_id") != row["job_id"] or not number:
        raise HTTPException(409, "The saved document does not match this draft’s job and document type")
    return {"id": document_id, "number": str(number), "document_type": row["document_type"],
            "job_id": row["job_id"], "verified": True,
            "note": "Document saved in the existing generator. Sending, payment and fulfillment are separate."}


def link_saved_document(request, draft_id, version, document_id):
    """UI calls after a successful generator save; no model tool issues a document."""
    _guard(request)
    path = _path(request)
    with _lock(path):
        rows = _read(path)
        row = _find(rows, draft_id)
        if row["state"] == "filed" and (row.get("saved_document") or {}).get("id") == document_id:
            verified = _saved_document(request, row, document_id)
            return {"saved_document": verified, "draft": _card(row), "duplicate": True}
        _version(row, version)
        verified = _saved_document(request, row, document_id)
        row.update(state="filed", saved_document=verified, version=version + 1,
                   updated_at=_now(), updated_by=_actor(request))
        _write(path, rows)
    return {"saved_document": verified, "draft": _card(row), "duplicate": False}


def issue_chat_estimate(request, draft_id, version, command_id):
    """A confirmed, owner-bound chat turn can file exactly its reviewed draft."""
    from app.routers.documents import DocCreate, _document_permission
    from app.services.pds_sick_leave import office_today
    _guard(request)
    _document_permission(request, None, "estimate")
    path = _path(request)
    with _lock(path):
        rows = _read(path)
        row = _find(rows, draft_id)
        if row["document_type"] != "estimate" or row["created_by"] != _actor(request):
            raise HTTPException(403, "This is not your estimate draft")
        if row["state"] == "filed" and row.get("issue_command") == command_id:
            return _saved_document(request, row, row["saved_document"]["id"])
        _version(row, version)
        job = _draft_job(request,row["document_type"],row["job_id"])
        from app.services.pds_document_queue import active_draft
        if not active_draft(job,row):
            raise HTTPException(409,"Job Flow has already advanced this work. Open the current ticket.")
        current = _build(request, "estimate", job, row["details"], row.get("evidence", []), row.get("human_details", {}))
        if (current["missing_fields"] or _hash(current["sources"]) != row["source_digest"]
                or _hash(current["editor"]) != _hash(row["built"]["editor"])):
            raise HTTPException(409, "Job, parts or pricing changed. Review the estimate again.")
        payload = DocCreate(**current["editor"], date=office_today().isoformat()).model_dump()
        doc = request.app.state.documents_store.create_pdf("estimate", payload, command_id=command_id)
        verified = _saved_document(request, row, doc["filename"])
        row.update(state="filed",saved_document=verified,version=version+1,updated_at=_now(),
                   updated_by=_actor(request),issue_command=command_id)
        _write(path,rows)
        return verified
