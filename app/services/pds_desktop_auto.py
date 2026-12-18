"""Queue one office-approved PDS document, only when every Desktop choice is resolved.

Only a new order, first accepted external send or explicit versioned request
may initiate a transaction. The connector may finish a pending exact handoff
after approved matches arrive. Reads and reconciliation never authorize one.
"""
import logging
from types import SimpleNamespace

from fastapi import HTTPException

from app.services import pds_desktop_directory as directory, pds_desktop_items as items
from app.services import pds_desktop_numbers as numbers, pds_desktop_posting as posting
from app.services import pds_quickbooks_bridge as qb, pds_quickbooks_purchase_orders as orders


def active_scope(request):
    """Pin the company before releasing mail or saving an order. Never block either."""
    try:
        from app.services.pds_desktop_references import company_profile
        qb._admin(request)
        profile = company_profile(request)
        return directory.company_scope(profile) if profile else ""
    except HTTPException:
        return ""
    except Exception:
        logging.getLogger(__name__).exception("Unable to identify the active Desktop company")
        return ""


def outcome(kind, number, state, message, waiting=()):
    return dict(kind=kind, number=number, state=state, message=message,
                waiting_items=list(dict.fromkeys(row["name"] for row in waiting)))


def queue_ready(request, kind, number, scope, fingerprint, *, source_hash="", pdf_hash="", trigger="office"):
    qb._admin(request, mutation=True)
    intent = dict(company_scope=scope, version=fingerprint, trigger=trigger)
    if source_hash:
        intent["source_hash"] = source_hash
    if pdf_hash:
        intent["pdf_hash"] = pdf_hash
    try:
        return posting.enqueue(request, kind, number, None, automatic=intent)
    except HTTPException as exc:
        if exc.status_code == 403:
            raise
        return outcome(kind, number, "needs_review", str(exc.detail))


def after_action(request, kind, number, scope, *, receipt=None, order=None):
    """A failure here cannot turn durable email acceptance or an order into failure."""
    try:
        if not scope:
            return {}
        if receipt is not None:
            from app.services.pds_sent_handoffs import qualifies
            if receipt.get("resend_of") or not qualifies(kind, receipt):
                return {}
            snap = receipt["snapshot"]
            invoice = kind == "invoice"
            if not invoice and snap["to"].strip().lower().endswith("@prioritydoors.com"):
                return {}
            path = qb._ledger_path(request) if invoice else orders._path(request)
            handoff = qb._load(path)["items"].get(number) or {}
            source_hash = snap.get("accounting_source_hash" if invoice else "source_hash")
            pdf_hash = (snap.get("source_pdf_sha256") or snap.get("pdf_sha256")) if invoice else ""
            if (not source_hash or (invoice and not pdf_hash)
                    or handoff.get("email_receipt_id", receipt["id"]) != receipt["id"]):
                return {"quickbooks": outcome(kind, number, "needs_review", "Review the original QuickBooks handoff.")}
            status = queue_ready(request, kind, number, scope, handoff.get("fingerprint"),
                                 source_hash=source_hash, pdf_hash=pdf_hash, trigger="accepted_email")
        else:
            if kind != "supplier_po" or order.get("status") != "Ordered":
                return {}
            row = orders._row(order, request.app.state.calendar_store.list_jobs())
            if not row or not row["ready"]:
                message = " · ".join(row["needs_review"]) if row else "Review this purchase order."
                return {"quickbooks": outcome(kind, number, "needs_review", message)}
            orders.prepare(request, number, row["fingerprint"])
            status = queue_ready(request, kind, number, scope, row["fingerprint"],
                                 source_hash=numbers.source_hash(kind, order), trigger="ordered")
    except Exception:
        logging.getLogger(__name__).exception("Unable to queue saved PDS document for Desktop")
        status = outcome(kind, number, "needs_review", "Check QuickBooks Activity before retrying.")
    return {"quickbooks": status}


def verify_source(request, kind, source, check):
    """Do not silently substitute a changed job, payer or supplier."""
    if (source.get("workspace") or source.get("platform") or "pds") != "pds":
        raise HTTPException(409, "Check the document workspace.")
    number = check["document_refs"]["job"]
    job_id = source.get("job_id")
    matches = [job for job in request.app.state.calendar_store.list_jobs()
               if (job.get("id") == job_id if job_id else number and job.get("job_number") == number)]
    cancelled = {"cancelled", "canceled", "void", "voided"}
    independent = kind == "supplier_po" and not number and orders.standalone(source)
    if (not independent and (len(matches) != 1 or str(matches[0].get("status") or "").casefold() in cancelled)
            or str(source.get("status") or "").casefold() in cancelled
            or any(source.get(k) for k in ("deleted_at", "voided_at", "archived_at"))):
        raise HTTPException(409, "Review the linked ticket before queueing.")
    if kind == "invoice":
        job = matches[0]
        if source.get("customer_id") and job.get("customer_id") and source["customer_id"] != job["customer_id"]:
            raise HTTPException(409, "Review the customer on this invoice and ticket.")
        party, local, name = "customers", check["document_refs"]["local_customer"], source.get("customer")
    else:
        party, local, name = "suppliers", source.get("supplier_id"), source.get("vendor")
    if local:
        account = directory.source_row(request, party, local)
        if directory.norm(directory.local_name(account, party)) != directory.norm(name):
            raise HTTPException(409, "Confirm the document and account names before queueing.")


def choices(request, db, record, ledger, kind, check, values, *, link=True):
    """Resolve all selections under the same company lock used to enqueue the transaction."""
    from app.services.pds_desktop_waiting import NeedsMatch
    run = items.status(record).get("run")
    if not run:
        raise NeedsMatch("Read the QuickBooks item list first.")
    lines = values["lines"]
    if link and any(line.get("local_id") or line.get("catalog_alias") for line in lines):
        directory.auto_link_exact(request, db, record, "parts")
    posting.checked_suggestions(request, db, record, ledger, kind, lines)
    posting.annotate_requests(record, lines)
    names, ids, requests = [], [], []
    for i, line in enumerate(lines, 1):
        match = line.get("match") or {}
        pending = line.get("master_status") in ("queued", "issued")
        if line.get("master_status") in ("uncertain", "review"):
            raise HTTPException(409, f"Line {i} · Review the previous item request in QuickBooks Activity.")
        if pending and not line.get("ambiguous") and not match:
            names.append(line["master_name"])
            ids.append("")
            requests.append(line["master_request"])
        elif not pending and posting.verified_match(line) and match.get("id"):
            names.append(match["name"])
            ids.append(match["id"])
            requests.append("")
        else:
            detail = line.get("match_detail") or "Choose the QuickBooks item."
            if not line.get("ambiguous") and line.get("can_remember"):
                raise NeedsMatch(f"Line {i} · {detail}")
            raise HTTPException(409, f"Line {i} · {detail}")
    learned, expected = posting.learned_settings(db, record, ledger, kind, check, values)
    if kind == "invoice":
        flags = {line["taxable"] for line in lines}
        if values.get("terms") and not (learned.get("terms") and expected.get("terms")):
            raise HTTPException(409, "Confirm QuickBooks terms for this invoice.")
        if True in flags and (not expected.get("taxable_code") or not all(
                learned.get(k) for k in ("taxable_code", "tax_item", "tax_item_id"))):
            raise HTTPException(409, "Confirm the sales tax item and taxable code for this site.")
        if False in flags and not (learned.get("exempt_code") and expected.get("exempt_code")):
            raise HTTPException(409, "Confirm the non-taxable code for this invoice.")
    return SimpleNamespace(confirm=True, token=posting.review_token(check), item_run=run,
                           items=names, item_ids=ids, master_requests=requests,
                           use_saved_matches=False, save_returned_number=True,
                           **(learned or dict(terms="", tax_item="", tax_item_id="",
                                             taxable_code="", exempt_code=""))), expected


def verify_selections(request, record, ledger, source, post):
    """A changed or revoked selection cannot authorize the final Add request."""
    verify_source(request, post["kind"], source, post["check"])
    remaining = {key: value for key, value in ledger["items"].items() if value is not post}
    current = posting.document_layout(request, record, post["kind"], source, post["check"])
    saved = post["values"]
    with directory.connection(request) as db:
        payload, expected = choices(request, db, record, {"items": remaining}, post["kind"],
                                    post["check"], current, link=False)
    if payload.tax_item_id:
        expected["tax_item"] = payload.tax_item_id
    for name, identifier in zip(payload.items, payload.item_ids):
        expected["item:" + name] = identifier
    if (any(payload.master_requests) or expected != saved["expected_ids"]
            or payload.items != [line["item"] for line in saved["lines"]]
            or any(getattr(payload, field) != saved[field]
                   for field in ("terms", "tax_item", "taxable_code", "exempt_code"))):
        raise ValueError("QuickBooks selections changed after queueing. Review this document.")
