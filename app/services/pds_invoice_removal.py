"""Office-initiated local removal of an exact saved or recovered PDS invoice."""
import json
import re
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path

from fastapi import HTTPException

from app.services import pds_desktop_posting as posting
from app.services import pds_qbwc, pds_quickbooks_bridge as qb, pds_quickbooks_numbering as numbering
from app.services.pds_supplier_archive import write_guard
from app.routers import accounting_ledger
from app.services.file_transaction import atomic_write_text, file_transaction


def remove(request, filename, displayed_at="", *, reconciled=False):
    if not re.fullmatch(r"JS[0-9]+\.pdf", filename, re.I):
        raise HTTPException(422, "Select the saved invoice by its exact filename.")
    store = request.app.state.documents_store
    calendar = request.app.state.calendar_store
    number = Path(filename).stem.upper()
    key = "invoice:" + number
    source = store.dir / filename
    archive = store.index_path.parent / "pds_retired_documents" / "office" / filename
    with ExitStack() as locks:
        # Desktop operations take the profile lock before any supplier/catalog guard.
        locks.enter_context(file_transaction(pds_qbwc._path(request)))
        locks.enter_context(write_guard(request, "pds"))
        for path in (qb._ledger_path(request), numbering._links_path(request), store.index_path, calendar.path):
            locks.enter_context(file_transaction(path))
        index = json.loads(store.index_path.read_text())
        saved = [doc for doc in index["items"] if doc.get("filename") == filename]
        if len(saved) > 1 or any(doc.get("type") != "invoice" or str(doc.get("number")).upper() != number for doc in saved):
            raise HTTPException(409, "The invoice identity needs office review.")
        if any(str(doc.get("number")).upper() == number and doc.get("filename") != filename for doc in index["items"]):
            raise HTTPException(409, "More than one saved document has this number.")
        if not saved and not source.is_file() and not archive.exists():
            raise HTTPException(404, "Invoice unavailable. Refresh Saved Invoices.")
        if displayed_at and (saved or source.is_file()):
            stamp = (saved[0].get("updated_at") or saved[0].get("created_at") or "") if saved else (
                datetime.fromtimestamp(source.stat().st_mtime, timezone.utc).isoformat())
            if stamp != displayed_at:
                raise HTTPException(409, "This invoice changed. Refresh it before deleting.")
        payments = accounting_ledger.load(accounting_ledger.path(request, "pds", "payments"))
        if any(p.get("direction") == "received" and str(p.get("reference_id") or "").strip().upper() == number
               for p in payments):
            raise HTTPException(409, "A received payment references this invoice. Reconcile the payment before deleting.")
        record = qb._load(pds_qbwc._path(request))["items"]
        post = qb._load(posting.journal(request))["items"].get(key, {})
        check = record.get("number_checks", {}).get(key, {})
        if not reconciled and (key in numbering._references(request) or post.get("state") == "created"):
            raise HTTPException(409, "This invoice is linked to QuickBooks. Review the transaction in QuickBooks Desktop.")
        if post and post.get("state") not in {"cancelled", "blocked"} and not (reconciled and post["state"] == "created"):
            raise HTTPException(409, "Review posting activity first. Cancel an unsent posting or reconcile its QuickBooks result.")
        if check and not reconciled and not (check.get("state") == "review" and check.get("no_rows") is True):
            raise HTTPException(409, "Finish or reconcile the QuickBooks number check before deleting this invoice.")
        handoff_path = qb._ledger_path(request)
        handoffs = qb._load(handoff_path)
        archive.mkdir(parents=True, exist_ok=True)
        receipt = archive / "removal.json"
        if not receipt.exists():
            who = getattr(request.state, "auth_user", {}) or {}
            atomic_write_text(receipt, json.dumps(dict(document=saved[0] if saved else {},
                filename=filename, handoff=handoffs["items"].get(number), removed_by=who.get("id"),
                removed_at=datetime.now(timezone.utc).isoformat())))
        doc = json.loads(receipt.read_text())["document"]
        if saved and saved[0] != doc:
            raise HTTPException(409, "This invoice changed. Review the saved copy before proceeding.")
        if source.exists():
            if (archive / filename).exists():
                raise HTTPException(409, "Another copy of this invoice exists. Review both copies first.")
            source.rename(archive / filename)
        if saved or number not in index.get("retired_invoice_numbers", []):
            if saved:
                index["items"].remove(saved[0])
            retired = index.setdefault("retired_invoice_numbers", [])
            if number not in retired:
                retired.append(number)
            atomic_write_text(store.index_path, json.dumps(index, indent=2))
        if number in handoffs["items"]:
            del handoffs["items"][number]
            qb._save(handoff_path, handoffs)
        if doc.get("job_id"):
            data = json.loads(calendar.path.read_text())
            for job in data["jobs"]:
                if job.get("id") == doc["job_id"] and job.get("invoice_number") == doc["number"]:
                    job["invoice_number"] = ""
                    atomic_write_text(calendar.path, json.dumps(data, indent=2))
                    break
    return {"ok": True, "number": number}
