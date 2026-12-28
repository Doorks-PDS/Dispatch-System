"""Jobsite tax from document PDFs and matching PDS payment records."""
from collections import Counter, defaultdict
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
from pathlib import Path
import calendar
import csv
import io
import re

from fastapi import HTTPException
from app.services.pds_invoice_purpose import is_invoice_copy
from app.services import pds_document_activity as activity
from app.services.pds_tax_cities import REVIEW, city_for, classify
from app.services.documents_store import document_amounts

CENT = Decimal("0.01")
ZERO = Decimal("0.00")
MONEY_FIELDS = ("ar_billed_tax", "taxable", "exempt_sales", "invoice_tax", "saved_invoice_tax", "estimate_tax", "payments", "payment_tax_share")


def bounds(period, month="", year="", start="", end=""):
    today = datetime.now(activity.LOCAL_ZONE).date()
    try:
        if period == "all":
            return "", ""
        if period == "month":
            chosen = date.fromisoformat((month or today.strftime("%Y-%m")) + "-01")
            return chosen.isoformat(), chosen.replace(day=calendar.monthrange(chosen.year, chosen.month)[1]).isoformat()
        if period == "year":
            y = int(year or today.year)
            return date(y, 1, 1).isoformat(), date(y, 12, 31).isoformat()
        if period == "range" and date.fromisoformat(start) <= date.fromisoformat(end):
            return date.fromisoformat(start).isoformat(), date.fromisoformat(end).isoformat()
    except (ValueError, TypeError, OverflowError):
        pass
    raise HTTPException(422, "Choose a valid reporting period and chronological dates.")


def records(request, filename):
    rows = activity._read(Path(request.app.state.data_dir) / filename, filename, [])
    if not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows):
        raise HTTPException(503, "The report source could not be read: " + filename)
    return rows


def tax_details(doc, job):
    """Match the actual PDF's displayed cents, including legacy float rounding."""
    items = doc.get("items")
    if not isinstance(items, list) or not items or len(items) > 150:
        return None
    try:
        lines = []
        for item in items:
            qty, price = float(item["qty"]), float(item["rate"])
            flag = item.get("taxable", True)
            if not (0 < qty <= 10_000_000 and 0 <= price <= 10_000_000 and isinstance(flag, bool)):
                return None
            lines.append(dict(total=qty * price, taxable=flag))
        rate = float(doc["tax_rate"])
        if not 0 <= rate <= 15:
            return None
        _, taxable, tax, total = document_amounts(lines, rate)
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    explicit = str(doc.get("service_address") or "").strip()
    legacy = str(doc.get("address") or "").strip()
    linked = str((job or {}).get("address") or "").strip()
    # A historical job may have moved since issue. A conflicting address
    # requires review, even when the customer has only one site on file today.
    site = explicit or (linked if linked and (not legacy or legacy.casefold() == linked.casefold()) else "")
    return dict(tax_exemption=doc.get("tax_exemption") or "", address=site, date=str(doc.get("date") or ""), rate=f"{rate:g}",
                taxable=f"{taxable:.2f}", tax=f"{tax:.2f}", gross=f"{total:.2f}")


def report(request, period="month", month="", year="", start="", end=""):
    from app.routers.pds_office_reports import access
    if request.session.get("active_platform")!="pds":
        raise HTTPException(403,"PDS workspace required")
    if not access(request)["unlocked"]:
        raise HTTPException(403, "Sales Tax requires the office report PIN")
    lo, hi = bounds(period, month, year, start, end)
    docs = activity._records(activity._configured_path(request, "documents_store", "index_path", "documents_index.json"), "Documents", "items")
    jobs = activity._records(activity._configured_path(request, "calendar_store", "path", "calendar_jobs.json"), "Jobs", "jobs")
    pdf_dir = activity._configured_path(request, "documents_store", "dir", "documents")
    warnings = Counter()
    sources = defaultdict(list)
    accepted = defaultdict(list)
    for doc in docs:
        key = activity._key(doc.get("type"), doc.get("number"))
        if key and doc.get("workspace") in (None, "", "pds"):
            sources[key].append(doc)
        elif not key and doc.get("type") in ("invoice", "estimate"):
            warnings["Documents without a usable number (all history)"] += 1
    indexed = {str(d.get("filename") or "") for d in docs}
    orphan_count = sum(1 for path in pdf_dir.glob("*.pdf") if path.name not in indexed and
                       re.fullmatch(r"(?:JS|RE)[0-9]+",path.stem,re.I))
    if orphan_count:
        warnings["Numbered PDFs without document index entries (all history)"] = orphan_count
    for attempt in records(request, "moses_pds_document_delivery_actions.json"):
        snap = attempt.get("snapshot") or {}
        if not isinstance(snap, dict):
            raise HTTPException(503, "Document send history is invalid")
        if is_invoice_copy(snap):
            continue
        key = activity._key(snap.get("kind"), snap.get("number"))
        if key and snap.get("workspace") in (None, "", "pds") and attempt.get("state") == "sent" and attempt.get("provider_message_id"):
            accepted[key].append(snap)
    rows, invoices = [], {}
    store = getattr(request.app.state, "pricing_store", None)
    pricing = store.load() if store else {}
    known = {v["city"].strip().casefold(): v["city"].strip() for v in pricing.get("tax_cities", [])
             if isinstance(v, dict) and isinstance(v.get("city"), str)}
    overrides = pricing.get("reviewed_jobsite_cities", {})

    def add(row):
        stamp = activity._when(row.get("date"))
        if not stamp:
            warnings["Records without a usable date (all history)"] += 1
            if lo:
                return
        else:
            row["date"] = stamp.date().isoformat()
        if not lo or lo <= row["date"] <= hi:
            classify(row, known, overrides)
            rows.append(row)

    for kind, number in sorted(set(sources) | set(accepted)):
        group = sources[kind, number]
        snaps = accepted[kind, number]
        doc = group[0] if len(group) == 1 else {}
        job = activity._linked_job(doc, jobs)
        pdf = activity._safe_pdf(pdf_dir, number, doc.get("filename"))
        hashed = ""
        if pdf:
            try:
                path = pdf_dir / pdf
                if path.stat().st_size <= 10 * 1024 * 1024:
                    raw = path.read_bytes()
                    if raw.startswith(b"%PDF"):
                        hashed = sha256(raw).hexdigest()
            except OSError as exc:
                raise HTTPException(503, "Saved document unavailable during report") from exc
        evidence = {(s.get("source_pdf_sha256") or s.get("pdf_sha256"), s.get("customer"), s.get("job_id"), s.get("job_number")) for s in snaps}
        current = bool(hashed and any((s.get("source_pdf_sha256") or s.get("pdf_sha256")) == hashed and activity._same_identity(doc, s) for s in snaps))
        info = tax_details(doc, job) if hashed else None
        source = doc
        issue = ""
        if len(evidence) > 1 or len(group) > 1:
            issue = "Conflicting document versions"
        elif snaps:
            source = snaps[0]
            frozen = next((s.get("tax_record") for s in snaps if isinstance(s.get("tax_record"), dict)), None)
            if frozen:
                info = frozen
            elif not current:
                issue = "Issued PDF or metadata changed"
            elif info and source.get("site_address") and not doc.get("service_address"):
                info["address"] = source["site_address"]
            if not current:
                pdf = ""
        if not info:
            issue = issue or "Missing PDF or incomplete pricing"
        row = dict(number=number, customer=source.get("customer", ""), job_number=source.get("job_number", ""),
                   filename=pdf if hashed else "", date=(info or {}).get("date") or doc.get("date", ""),
                   address=(info or {}).get("address", ""), rate=(info or {}).get("rate", ""), reference="",
                   tax_exemption=(info or {}).get("tax_exemption", ""), status=issue, kind="Review" if issue else ("Estimate" if kind == "estimate" else
                       "Issued invoice" if snaps else "Saved invoice"))
        row["city"] = city_for(row["address"], known)
        row["_source"] = [kind, number]
        if not issue:
            row["gross"] = info["gross"]
            if kind == "estimate":
                row["estimate_tax"] = info["tax"]
            elif snaps:
                row.update(taxable=info["taxable"], invoice_tax=info["tax"])
                if row["tax_exemption"]:
                    row["exempt_sales"], row["taxable"] = row["taxable"], "0.00"
                invoices[number] = row
            else:
                row["saved_invoice_tax"] = info["tax"]
        add(row)

    can_read_payments = (request.state.auth_role == "office_admin" and
                         request.session.get("accounting_pin_user") == request.state.auth_user["id"])
    if can_read_payments:
        payments = [p for p in records(request, "accounting_ledger/pds/payments.json") if p.get("direction") == "received"]
        previous = defaultdict(lambda: ZERO)
        ids = Counter(p.get("id") for p in payments)
        for p in sorted(payments, key=lambda r: (str(r.get("date") or ""), str(r.get("id") or ""))):
            number = str(p.get("reference_id") or "").strip().upper()
            invoice = invoices.get(number)
            row = dict(kind="Payment", date=p.get("date", ""), customer=p.get("party", ""), number=number,
                       reference=str(p.get("id") or ""), city="Unallocated payments", status="", rate="", address="", job_number="", filename="")
            try:
                amount = Decimal(str(p.get("amount")))
                if not amount.is_finite() or amount <= 0 or not row["reference"] or ids[row["reference"]] != 1:
                    raise ValueError()
                amount = amount.quantize(CENT, rounding=ROUND_HALF_UP)
            except (ArithmeticError, ValueError):
                row.update(kind="Review", status="Check payment amount or identity")
                add(row)
                continue
            row["payments"] = str(amount)
            if invoice and str(invoice["customer"]).strip().casefold() == str(row["customer"]).strip().casefold() and Decimal(invoice["gross"]) > 0 and activity._when(row["date"]):
                for field in ("city", "rate", "address", "job_number", "filename", "tax_exemption"):
                    row[field] = invoice[field]
                row["_source"] = ["invoice", number]
                if invoice.get("city_hint"):
                    row["city"] = invoice["city_hint"]
                gross, tax = Decimal(invoice["gross"]), Decimal(invoice["invoice_tax"])
                before = previous[number]
                after = min(gross, before + amount)
                def share(paid):
                    return (tax * paid / gross).quantize(CENT, rounding=ROUND_HALF_UP)
                row["payment_tax_share"] = str(share(after) - share(before))
                previous[number] = after
                if before + amount > gross:
                    row["status"] = "Amount above invoice total excluded from tax allocation"
            else:
                row["status"] = "No unique issued invoice and customer match"
            add(row)

    include_receivables = getattr(request, "query_params", {}).get("billed_tax") == "true"
    if include_receivables:
        from app.services import pds_billed_tax
        for entry in pds_billed_tax.rows(request):
            site = entry["jobsite"]
            add(dict(kind="Accounts receivable", date=entry["date"], number=entry["qb_number"] or entry["number"],
                     _source=["receivable",entry["number"]], address=site, city=entry["city"] or city_for(site, known), rate="", customer=entry["customer"],
                     job_number=entry["job_number"], reference="", filename="", status="", ledger_source="QuickBooks" if entry["qb_number"] else "Doorks", ar_billed_tax=entry["tax"]))

    fields = MONEY_FIELDS if include_receivables else MONEY_FIELDS[1:]
    grouped = defaultdict(lambda: {k: ZERO for k in fields})
    totals = {k: ZERO for k in fields}
    for row in rows:
        group = grouped[(REVIEW, "", "") if row["city"] == REVIEW else (row["city"], row["rate"], row.get("tax_exemption", ""))]
        for key in fields:
            value = Decimal(row.get(key, "0"))
            group[key] += value
            totals[key] += value
    return dict(period=period, start=lo, end=hi, totals={k: str(v) for k, v in totals.items()},
                cities=[dict(city=city, rate=rate, tax_exemption=exemption, **{k: str(v) for k, v in sums.items()}) for (city, rate, exemption), sums in sorted(grouped.items())],
                rows=sorted(rows, key=lambda r: (r["date"], r["number"]), reverse=True),
                review_count=sum(bool(r.get("status") or r["city"]=="Jobsite needs review") for r in rows),
                payments_visible=can_read_payments, warnings=dict(warnings), tax_cities=pricing.get("tax_cities", []))


def export(data):
    stream = io.StringIO(newline="")
    fields = ("date", "kind", "number", "customer", "job_number", "address", "city", "rate", "tax_exemption", "gross",
              *MONEY_FIELDS, "reference", "status")
    writer = csv.writer(stream)
    writer.writerow(fields)
    for row in data["rows"]:
        values = [str(row.get(key, "")) for key in fields]
        writer.writerow(["'" + s if s.lstrip().startswith(("=", "+", "-", "@")) or s.startswith(("\t", "\r", "\n")) else s for s in values])
    return stream.getvalue()
