"""Supplier-bill intake and downloads from existing PDS records."""
import asyncio
import csv
import io
import os
import re
from datetime import date
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode

from fastapi import HTTPException, UploadFile
from fastapi.responses import Response

from app.routers import accounting, accounting_ledger as ledger
from app.services import moses_chat_files as files, moses_data_center as center
from app.services.pds_conversation_tasks import ask, review

BILL = re.compile(r"\b(?:upload|attach|file|record|save|enter|add)\b.*?\b(?:vendor|supplier)\s+(?:bill|invoice)\b", re.I)


def export_kind(message):
    if not re.search(r"\b(?:csv|spreadsheet|export)\b", message, re.I):
        return ""
    for kind,pattern in (("movements",r"\b(?:inventory|van stock|stock movements?)\b"),
                         ("bills",r"\b(?:supplier|vendor) bills?\b"),("sales_tax",r"\bsales tax\b")):
        if re.search(pattern,message,re.I):
            return kind
    return ""


def download(request, task, message):
    kind = task["fields"].setdefault("dataset", export_kind(message))
    if kind == "bills":
        ledger.guard(request, "pds")
    elif kind == "sales_tax":
        from app.routers.pds_office_reports import access
        if not access(request)["unlocked"]:
            raise HTTPException(403, "Unlock Sales Tax in the Data Center to export this report.")
    else:
        from app.routers.pds_van_stock import _guard
        _guard(request)
    try:
        period = center.period_for(message)
    except ValueError:
        return ask(task, "period", "Which month, year or pair of YYYY-MM-DD dates should I export?")
    path, label = {
        "movements":("/pds-van-stock/movements.csv", "Van stock movement history"),
        "bills":("/accounting-ledger/pds/bills/export.csv", "Supplier bills"),
        "sales_tax":("/pds-office-reports/sales-tax.csv", "Sales tax"),
    }[kind]
    task["download"] = path + "?" + urlencode(period)
    task["finished"] = True
    return label + " CSV · " + ("all time" if period["period"] == "all" else " to ".join(list(period.values())[1:]))


def csv_report(name, rows, fields, dates, date_key):
    from app.services.pds_tax_report import bounds
    from app.services.pds_document_activity import _when
    start, end = bounds(**dates)
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    writer.writerow(fields)
    for row in rows:
        day = _when(row.get(date_key) or row.get("created_at"))
        if start and (not day or not start <= day.date().isoformat() <= end):
            continue
        values = [row.get(key, "") for key in fields]
        writer.writerow(["'"+v if isinstance(v,str) and (v.lstrip().startswith(("=", "+", "-", "@"))
                         or v.startswith(("\t","\r","\n"))) else v for v in values])
    return Response(stream.getvalue(), media_type="text/csv", headers={"Cache-Control":"private, no-store",
                    "Content-Disposition":f'attachment; filename="pds-{name}.csv"'})


def suggest(request, meta, folder):
    if not os.getenv("OPENAI_API_KEY","").strip():
        return {}
    with (folder / "original").open("rb") as original:
        upload = UploadFile(original, filename=meta["name"])
        try:
            result = asyncio.run(accounting.extract("statements",request,upload,None))["fields"]
        except HTTPException:
            return {}
    lines = result.get("transactions", [])
    if len(lines) != 1 or result.get("document_type","").lower() not in {"vendor bill","supplier bill","invoice"}:
        return {}
    line = lines[0]
    return {k:v for k,v in {"supplier":line.get("vendor") or result.get("issuer"),"bill_number":line.get("receipt_number"),
            "amount":line.get("amount"),"bill_date":line.get("date")}.items() if v}


def bill(request, task, message, confirm):
    ledger.guard(request,"pds")
    fields=task["fields"]
    file=task.get("file")
    if file and fields.get("source") != file:
        meta,folder=files.read(request,file,task["thread"])
        (folder / "supplier_bill").touch(exist_ok=True)
        # Keep details dictated before the first attachment. A replacement file starts a fresh review.
        prior=dict(fields) if not fields.get("source") else {}
        fields.clear()
        fields.update(suggest(request, meta, folder))
        fields.update(prior, source=file)
    patterns = {
        "supplier":r"(?:\bsupplier\s*[:=]\s*|\bfrom\s+)(.+?)(?=\s*[,;]|\s+(?:bill|invoice)\s*#|$)",
        "bill_number":r"\b(?:bill|invoice)(?:\s+number)?\s*[:=#]\s*([\w./-]+)",
        "amount":r"(?:\b(?:amount|total)\s*[:=]?\s*\$?|\$)(\d[\d,]*(?:\.\d{1,2})?)(?=\s|[,;.]?(?:\s|$))",
        "bill_date":r"\bdate\s*[:=]?\s*(\d{4}-\d{2}-\d{2})\b"
    }
    for key,pattern in patterns.items():
        found=re.search(pattern,message,re.I)
        if found:
            fields[key]=found[1].strip().rstrip(".")[:200]
    if not file:
        return ask(task,"file","Choose the supplier bill or drop the photo or PDF into this chat.")
    meta,folder=files.read(request,file,task["thread"])
    try:
        total=Decimal(str(fields.get("amount","")).replace(",",""))
        if not total.is_finite() or not 0<total<=100000000 or total.as_tuple().exponent < -2:
            raise InvalidOperation
        if fields.get("bill_date"):
            date.fromisoformat(fields["bill_date"])
    except (InvalidOperation,ValueError):
        total=None
    if not total or not fields.get("supplier") or not fields.get("bill_number"):
        return ask(task,"details","Enter or correct the bill details, for example “Supplier: SecLock, bill #A123, total $240, date 2026-12-01”.")
    record=dict(supplier=fields["supplier"],bill_number=fields["bill_number"],amount=format(total,".2f"),
                bill_date=fields.get("bill_date",""),status="Open")
    title=f"{record['supplier']} · bill #{record['bill_number']} · " + "$" + format(total,",.2f")
    if not confirm:
        return review(task, f"File {meta['name']} under Supplier Bills as open?\n{title}\nBill date: {record['bill_date'] or 'unspecified'}")
    ledger._create("pds","bills",request,record,original=(meta,folder))
    task["finished"]=True
    return f"Filed {title} with its original under Supplier Bills. Balance recorded as open."
