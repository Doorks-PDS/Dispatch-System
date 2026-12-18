"""Explicit, header-only terms corrections for existing verified PDS invoices."""
from decimal import Decimal
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
from xml.etree import ElementTree as ET

from fastapi import HTTPException

from app.services import pds_desktop_directory as directory, pds_desktop_numbers as numbers
from app.services import pds_desktop_posting as posting, pds_quickbooks_bridge as qb
from app.services import pds_quickbooks_numbering as numbering
from app.services.invoice_terms import due_date, payment_days
from app.services.pds_desktop_learning import terms_key

FIELDS = ("TxnID", "EditSequence", "CustomerRef", "TxnDate", "RefNumber", "TermsRef",
          "DueDate", "Subtotal", "SalesTaxTotal", "BalanceRemaining", "IsPaid", "CurrencyRef")
CHANGED = "Other invoice details changed. Review the linked invoice before syncing terms."
STALE = "The invoice, account or QuickBooks link changed. Reopen the saved invoice."


def _require(ok, detail=STALE):
    if not ok:
        raise HTTPException(409, detail)


def _public(row):
    return {k: row[k] for k in ("id", "state", "message", "terms", "due_date", "qb_number")}


def summary(record):
    if not record or not record.get("verified_at"):
        return {}
    scope = directory.company_scope(record)
    return {n: _public(r) for n, r in record.get("invoice_terms", {}).items() if r["scope"] == scope}


def _core(doc):
    return numbers.source_hash("invoice", {k: v for k, v in doc.items()
                                           if k not in ("terms", "due_date", "updated_at")})


def _source(request, record, number):
    from app.services.pds_desktop_auto import verify_source
    scope = directory.company_scope(record)
    key = "invoice:" + number
    ref = numbering._references(request).get(key, {})
    check = record.get("number_checks", {}).get(key, {})
    _require(ref.get("status") == "provider_verified" and ref.get("quickbooks_company_id") == scope
             and ref.get("quickbooks_record_id") and ref.get("quickbooks_number") and ref.get("source_hash")
             and check.get("scope") == scope and check.get("state") == "confirmed"
             and check.get("txn") == ref["quickbooks_record_id"] and check.get("reference") == ref["quickbooks_number"],
             "Verify this invoice’s QuickBooks link before syncing terms.")
    store = request.app.state.documents_store
    doc = store.get_document(number + ".pdf")
    _require(doc and doc.get("number") == number and doc.get("type") == "invoice"
             and doc.get("job_id", "") == ref.get("job_id", ""))
    row = qb._row(request, doc, request.app.state.calendar_store.list_jobs(), {})
    _require(row and row["can_prepare_without_email"] and row["customer_id"]
             and all(check.get(k) == row[k] for k in ("date", "subtotal", "tax", "total")), CHANGED)
    party = directory.reference_for(request, record, "customers", row["customer_id"], row["customer"])
    _require(party and party["list_id"] == check.get("party"))
    verify_source(request, "invoice", doc, {"document_refs": row["desktop_references"]})
    due = due_date(doc.get("terms"), doc.get("date"))
    _require(due and doc.get("due_date") == due, "Save this invoice with standard terms and a matching due date.")
    snapshot = dict(scope=scope, txn=check["txn"], qb_number=check["reference"], party=check["party"],
                    local=row["customer_id"], date=row["date"], subtotal=row["subtotal"], tax=row["tax"],
                    source_hash=numbers.source_hash("invoice", doc), pdf_hash=numbers.digest((store.dir / doc["filename"]).read_bytes()),
                    terms=doc["terms"], due_date=due, core=_core(doc), original=ref)
    return doc, snapshot


def _same_printed_invoice(request, doc, ref, old_terms):
    """An earlier edit can be retried only against the preserved, numbered original.

    Compare every page's drawing instructions after restoring the original terms.
    PDF metadata, timestamps and random file IDs are intentionally irrelevant.
    """
    from pypdf import PdfReader
    digest = ref.get("numbered_pdf_sha256")
    folder = Path(request.app.state.data_dir) / "pds_desktop_pdfs"
    original = folder / (str(digest) + ".pdf")
    if not old_terms or not original.is_file() or numbers.digest(original.read_bytes()) != digest:
        return False
    def pages(path):
        return [p.get_contents().get_data() for p in PdfReader(str(path)).pages]
    with TemporaryDirectory(dir=folder) as temp:
        candidate = Path(temp) / "prior.pdf"
        source = dict(doc, terms=old_terms, due_date=due_date(old_terms, doc["date"]))
        request.app.state.documents_store._write_pdf(candidate, "invoice", source, ref["quickbooks_number"],
                                                     desktop_confirmed=True)
        first = pages(original)
        return bool(first) and first == pages(candidate)


def _baseline(request, record, number, doc, snap, previous, before):
    ref = snap["original"]
    if previous.get("original") == ref and previous.get("core") == snap["core"]:
        return previous["prior_terms"], previous["prior_due"]
    if before and numbers.source_hash("invoice", before) == ref["source_hash"]:
        _require(_core(before) == snap["core"], CHANGED)
        return before["terms"], before.get("due_date") or due_date(before["terms"], before["date"])
    if snap["source_hash"] == ref["source_hash"]:
        return doc["terms"], doc["due_date"]
    prior = ref.get("desktop_terms")
    due = ref.get("desktop_due")
    post = qb._load(posting.journal(request))["items"].get("invoice:" + number, {})
    if (not prior and post.get("state") == "created" and post.get("scope") == snap["scope"]
            and post.get("txn") == snap["txn"] and post.get("reference") == snap["qb_number"]
            and post["check"].get("source_hash") == ref["source_hash"]):
        values = post["values"]
        prior = values.get("source_terms") or values.get("terms")
        due = values.get("due_date")
        current = posting.layout("invoice", doc, post["check"])
        def lines(data):
            return [[r.get(k) for k in ("quantity", "rate", "description", "taxable", "code")] for r in data["lines"]]
        _require(lines(current) == lines(values), CHANGED)
    if not prior:
        from app.services.pds_native_receivables import linked_amounts
        native = linked_amounts(request, record).get(number, {})
        if native.get("txn") == snap["txn"] and native.get("customer_list_id") == snap["party"]:
            prior, due = native.get("terms"), native.get("due")
    _require(_same_printed_invoice(request, doc, ref, prior), CHANGED)
    return prior, due or due_date(prior, doc["date"])


def queue(request, number, *, expected_terms, expected_due, before=None, expected_qb_number=None):
    """No implicit scan. Only an admin edit or an explicit retry for one saved invoice."""
    from app.services import pds_qbwc as desktop
    _require(qb.INVOICE_RE.fullmatch(number))
    if before is not None and (not desktop._path(request).is_file() or qb._mode(request) != "desktop"
                               or "invoice:" + number not in numbering._references(request)):
        return None
    with directory.profile(request) as (path, record):
        doc, snap = _source(request, record, number)
        _require(expected_terms == snap["terms"] and expected_due == snap["due_date"])
        if expected_qb_number is not None:
            _require(expected_qb_number == snap["qb_number"])
        table = record.setdefault("invoice_terms", {})
        old = table.get(number, {})
        if old.get("scope") == snap["scope"] and old.get("txn") == snap["txn"]:
            if old["state"] == "issued":
                _require(old["source_hash"] == snap["source_hash"],
                         "An earlier terms change is awaiting its Desktop receipt. Run Web Connector before retrying.")
                return _public(old)
            if (old["state"] == "queued" and old["original"] == snap["original"]
                    and all(old.get(k) == snap[k] for k in ("source_hash", "pdf_hash", "party", "qb_number"))):
                return _public(old)
        prior, due = _baseline(request, record, number, doc, snap, old, before)
        _require(prior and due, "Review the original invoice terms in QuickBooks.")
        item = dict(snap, id=uuid4().hex, number=number, actor=request.state.auth_user["id"],
                    queued_at=directory.now(), prior_terms=prior, prior_due=due, state="queued",
                    message="Terms and due date queued for the next Web Connector check.")
        table[number] = item
        desktop._store(path, record)
        return _public(item)


def stop(request, number, request_id):
    from app.services import pds_qbwc as desktop
    with directory.profile(request, require_catalog=False) as (path, record):
        row = record.get("invoice_terms", {}).get(number, {})
        _require(row.get("scope") == directory.company_scope(record) and row.get("id") == request_id
                 and row.get("state") == "queued", "The terms request changed or was already issued.")
        row.update(state="stopped", message="Stopped before submission.", stopped_by=request.state.auth_user["id"])
        desktop._store(path, record)
        return _public(row)


def _current(request, record, row):
    actor = request.app.state.users_store.get_by_id(row["actor"])
    _require(actor and actor.get("id") == row["actor"] and actor.get("role") == "office_admin"
             and actor.get("active", True), "An active office admin must review this invoice.")
    doc, snap = _source(request, record, row["number"])
    _require(all(row.get(k) == v for k, v in snap.items()))
    return doc


def start(record, session):
    for number, row in record.get("invoice_terms", {}).items():
        if row["scope"] != directory.company_scope(record) or row["state"] not in ("queued", "issued"):
            continue
        # An interrupted write gets a read-only verification on the next connection.
        session.update(stage="terms_check_ready", terms_number=number, terms_id=row["id"],
                       terms_readonly=row["state"] == "issued", sequence=session.get("sequence", 1) + 1)
        return True
    return False


def _request(session, row, modify):
    body = ET.Element("QBXMLMsgsRq", onError="stopOnError")
    seq = str(session["sequence"])
    rq = ET.SubElement(body, "InvoiceModRq" if modify else "InvoiceQueryRq", requestID=seq)
    if modify:
        # Never include InvoiceLineMod. A partial line list would remove other lines.
        mod = ET.SubElement(rq, "InvoiceMod")
        posting.add_text(mod, "TxnID", row["txn"])
        posting.add_text(mod, "EditSequence", session["terms_edit"])
        posting.ref(mod, "TermsRef", session["terms_list"])
        posting.add_text(mod, "DueDate", row["due_date"])
    else:
        posting.add_text(rq, "TxnID", row["txn"])
    for field in FIELDS:
        posting.add_text(rq, "IncludeRetElement", field)
    if not modify:
        target = ET.SubElement(body, "TermsQueryRq", requestID=seq + "-t")
        posting.add_text(target, "FullName", row["terms"])
    return posting.wrap(body)


def _hold(row, exc):
    detail = exc.detail if isinstance(exc, HTTPException) else "Review the invoice and terms in QuickBooks before retrying."
    row.update(state="review", message=detail)


def transmit(request, record, session):
    row = record["invoice_terms"].get(session["terms_number"], {})
    if row.get("id") != session["terms_id"] or row.get("state") not in ("queued", "issued"):
        session["stage"] = "verified"
        return ""
    modify = session["stage"] == "terms_mod_ready"
    if session["stage"] in ("terms_check_requested", "terms_mod_requested"):
        return ""
    try:
        _current(request, record, row)
        if modify:
            _require(row["state"] == "queued" and not session["terms_readonly"])
        xml = _request(session, row, modify)
        if modify:
            row.update(state="issued", message="Awaiting a verified QuickBooks terms receipt.", issued_at=directory.now())
        session["stage"] = "terms_mod_requested" if modify else "terms_check_requested"
        return xml
    except Exception as exc:
        _hold(row, exc)
        session["stage"] = "verified"
        return ""


def _accept(request, record, row, session, remote):
    """Refresh the reference to the same TxnID only, after proof of the exact new terms."""
    doc = _current(request, record, row)
    folder = Path(request.app.state.data_dir) / "pds_desktop_pdfs"
    folder.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=folder) as temp:
        output = Path(temp) / "invoice.pdf"
        request.app.state.documents_store._write_pdf(output, "invoice", doc, row["qb_number"], desktop_confirmed=True)
        sha = numbers.digest(output.read_bytes())
        os.replace(output, folder / (sha + ".pdf"))
    _current(request, record, row)
    details = dict(job_id=doc.get("job_id", ""), source_hash=row["source_hash"], pdf_hash=row["pdf_hash"],
                   confirmed_by=row["actor"], confirmation_method="desktop_terms", numbered_pdf_sha256=sha,
                   desktop_terms=row["terms"], desktop_due=row["due_date"])
    numbering._store_verified_reference(
        request, kind="invoice", doorks_number=row["number"], company_id=row["scope"], quickbooks_id=row["txn"],
        quickbooks_number=row["qb_number"], checked_against_provider=True, source_details=details, replacing=row["original"])
    row.update(state="synced", message="QuickBooks confirmed the terms and due date.", synced_at=directory.now(),
               remote_edit=remote.findtext("EditSequence"), terms_list=session["terms_list"])


def _result(node, tag, expected_id, detail):
    _require(node.tag == tag + "Rs" and node.get("requestID") == expected_id
             and node.get("statusCode") == "0" and node.get("statusSeverity", "").lower() == "info"
             and len(node) == 1, detail)
    return node[0]


def consume(request, record, session, response, hresult):
    from app.services import pds_qbwc as desktop
    row = record["invoice_terms"].get(session["terms_number"], {})
    modifying = session["stage"] == "terms_mod_requested"
    session["stage"] = "verified"
    if row.get("id") != session["terms_id"] or row.get("state") not in ("queued", "issued"):
        return "100"
    try:
        _require(not hresult, "Desktop could not confirm the change. Check the invoice before retrying.")
        root = desktop._parse_xml(response)
        body = root.find("QBXMLMsgsRs")
        seq = str(session["sequence"])
        _require(root.tag == "QBXML" and len(root) == 1 and body is not None and len(body) == (1 if modifying else 2))
        remote = _result(body[0], "InvoiceMod" if modifying else "InvoiceQuery", seq,
                         "QuickBooks could not verify the current invoice. Review its latest version.")
        total = numbers.amount(row["subtotal"]) + numbers.amount(row["tax"])
        check = dict(row, reference=row["qb_number"], total=str(total))
        edit = remote.findtext("EditSequence")
        _require(remote.tag == "InvoiceRet" and remote.findtext("TxnID") == row["txn"]
                 and numbers.transaction_matches(remote, check, "Invoice", "CustomerRef")
                 and edit and len(edit) <= 16 and edit.isprintable(), "The QuickBooks invoice details changed. Review the link.")
        _require(remote.findtext("IsPaid", "false").lower() == "false"
                 and numbers.amount(remote.findtext("BalanceRemaining")) == total,
                 "Review payments on this invoice before changing its terms.")
        if not modifying:
            term = _result(body[1], "TermsQuery", seq + "-t", "Confirm the exact, active payment terms in QuickBooks.")
            days = payment_days(row["terms"])
            _require(term.tag == "StandardTermsRet" and term.findtext("IsActive", "true").lower() == "true"
                     and term.findtext("ListID") and term.findtext("Name", "").casefold() == row["terms"].casefold()
                     and term.findtext("StdDueDays", "0") == str(days)
                     and Decimal(term.findtext("DiscountPct", "0")) == 0,
                     "Review the QuickBooks terms name, days and discounts.")
            session["terms_list"] = term.findtext("ListID")
        current = remote.findtext("TermsRef/FullName")
        due = remote.findtext("DueDate")
        if (remote.findtext("TermsRef/ListID") == session["terms_list"]
                and terms_key(current) == terms_key(row["terms"]) and due == row["due_date"]):
            _require(not modifying or edit != session["terms_edit"], "Check the QuickBooks edit receipt.")
            _accept(request, record, row, session, remote)
            return "100"
        _require(not modifying and not session["terms_readonly"],
                 "Desktop did not confirm these terms. Review the current invoice before retrying.")
        _require(terms_key(current) == terms_key(row["prior_terms"]) and due == row["prior_due"],
                 "QuickBooks has different terms or a different due date. Resolve the conflict before retrying.")
        session.update(terms_edit=edit, stage="terms_mod_ready", sequence=session["sequence"] + 1)
        return "95"
    except Exception as exc:
        _hold(row, exc)
        return "100"
