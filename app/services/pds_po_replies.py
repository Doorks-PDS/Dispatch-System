"""Read customer PO corrections for office review without changing intake or billing.

A reply subject often quotes the old PO. Use it for the invoice reference,
never for a replacement PO. The customer's message can still be conditional.
"""
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
import json
import re
import sqlite3

from fastapi import HTTPException

from app.services import moses_pds_document_email as mail, pds_center_access, pds_inquiry_reading as reading
from app.services.pds_document_queue import job_index

_PO = r"\b(?:purchase[ _-]+order|p\.?[ ]*o\.?)(?![a-z])"
_TOPIC = re.compile(_PO + r"(?!\.?\s*box\b)", re.I)
_REF = r"(?=[a-z0-9./_-]{0,60}\d)[a-z0-9](?:[a-z0-9./_-]{0,58}[a-z0-9])?(?![\w/-])"
_LABEL = r"(?:\s*(?:number|num\.?|no\.?|id)\b\.?)?\s*(?:[:#=]\s*)*"
_ORDER = re.compile(
    r"\b(PO-?\d[\w/-]{1,58})\b|" + _PO + _LABEL
    + r"(?:(?:is(?: now)?|to|should be|(?:has been )?(?:changed|revised|updated) to|now)\s+)?"
    + r"#?\s*(" + _REF + ")", re.I)

_JS = re.compile(r"\bJS\d{5,}\b", re.I)
_INVOICE = re.compile(r"\b(?:invoice|inv\.?)\b" + _LABEL + "(" + _REF + ")", re.I)
_CHANGE = re.compile(r"\b(?:updat(?:e|ed)|revis(?:e|ed|ion)|correct(?:ed|ion)?|new|chang(?:e|ed)|"
                     r"replac(?:e|ed|ement)|increas(?:e|ed)|rais(?:e|ed)|amend(?:ed|ment)|"
                     r"re[- ]?(?:upload|submit)|resend|reflect)\b", re.I)
_EXPLICIT = re.compile(r"\b(?:revised|updated|corrected|new|replacement|amended)\s+(?:customer\s+)?" + _PO, re.I)
_ALTERNATIVE = re.compile(r"\s*(?:,|;|/|or|and|to|with|->|instead of|rather than)\s*#?\s*" + _REF, re.I)
_RISK = re.compile(
    r"\b(?:not(?! to exceed)|no longer|no approval|unapproved|unauthori[sz]ed|"
    r"cancel(?:led|ed)?|on hold|incorrect|wrong|old|previous(?:ly)?|invalid|"
    r"disregard|superseded|expired|lapsed|rejected|denied|revoked|withdrawn|"
    r"waiting (?:for|on|approval)|awaiting|pending|declined|unable to|working on|"
    r"unreleased|draft only|draft (?:po|purchase order)|notified of rejection|"
    r"(?:submitted|sent|out) for (?:\w+ ){0,2}approval|"
    r"being (?:reviewed|processed|updated|revised|approved)|under review|"
    r"in (?:process|progress|review)|(?:needs?|requires?|awaits?) (?:\w+ ){0,3}(?:approval|approved)|"
    r"(?:will|['’]ll) (?:be|update|revise|send|request|issue|approve|change|increase)|"
    r"subject to|contingent on|conditional(?:ly)?|unless|until|"
    r"(?:if|once|when|after|upon|as soon as) (?:\w+ ){0,5}(?:approve[ds]?|approval|confirmed|issued|authorized)|"
    r"cannot|never|ignore|void(?:ed)?)\b|n['’]t\b|\?", re.I)
_PRICE_CHANGE = re.compile(
    r"\b(?:change|correct|adjust|modify|reduce|raise|increase|edit|update|revise) "
    r"(?:(?:the|your|our|invoice|billed) ){0,3}(?:amount|total|charges?|price|rate)\b", re.I)
_RAISE = re.compile(
    r"\b(?:rais(?:e|ed)|increas(?:e|ed)|reduc(?:e|ed)|bump(?:ed)?) "
    r"(?:(?:the|our|your|this) )?" + _PO + r"\s+(?:to|by)\s*\d", re.I)
_AMOUNT = re.compile(r"\b(?:grand total|total(?: amount)?|amount|revised to|increased to|raised to|"
                     r"updated to|now(?: covers| has)?|covers|for|changed to|limit)\s*(?:is |of |to )?[:=]?\s*(?:USD\s*|\$\s*)"
                     r"((?:\d{1,3}(?:,\d{3})+|\d{1,9})(?:\.\d{2})?)(?!\d|[.,]\d)", re.I)
_SAME = re.compile(r"\b(?:same (?:PO|purchase order)|(?:PO|purchase order)(?: number)? "
                   r"(?:(?:is|remains|stays) (?:the )?same|unchanged|has not changed))\b", re.I)
_SKIP = re.compile(r"\b(?:out of (?:the )?office|automatic reply|auto[- ]?response|undeliverable|"
                   r"delivery status notification|shipment confirmation|order confirmation|remittance advice)\b", re.I)


def _text(value):
    return " ".join(str(value or "").split())


def _stamp(value):
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed.replace(tzinfo=parsed.tzinfo or timezone.utc).timestamp()
    except (ValueError, OverflowError, OSError):
        return 0


def _active(row):
    return (row.get("active") is not False and not any(row.get(k) for k in
            ("inactive", "archived", "deleted", "deleted_at", "archived_at"))
            and str(row.get("status", "")).casefold() not in {"inactive", "deleted", "archived"})


def _directory(crm):
    # CRM list methods can backfill legacy links. An inbox review must be read-only.
    people = defaultdict(set)
    if crm:
        for table in ("customers", "contacts"):
            path = getattr(crm, table + "_path", None)
            rows = crm._load_items(path) if path is not None else getattr(crm, "list_" + table, lambda: [])()
            for row in rows:
                cid = row.get("id" if table == "customers" else "customer_id")
                if not cid or not _active(row):
                    continue
                for key in ("email", "invoice_email"):
                    for addr in reading.addresses(str(row.get(key) or "").replace(";", ",")):
                        people[addr].add(cid)
    return people


class _Invoices:
    def __init__(self, request):
        state = request.app.state
        self.docs = defaultdict(list)
        self.sent = defaultdict(list)
        self.numbers = defaultdict(set)
        self.people = _directory(getattr(state, "crm_store", None))
        for doc in state.documents_store.list_indexed_documents():
            number = _text(doc.get("number")).upper()
            if (doc.get("type") == "invoice" and _JS.fullmatch(number) and
                    (doc.get("platform") or doc.get("workspace") or "pds") == "pds"):
                self.docs[number].append(doc)
        self.jobs = job_index(request)
        for event in mail._load(mail._file(request)):
            snap = event.get("snapshot") or {}
            if (event.get("state") != "sent" or snap.get("kind") != "invoice" or
                    snap.get("workspace", "pds") != "pds" or not snap.get("job_id")):
                continue
            number = _text(snap.get("number")).upper()
            self.sent[number].append((_stamp(event.get("completed_at")), snap))
            qb = _text(snap.get("quickbooks_number")).upper()
            if qb:
                self.numbers[qb].add(number)

    def match(self, item, row, source, trusted):
        refs = {s.upper() for s in _JS.findall(source) + _INVOICE.findall(source)}
        if not refs:
            return "No exact invoice number found. Check the original reply."
        numbers = set()
        for ref in refs:
            mapped = set(self.numbers.get(ref, ()))
            if _JS.fullmatch(ref):
                mapped.add(ref)
            if len(mapped) != 1:
                return "Check the invoice reference against the sent invoice."
            numbers.update(mapped)
        if len(numbers) != 1:
            return "The reply names more than one invoice."
        number = numbers.pop()
        if len(self.docs[number]) != 1:
            return "Check which saved invoice this customer meant."
        doc = self.docs[number][0]
        job = self.jobs.get(doc.get("job_id"))
        if (not job or (job.get("platform") or job.get("workspace") or "pds") != "pds"
                or not _active(doc) or not _active(job) or doc.get("invoice_purpose") == "materials_deposit"
                or (doc.get("job_number") and doc["job_number"] != job.get("job_number"))):
            return "Check the saved invoice and linked job."
        if ((row.get("job_id") and row["job_id"] != job["id"]) or
                set(reading.JOB.findall(source)) - {str(job.get("job_number") or "")}):
            return "The job reference conflicts with the saved invoice."
        name = _text(doc.get("customer")).casefold()
        cid = doc.get("customer_id") or job.get("customer_id")
        linked = (row.get("directory_links") or {}).get("customer_id")
        if (not name or name != _text(job.get("customer") or job.get("customer_name")).casefold()
                or any(value and value != cid for value in (doc.get("customer_id"), job.get("customer_id"), linked))):
            return "Check the customer account on the invoice, ticket and email."
        sender = item["sender"].casefold()
        if (not trusted or not sender or sender.endswith("@prioritydoors.com")
                or self.people.get(sender, set()) - {cid}):
            return "Verify the sender and customer before choosing an invoice."
        received = _stamp(item["received_at"])
        delivered = []
        for at, snap in self.sent.get(number, ()):
            if ((at and received and at > received) or snap.get("job_id") != job["id"] or
                    _text(snap.get("customer")).casefold() != name or
                    (snap.get("job_number") and snap["job_number"] != job.get("job_number"))):
                continue
            delivered.append(snap)
        qb = refs - {number}
        if qb:
            delivered = [s for s in delivered if _text(s.get("quickbooks_number")).upper() in qb]
            if not delivered or len(qb) > 1:
                return "Check the QuickBooks number on the sent invoice."
        contact = any(sender in reading.addresses(str(job.get(k) or "").replace(";", ","))
                      for k in ("contact_email", "email", "customer_email", "invoice_email"))
        recipient = any(sender in (reading.addresses(s.get("to_recipients") or s.get("to")) |
                                   reading.addresses(s.get("cc_recipients"))) for s in delivered)
        if not (recipient or contact or cid and self.people.get(sender) == {cid}):
            return "Sender does not match a saved customer contact or invoice recipient."
        item.update(number=number, invoice_reference=next(iter(qb), number), job_id=job["id"],
                    job_number=job.get("job_number") or "", customer=doc["customer"])
        return ""


def _file_text(db, case, file, budget):
    text = str(file.get("excerpt") or "")
    name = str(file.get("name") or "")
    if (not name.lower().endswith(".pdf") or (text and len(text) < 1400)
            or not budget[0] or not file.get("id")):
        return text
    # Use the already extracted intake text in normal operation. Only revisit
    # a small number of truncated/legacy PDFs, never external URLs or OCR.
    budget[0] -= 1
    found = db.execute("SELECT content FROM files WHERE case_id=? AND id=? AND name=? "
                       "AND length(content) BETWEEN 5 AND 3145728", (case, file["id"], name)).fetchone()
    if found and bytes(found[0][:1024]).lstrip().startswith(b"%PDF-"):
        from app.routers.pds_moses_center import read_attachment
        return read_attachment(name, found[0], [])[0][:24000] or text
    return text


def _read(db, row, budget):
    if (row.get("channel", "Email") != "Email" or row.get("reply_example") or row.get("moses_cc")
            or any(row.get(k) in ("Spam", "Trash", "Denied") for k in ("kind", "lane", "state", "inbox_folder"))):
        return
    subject, body, sender = (str(row.get(k) or "") for k in ("subject", "body", "sender"))
    if _SKIP.search(subject):
        return
    attachments = [f for f in row.get("files", []) if isinstance(f, dict) and f.get("id")
                   and str(f.get("name") or "").lower().endswith((".pdf", ".png", ".jpg", ".jpeg", ".webp"))]
    file_topic = any(_TOPIC.search(str(f.get("name")) + " " + str(f.get("excerpt"))) for f in attachments)
    if not (file_topic or _TOPIC.search(subject) or _TOPIC.search(body)):
        return
    forwarded, original, _ = reading.forward(subject, body, sender)
    newest = reading.reply_request(subject, body, sender)
    title = subject
    if forwarded and row.get("mail_trust") == "office":
        # A staff member can replace the subject when forwarding. Consider the
        # first original Subject for invoice identity, never its quoted PO.
        for line in original.lstrip().splitlines()[:12]:
            line = line.lstrip("> ").strip()
            if not re.match(r"^(?:To|Sent|Date|Cc|Subject|Reply-To|Message-ID):", line, re.I):
                break
            if line.casefold().startswith("subject:"):
                title += "\n" + line[8:508].strip()
                break
    context = title + "\n" + newest
    mentioned = _TOPIC.search(context)
    if not mentioned and not file_topic:
        return
    # Vendors and automatic confirmations often contain both a PO and an
    # invoice number. Do not turn them into a customer correction queue.
    reply = bool(re.match(r"^\s*(?:(?:fw|fwd)\s*:\s*)*re\s*:", subject, re.I))
    if not (_JS.search(context) or _CHANGE.search(context) or reply or file_topic):
        return
    if (row.get("kind") in {"Shipment", "Will-call pickup", "Order confirmation", "Supplier bill", "Expense receipt"}
            and not (_JS.search(context) or reply or _EXPLICIT.search(context)
                     or re.search(r"\bre[- ]?(?:submit|upload)\b", newest, re.I))):
        return
    evidence, files, conditions = [], [], [title, newest]
    verify_file = False
    for file in attachments[:6]:
        text = _file_text(db, row["id"], file, budget)
        name = file.get("name", "")
        if not (_TOPIC.search(name + "\n" + text) or mentioned and name.lower().endswith(".pdf")):
            continue
        files.append(dict(id=file["id"], name=name))
        # A status stamp may be the only legible part of a scanned PO.
        conditions.extend((name, text))
        if (not text.strip() or len(text) in (1400, 24000) or any("Verify the scanned text" in warning and name in warning
                                   for warning in row.get("warnings", []))):
            verify_file = True
        if _TOPIC.search(text) and not re.match(r"^\s*(?:tax |commercial )?invoice\b", text, re.I):
            evidence.append(text)
    context += "\n" + "\n".join(evidence)
    invoice = bool(_INVOICE.search(context) or _JS.search(context) or re.search(r"\binvoice\b", context, re.I))
    if not invoice and not (mentioned and _CHANGE.search(subject + " " + newest)):
        return
    if not newest and not files and not (_CHANGE.search(subject) and not re.match(r"^\s*re:", subject, re.I)):
        return
    if not (_CHANGE.search(context) or _ORDER.search(newest) or evidence or files and invoice):
        return
    if not mentioned and not evidence:
        return
    trusted = not row.get("entered_by")
    if forwarded:
        sender = forwarded.get("original_sender") or ""
        trusted = trusted and row.get("mail_trust") == "office"
    if len(reading.addresses(sender)) != 1:
        trusted = False
    sender = reading.mailbox(sender)[1]
    item = dict(id=row["id"], version=row.get("version", 1), number="", job_id="", job_number="",
                customer="", invoice_reference="", linked_job_id=row.get("job_id") or "",
                sender=sender, subject=subject, received_at=row.get("received_at") or row.get("created") or "",
                files=files, po_number="", amount="", evidence=_text(newest)[:420], warning="")
    content = newest + "\n" + "\n".join(evidence)
    if not reply and not forwarded and _EXPLICIT.search(subject):
        # A new, explicitly titled PO can carry a number in the subject.
        # A reply subject, especially our own original PO request, cannot.
        content = subject + "\n" + content
    # Preserve an identifier such as PO-8849 rather than treating its
    # prefix as the field label. A separate PO label wins when nested.
    orders = {}
    alternative = False
    monetary = bool(_RAISE.search(_text(content)))
    for match in _ORDER.finditer(content):
        value = match[1] or match[2]
        # A revised dollar limit can look like an order identifier, including
        # a thousands separator that ends the identifier match prematurely.
        if (re.fullmatch(r"\d+\.\d+", value)
                or value.isdigit() and re.match(r",\d|\s*(?:USD|dollars?)\b", content[match.end():], re.I)):
            monetary = True
            continue
        orders[value.casefold()] = value
        if _ALTERNATIVE.match(content, match.end()):
            alternative = True
    amounts = {format(Decimal(s.replace(",", "")), ".2f") for s in _AMOUNT.findall(content)}
    # Check the newest text and its supporting documents separately. A literal
    # identifier such as OLD-1 is not itself a statement about validity.
    caution = any(_RISK.search(_text(_ORDER.sub(" PO ", _SAME.sub(" PO ", part)))) for part in conditions)
    if caution or alternative or len(orders) > 1 or len(amounts) > 1 or len(attachments) > 6:
        item["warning"] = "Check the original reply for conflicting numbers, conditions or amounts."
    elif monetary:
        item["warning"] = "This may be a dollar limit. Confirm the PO number in the original reply."
    else:
        if orders:
            po = next(iter(orders.values()))
            if not _JS.fullmatch(po) and not re.fullmatch(r"\d{1,4}[./-]\d{1,2}[./-]\d{1,4}", po):
                item["po_number"] = po
        if amounts:
            item["amount"] = amounts.pop()
        if _PRICE_CHANGE.search(_text(newest)):
            item["warning"] = "Check the requested amount change. Updating the PO leaves invoice charges unchanged."
        elif verify_file:
            item["warning"] = "Verify the original attachment before confirming the PO and amount."
    if not item["evidence"]:
        item["evidence"] = _text("\n".join(evidence))[:420] or "Check the attached PO."
    return item, context, trusted, bool(_SAME.search(newest))


def candidates(request):
    """Newest first. An unverified message can never supply a job or new PO."""
    pds_center_access.require(request)
    path = Path(request.app.state.data_dir) / "moses_intake.sqlite3"
    if not path.is_file():
        return []
    index = None
    result = []
    budget = [12]
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=3)) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cases'").fetchone():
                return []
            rows = db.execute("SELECT id,source,data FROM cases WHERE data LIKE '%invoice%' OR data LIKE '%JS%' "
                              "OR data LIKE '%purchase order%' OR data LIKE '%PO %' "
                              "OR data LIKE '%PO#%' OR data LIKE '%PO:%' OR data LIKE '%PO\"%' ORDER BY rowid DESC")
            for ident, source, data in rows:
                row = json.loads(data)
                if row.get("id") != ident or row.get("invoice_po_action") or str(source).startswith("manual-"):
                    continue
                parsed = _read(db, row, budget)
                if not parsed:
                    continue
                item, context, trusted, same = parsed
                if index is None:
                    index = _Invoices(request)
                reason = index.match(item, row, context, trusted)
                if reason:
                    item.update(warning=reason, po_number="", amount="")
                elif not item["warning"] and not item["po_number"]:
                    current = index.docs[item["number"]][0].get("po_number")
                    prior = {(m[1] or m[2]).casefold() for m in _ORDER.finditer(item["subject"])}
                    if same and current and not item["files"] and not prior - {_text(current).casefold()}:
                        item["po_number"] = current
                    else:
                        item["warning"] = "Check the original reply for the revised PO number."
                result.append(item)
    except (sqlite3.Error, ValueError, OSError, TypeError, AttributeError, KeyError) as exc:
        raise HTTPException(503, "Customer PO replies could not be verified. Check the Moses inbox.") from exc
    return sorted(result, key=lambda x: _stamp(x["received_at"]), reverse=True)
