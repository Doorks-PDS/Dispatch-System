"""Prepare local PDS accounting reviews from durable document email receipts."""
import json
import logging
from collections import defaultdict

from app.services.pds_invoice_purpose import is_invoice_copy
from app.services import moses_pds_document_email as invoices, moses_po_delivery as orders
from app.services import pds_quickbooks_bridge as qb, pds_quickbooks_purchase_orders as po
from app.services import pds_desktop_posting as posting, pds_quickbooks_numbering as numbering, pds_sent_orders


def qualifies(kind, receipt):
    snap = receipt.get("snapshot") or {}
    if receipt.get("state") != "sent" or not receipt.get("id") or not snap.get("to"):
        return False
    if kind == "invoice":
        if is_invoice_copy(snap):
            return False
        recipients = snap.get("to_recipients") or [snap["to"]]
        return (snap.get("kind") == "invoice" and snap.get("workspace", "pds") == "pds"
                and qb.INVOICE_RE.fullmatch(str(snap.get("number", "")))
                and bool(receipt.get("provider_message_id"))
                and any("@" in address and not address.lower().strip().endswith("@prioritydoors.com")
                        for address in recipients if isinstance(address, str)))
    return (kind == "supplier_po" and receipt.get("platform") == "pds"
            and po.PO_RE.fullmatch(str(snap.get("number", "")))
            and (receipt.get("provider_message_id") or
                 receipt.get("transport") == "smtp" and receipt.get("delivery_status") == "submitted_to_provider"))


def prepare_receipts(request, kind, receipts):
    grouped = defaultdict(list)
    for receipt in receipts:
        if qualifies(kind, receipt):
            grouped[receipt["snapshot"]["number"]].append(receipt)
    results = {}
    if not grouped:
        return results
    invoice = kind == "invoice"
    path = qb._ledger_path(request) if invoice else po._path(request)
    linked = numbering._references(request)
    active_posts = qb._load(posting.journal(request))["items"]
    with qb._lock(path):
        ledger = qb._load(path)
        pending = {}
        for number, events in grouped.items():
            key = kind + ":" + number
            if key in linked or key in active_posts:
                results[number] = "linked"
            elif number in ledger["items"]:
                results[number] = "already_in_review"
            else:
                pending[number] = events
        if not pending:
            return results
        # Validate only documents with accepted mail. Keep duplicate source numbers on hold.
        sources = defaultdict(list)
        if invoice:
            store = request.app.state.documents_store
            docs = getattr(store, "list_indexed_documents", store.list_documents)()
        else:
            docs = po._source(request)
        for doc in docs:
            if not isinstance(doc, dict) or invoice and doc.get("type") != "invoice":
                continue
            number = str(doc.get("number" if invoice else "po_number") or "").upper()
            if number in pending:
                sources[number].append(doc)
        calendar = request.app.state.calendar_store
        calendar_path = getattr(calendar, "path", None)
        # list_jobs() can migrate legacy statuses on disk. An accounting review only reads.
        jobs = json.loads(calendar_path.read_text(encoding="utf-8"))["jobs"] if calendar_path else calendar.list_jobs()
        by_id, by_number = defaultdict(list), defaultdict(list)
        for job in jobs:
            if isinstance(job, dict):
                by_id[str(job.get("id") or "")].append(job)
                by_number[str(job.get("job_number") or "").casefold()].append(job)
        for number, events in pending.items():
            results[number] = "needs_review"
            if len(sources[number]) != 1:
                continue
            doc = sources[number][0]
            job_id = str(doc.get("job_id") or "").strip()
            job_number = doc.get("job_number") if invoice else doc.get("work_order") or doc.get("work_order_number")
            candidates = by_id[job_id] if job_id else by_number[str(job_number or "").strip().casefold()]
            for event in reversed(events):
                snap = event["snapshot"]
                if invoice:
                    row = qb._row(request, doc, candidates, {number: [snap]})
                    if (not row or not row["ready"] or doc.get("tax_rate") in (None, "")
                            or any(line.get("rate") in (None, "") for line in doc["items"])
                            or snap.get("accounting_source_hash", row["source_sha256"]) != row["source_sha256"]):
                        continue
                    entry = qb.prepared_entry(request, row["fingerprint"])
                else:
                    if not pds_sent_orders.accepted(doc, event):
                        continue
                    ordered = str(doc.get("status") or "draft").casefold() in pds_sent_orders.OPEN_PO
                    row = po._row(dict(doc, status="Ordered") if ordered else doc, candidates)
                    if not row or not row["ready"]:
                        continue
                    entry = po.prepared_entry(request, row)
                ledger["items"][number] = dict(entry, basis="accepted_document_email",
                    email_receipt_id=event["id"], email_accepted_at=event.get("completed_at"),
                    prepared_by=str(event.get("decided_by") or event.get("requested_by") or "")[:120])
                results[number] = "prepared"
                break
        if "prepared" in results.values():
            qb._save(path, ledger)
    return results


def after_send(request, kind, receipt):
    # The provider acceptance is already durable. A bookkeeping outage must not invite a resend.
    try:
        return prepare_receipts(request, kind, [receipt]).get(receipt["snapshot"]["number"], "not_applicable")
    except Exception:
        logging.getLogger(__name__).exception("Unable to prepare local accounting review after email")
        return "needs_review"


def reconcile(request):
    qb._admin(request, mutation=True)
    invoice_results = prepare_receipts(request, "invoice", invoices._load(invoices._file(request)))
    po_results = prepare_receipts(request, "supplier_po", orders._read(orders._path(request, "pds")))
    values = [*invoice_results.values(), *po_results.values()]
    return {"prepared": values.count("prepared"), "needs_review": values.count("needs_review")}
