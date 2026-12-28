"""Review a customer PO reply against the saved job, invoice and current PDF.

The inbox is the source of the review. Reading suggestions creates no jobs,
expenses, send intents or upload receipts. Only an explicit decision links
an email and changes a PO. Portal acceptance is a separate office action.
"""

from collections import defaultdict
from contextlib import closing, contextmanager
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile

from fastapi import HTTPException

from app.services import moses_pds_document_email as mail, pds_center_access as access
from app.services import pds_document_locks, pds_invoice_card, pds_moses_batch as board
from app.services import pds_po_replies as replies
from app.services.file_transaction import atomic_write_text, file_transaction
from app.services.job_history import editor_fields
from app.services.pds_document_queue import job_index


def _check(ok, message="The PO review changed. Refresh the Draft Board and review the current reply."):
    if not ok:
        raise HTTPException(409, message)


def _actions(request):
    """Recover unfinished uploads even after the original inbox thread is filed."""
    path = Path(request.app.state.data_dir) / "moses_intake.sqlite3"
    if not path.is_file():
        return []
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=3)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cases'").fetchone():
            return []
        result = []
        for (raw,) in db.execute(
            "SELECT data FROM cases WHERE data LIKE '%invoice_po_action%' ORDER BY rowid DESC"
        ):
            case = json.loads(raw)
            action = case.get("invoice_po_action")
            if action and action.get("decision") == "apply":
                result.append((case, action))
        return result


def _pdf(store, doc):
    path = store.dir / doc["filename"]
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 32 * 1024 * 1024:
        return ""
    with path.open("rb") as f:
        if not f.read(5).startswith(b"%PDF-"):
            return ""
        f.seek(0)
        return hashlib.file_digest(f, "sha256").hexdigest()


def _same(a, b):
    return " ".join(str(a or "").split()).casefold() == " ".join(str(b or "").split()).casefold()


def _resolve(request, item, docs, jobs, receipts):
    number = item["number"]
    doc = docs[number][0] if len(docs[number]) == 1 else {}
    job = jobs.get(item.get("job_id")) or {}
    if not (
        re.fullmatch(r"JS[0-9]{5,}", number)
        and doc.get("filename") == number + ".pdf"
        and job.get("id")
        and doc.get("job_id") == job["id"]
        and (job.get("platform") or job.get("workspace") or "pds") == "pds"
        and (doc.get("platform") or doc.get("workspace") or "pds") == "pds"
        and (not doc.get("job_number") or doc["job_number"] == job.get("job_number"))
        and _same(doc.get("customer"), job.get("customer") or job.get("customer_name"))
        and (
            not doc.get("customer_id")
            or not job.get("customer_id")
            or doc["customer_id"] == job["customer_id"]
        )
    ):
        return "Check the saved job and invoice link in Moses Center."
    if str(job.get("status") or "").lower() in {"canceled", "cancelled", "void", "voided"} or job.get(
        "deleted_at"
    ):
        return "The job is no longer active. Check Job Flow."
    if job.get("invoice_number") and not _same(job["invoice_number"], number):
        return "Another invoice is listed on this ticket. Verify the job before changing its PO."
    store = request.app.state.documents_store
    digest = _pdf(store, doc)
    if not digest:
        return "The original invoice PDF is unavailable. Check the saved document."
    events = receipts.get("invoice/" + number, [])
    amount = pds_invoice_card.summary(doc).get("amount")
    item.update(
        job_number=job.get("job_number", ""),
        customer=doc["customer"],
        address=job.get("address", ""),
        current_po=doc.get("po_number") or "",
        job_po=job.get("po_number") or "",
        invoice_amount=amount,
        upload_version=board.signature(doc),
        digest=digest,
        ticket_stamp=board.signature(job),
        upload_stamp=board.signature(events),
    )
    if item.get("status") == "reupload":
        if (
            item["upload_version"] != item["approved_version"]
            or digest != item["approved_digest"]
            or (item["current_po"] != item["po_number"] or item["job_po"] != item["po_number"])
        ):
            return "The invoice or PO changed after review. Check the new version before uploading."
    else:
        notes = []
        if item.get("warning"):
            notes.append(item["warning"])
        if item["job_po"] and not _same(item["job_po"], item["current_po"]):
            notes.append("The job PO and printed invoice PO differ. Check both before replacing them.")
        if item.get("amount") and amount and Decimal(item["amount"]) != Decimal(amount):
            notes.append(
                "The customer amount differs from the invoice total. Check the PO coverage. Charges will stay unchanged."
            )
        if not item.get("po_number"):
            notes.append(
                "Enter the PO from the original reply or use the current number if only the limit changed."
            )
        item["warning"] = " ".join(notes)
    return pds_document_locks.edit_hold(request, doc)


def reviews(request):
    access.require(request)
    try:
        return _reviews(request)
    except (sqlite3.Error, OSError, ValueError, TypeError, KeyError, AttributeError, ArithmeticError) as exc:
        raise HTTPException(
            503, "PO review unavailable. Check the original email and the saved invoice."
        ) from exc


def _reviews(request):
    fresh = replies.candidates(request)
    actions = _actions(request)
    if not fresh and not actions:
        return []
    docs = defaultdict(list)
    for doc in request.app.state.documents_store.list_indexed_documents():
        if doc.get("type") == "invoice":
            docs[doc["number"]].append(doc)
    jobs = job_index(request)
    receipts = board.read_packet(board.upload_log(request))
    latest, pending = {}, []
    for case, action in sorted(actions, key=lambda pair: pair[1]["at"], reverse=True):
        number = action["number"]
        if number in latest:
            continue
        latest[number] = replies._stamp(action["received_at"])
        if action.get("closed_at"):
            continue
        events = receipts.get("invoice/" + number, [])
        if any(
            e.get("uploaded")
            and e.get("method", "upload") == "upload"
            and e.get("version") == action["approved_version"]
            for e in events[action["receipt_start"] :]
        ):
            continue
        if case.get("state") in ("Trash", "Denied") or case.get("job_id") != action["job_id"]:
            continue
        pending.append(dict(action, id=case["id"], version=case["version"], status="reupload", warning=""))
    output, seen = [], set()
    # Do not allow an old response to overwrite a newer reviewed purchase order.
    for item in fresh + pending:
        number = item.get("number")
        item.setdefault("current_po", "")
        item.setdefault("status", "review" if number else "unmatched")
        item["blocked"] = ""
        if number:
            if (
                item["status"] == "review"
                and number in latest
                and replies._stamp(item["received_at"]) <= latest[number]
            ):
                continue
            if number in seen:
                # Show the latest reply instead of an obsolete reupload. It
                # resurfaces if the newer suggestion is dismissed.
                if item["status"] == "reupload":
                    continue
                item["blocked"] = "There is a newer response to review for this invoice."
            else:
                item["blocked"] = _resolve(request, item, docs, jobs, receipts)
            seen.add(number)
        item["revision"] = board.signature(item)
        output.append(item)
    return output


@contextmanager
def _restore_on_failure(paths):
    """Keep byte-identical recovery copies under the same locks as the writers."""
    with tempfile.TemporaryDirectory(dir=paths[0].parent) as folder:
        snapshots = []
        for i, path in enumerate(paths):
            saved = Path(folder) / str(i)
            os.link(path, saved)
            snapshots.append((saved, path))
        try:
            yield
        except Exception:
            for saved, path in reversed(snapshots):
                os.replace(saved, path)
            raise


def _record(db, case, actor, action, text):
    case.update(invoice_po_action=action, version=case["version"] + 1)
    case.setdefault("history", []).append(
        dict(at=action["at"], actor=actor.get("name") or actor["id"], action=text)
    )
    changed = db.execute("UPDATE cases SET data=? WHERE id=?", (json.dumps(case), case["id"]))
    _check(changed.rowcount == 1)
    db.commit()


def decide(request, ident, payload):
    from app.routers.pds_moses_center import database

    actor = access.require(request)
    store = request.app.state.documents_store
    calendar = request.app.state.calendar_store
    upload_path = board.upload_log(request)
    try:
        with (
            database(request) as db,
            mail._locked(mail._file(request)),
            file_transaction(store.index_path),
            file_transaction(calendar.path),
            file_transaction(upload_path),
        ):
            db.execute("BEGIN IMMEDIATE")
            item = next((r for r in reviews(request) if r["id"] == ident), None)
            _check(item and item["revision"] == payload.revision)
            case = json.loads(db.execute("SELECT data FROM cases WHERE id=?", (ident,)).fetchone()[0])
            _check(case["version"] == item["version"])
            action = dict(decision=payload.decision, at=mail._now(), by=actor["id"])
            if payload.decision == "dismiss":
                if item["status"] == "reupload":
                    _check(item.get("blocked"), "Confirm the portal upload separately.")
                    prior = case["invoice_po_action"]
                    prior.update(closed_at=action["at"], closed_by=actor["id"])
                    _record(
                        db, case, actor, prior, "Set aside an outdated PO reminder. No upload was recorded."
                    )
                else:
                    _record(db, case, actor, action, "Set aside this PO suggestion on the Draft Board.")
                return {"dismissed": True}
            _check(
                item["status"] == "review" and item["number"] and not item["blocked"],
                item.get("blocked") or "Confirm the correct job and invoice in Moses Center.",
            )
            po = payload.po_number.strip()
            if (
                not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9 ._/#&()-]{0,79}", po)
                or po.lower() in {"n/a", "na", "none", "tbd", "pending", "unknown"}
                or re.fullmatch(r"JS\d{5,}", po, re.I)
            ):
                raise HTTPException(422, "Check the customer purchase order number.")
            _check(
                payload.verified or (not item["warning"] and po == item["po_number"]),
                "Confirm the PO and amount against the original reply before updating.",
            )
            number, job_id = item["number"], item["job_id"]
            _check(not case.get("job_id") or case["job_id"] == job_id)
            doc = store.get_document(number + ".pdf")
            _check(board.signature(doc) == item["upload_version"] and _pdf(store, doc) == item["digest"])
            receipts = board.read_packet(upload_path)
            events = receipts.setdefault("invoice/" + number, [])
            _check(
                not events
                or not events[-1].get("uploaded")
                or events[-1]["version"] != item["upload_version"]
                or events[-1].get("method", "upload") == "upload",
                "Review the existing email delivery first.",
            )
            changes = [store.index_path, store.dir / doc["filename"], calendar.path]
            if upload_path.exists():
                changes.append(upload_path)
            with _restore_on_failure(changes):
                if po != item["current_po"]:
                    store.update_document(
                        doc["filename"], {"po_number": po, "expected_updated_at": doc.get("updated_at")}
                    )
                    saved = store.get_document(doc["filename"])
                    _check(
                        all(
                            saved.get(k) == value
                            for k, value in doc.items()
                            if k not in ("updated_at", "po_number", "path")
                        ),
                        "The invoice needs additional edits. Open the full invoice before continuing.",
                    )
                    doc = saved
                if po != item["job_po"]:
                    calendar.update_job(
                        job_id, {**editor_fields(request), "po_number": po, "customer_po_confirmed": po}
                    )
                version = board.signature(doc)
                digest = _pdf(store, doc)
                _check(digest and doc["po_number"] == po)
                # A higher authorized limit may leave the PO number and PDF unchanged.
                # Preserve the prior receipt and require fresh portal confirmation.
                if events and events[-1]["version"] == version and events[-1].get("uploaded"):
                    events.append(
                        dict(
                            version=version,
                            uploaded=False,
                            method="upload",
                            by=board.actor(request),
                            at=action["at"],
                            reason="Customer PO revision",
                            case_id=ident,
                        )
                    )
                    atomic_write_text(upload_path, json.dumps(receipts))
                action.update(
                    {
                        k: item.get(k, "")
                        for k in (
                            "number",
                            "job_id",
                            "job_number",
                            "invoice_reference",
                            "customer",
                            "sender",
                            "subject",
                            "received_at",
                            "amount",
                            "evidence",
                            "files",
                        )
                    }
                )
                action.update(
                    po_number=po,
                    prior_po=item["current_po"],
                    prior_job_po=item["job_po"],
                    approved_version=version,
                    approved_digest=digest,
                    receipt_start=len(events),
                )
                case.update(
                    job_id=job_id, job_number=item["job_number"], po_number=po, invoice_number=number
                )
                _record(
                    db,
                    case,
                    actor,
                    action,
                    f"Reviewed customer PO {po} for invoice {number} on job {item['job_number']}.",
                )
                return dict(
                    number=number,
                    job_id=job_id,
                    kind="invoice",
                    customer=doc["customer"],
                    po_number=po,
                    upload_version=version,
                    reply_id=ident,
                )
    except (sqlite3.Error, OSError, ValueError, KeyError, TypeError) as exc:
        raise HTTPException(
            409, "PO update could not be saved. Refresh the board and check the current invoice."
        ) from exc
