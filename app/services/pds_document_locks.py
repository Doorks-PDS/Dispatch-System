"""Read-only eligibility checks for an office document correction preview.

The editor still owns document saves. Recheck live evidence when opening a
preview because posting and payment journals can change without a PDF edit.
"""
from decimal import Decimal, InvalidOperation
from pathlib import Path

from fastapi import HTTPException

from app.services import moses_pds_document_email as delivery, pds_document_activity as activity
from app.services import pds_desktop_posting as posting, pds_invoice_tracker as tracker
from app.services import pds_qbwc as desktop, pds_quickbooks_bridge as qb, pds_quickbooks_numbering as numbering


def _invoice_hold(req, number):
    key = "invoice:" + number
    # A prepared handoff (including the one created by a send) is not a
    # posting request. Only a real posting, link, payment or pending check locks it.
    if key in numbering._references(req):
        return "Review the linked QuickBooks invoice before making a correction."
    post = qb._load(posting.journal(req))["items"].get(key)
    if post is not None and (post.get("state") not in {"cancelled", "blocked"}
                             or post.get("txn") or post.get("duplicate_candidate")
                             or post.get("submitted_at")):
        return "Check this invoice in QuickBooks Activity before editing it."
    profile = qb._load(desktop._path(req))["items"]
    check = profile.get("number_checks", {}).get(key)
    if check is not None and not (check.get("state") == "review" and check.get("no_rows") is True):
        return "Finish the QuickBooks invoice number check before making changes."
    if any(r.get("number") == number for r in profile.get("portal_invoices", {}).values()):
        return "Review the QuickBooks invoice and any payment link before editing."
    settings = qb._load(tracker.ledger(req))["items"]
    events = settings.get("office_payments", {}).get(number, [])
    if events and events[-1]["paid"]:
        return "The office marked this invoice paid. Review the payment first."
    for scope, company in settings.items():
        if len(scope) == 64 and isinstance(company, dict):
            history = company.get("history", {}).get(number, {})
            if any(h.get("state") in {"Sending", "Check delivery"} for h in history.values()):
                return "Check the outstanding invoice reminder delivery before editing."
    # accounting_ledger.path() creates folders even for an empty ledger.
    path = Path(req.app.state.data_dir) / "accounting_ledger" / "pds" / "payments.json"
    payments = activity._read(path, "Payments", [])
    if not isinstance(payments, list):
        raise ValueError("Invalid payments file")
    if any(p.get("direction") == "received" and str(p.get("reference_id") or "").strip().upper() == number
           for p in payments):
        return "A payment references this invoice. Review the payment first."
    return ""


def _estimate_hold(req, number):
    approvals = activity.read_approval_items(req)
    reason = "This estimate has approval or work on file. Review it with the office before revising."
    if activity._approved("estimate", number, None, approvals):
        return reason
    # Reading the calendar directly avoids list_jobs()'s approval backfill.
    path = activity._configured_path(req, "calendar_store", "path", "calendar_jobs.json")
    calendar = activity._read(path, "Calendar", {"jobs": []})
    jobs = calendar["jobs"]
    if not isinstance(jobs, list):
        raise ValueError("Invalid calendar file")
    for job in jobs:
        if (job.get("platform") or "pds") != "pds":
            continue
        if job.get("reception_intake_id") == "approved-estimate-" + number:
            return reason
        if number not in {str(job.get(k) or "").strip().upper()
                          for k in ("estimate_number", "estimate_no", "sent_quote_number")}:
            continue
        approved = activity._boolean(job.get("approved"))
        if approved or (approved is None and (job.get("approved_at")
                                               or job.get("status") in activity.APPROVED_JOB_STATUSES)):
            return reason
    if any(d.get("type") == "invoice" and (d.get("platform") or "pds") == "pds"
           and d.get("source_estimate_number") == number and not d.get("deleted_at")
           for d in req.app.state.documents_store.list_indexed_documents()):
        return "An invoice already references this estimate. Review the linked documents first."
    return ""


def edit_hold(req, doc):
    """Return a review reason, or an empty string when the saved copy can be opened."""
    try:
        number, kind = doc["number"].strip().upper(), doc["type"].strip().lower()
        if (kind not in {"invoice", "estimate"} or not number or doc.get("filename") != number + ".pdf"
                or (doc.get("platform") or "pds") != "pds"):
            return "Check the saved PDS document identity before editing."
        paid = activity._boolean(doc.get("paid"))
        if paid is None:
            paid = Decimal(str(doc.get("paid") or 0)) != 0
        if (any(doc.get(k) for k in ("locked", "locked_at", "read_only", "_read_only_pdf_fallback",
                                     "quickbooks_record_id", "quickbooks_number", "quickbooks_synced_at",
                                     "quickbooks_txn_id", "quickbooks_verified", "approved", "approved_at", "signed_at",
                                     "signature_data", "paid_at", "voided_at"))
                or doc.get("invoice_purpose") == "materials_deposit"
                or paid
                or str(doc.get("status") or "").strip().casefold() in {
                    "locked", "synced", "queued", "posted", "paid", "partially paid", "approved",
                    "signed", "accepted", "converted", "void", "voided", "cancelled", "canceled"}
                or any(Decimal(str(doc.get(k) or 0)) != 0 for k in ("amount_paid", "paid_amount"))):
            return "Review the document status and payment or approval history before editing."
        if any(row.get("state") in {"sending", "uncertain"} and row["snapshot"].get("number") == number
               and row["snapshot"].get("kind") == kind for row in delivery._load(delivery._file(req))):
            return "Check the current document email delivery before editing."
        return _invoice_hold(req, number) if kind == "invoice" else _estimate_hold(req, number)
    except (HTTPException, OSError, AttributeError, KeyError, TypeError, ValueError, InvalidOperation):
        return "The office records needed to verify this document are unavailable. Review them before editing."
