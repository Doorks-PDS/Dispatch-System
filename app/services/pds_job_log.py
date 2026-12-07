"""Monthly PDS dispatch register. Stored atomically with the ticket and number counter."""
from collections import Counter
from datetime import datetime
from zoneinfo import ZoneInfo

import csv
import io
import re
from app.services.pds_sick_leave import office_today


def office_day():
    return office_today().isoformat()


def reference(value):
    match = re.fullmatch(r"(0[1-9]|1[0-2])[-/ ]?([0-9]{2})\s*[-–—]\s*0*([1-9][0-9]{0,8})", str(value).strip())
    return f"{match[1]}{match[2]}-{int(match[3])}" if match else ""


def month_of(number, fallback):
    standard = reference(number)
    return f"20{standard[2:4]}-{standard[:2]}" if standard else fallback[:7]


def snapshot(job):
    keys = ("customer", "customer_id", "caller_name", "caller_contact_id", "contact", "contact_id", "address", "created_by")
    row = {k: str(job.get(k) or "").strip() for k in keys}
    row.update(job_number=job["job_number"], description=job.get("job_notes") or job.get("description") or "",
               entered_by=job.get("created_by_name") or row["created_by"])
    if not row["caller_name"]:
        row.update(caller_name=row["contact"], caller_contact_id=row["contact_id"])
    return row


def entry_key(log, job):
    number = reference(job["job_number"]) or job["job_number"]
    entry = log.get(number)
    if not entry or entry.get("job_id") == job["id"]:
        return number
    return f"{number}:{job['id']}"


def record(data, job, day=None):
    log = data.setdefault("job_log", {})
    number = job["job_number"]
    if day is None:
        day = office_day()
    log[entry_key(log, job)] = {**snapshot(job), "job_id": job["id"], "month": month_of(number, day),
                                "logged_date": day, "source": "dispatch"}


def intake_date(job):
    for key in ("created_at", "date"):
        try:
            when = datetime.fromisoformat(str(job.get(key) or ""))
        except ValueError:
            continue
        if when.tzinfo:
            when = when.astimezone(ZoneInfo("America/Los_Angeles"))
        return when.date().isoformat()
    return ""


def compile_current(data):
    """Backfill from actual calendar tickets, without allocating or renumbering jobs."""
    log = data.setdefault("job_log", {})
    candidates = []
    for job in data["jobs"]:
        if not isinstance(job, dict) or not job.get("id") or not job.get("job_number"):
            continue
        if (job.get("platform") or "pds") != "pds" or (job.get("kind") or "dispatch") != "dispatch":
            continue
        if not reference(job["job_number"]) and not intake_date(job):
            continue
        candidates.append(job)
    numbers = Counter(reference(j["job_number"]) or j["job_number"] for j in candidates)
    for job in candidates:
        number = reference(job["job_number"]) or job["job_number"]
        job["pds_register"] = True
        if not job.get("caller_name") and job.get("contact"):
            job.update(caller_name=job["contact"], caller_contact_id=job.get("contact_id") or "")
        previous = log.get(number, {})
        if previous.get("source") == "csv" and numbers[number] == 1:
            # A single matching ticket can open from the original worksheet row.
            log[number] = {**previous, "job_number": job["job_number"], "job_id": job["id"], "source": "dispatch",
                           "csv_fields": {k: v for k, v in previous.items() if k in COLUMNS}}
        key = entry_key(log, job)
        if key not in log:
            record(data, job, intake_date(job))
    return len(candidates)


def live_snapshot(entry, job):
    fresh = snapshot(job)
    for key, value in entry.get("csv_fields", {}).items():
        if not fresh.get(key) and key != "logged_date":
            fresh[key] = value
    return fresh


def entries(data, month):
    jobs = {job["id"]: job for job in data["jobs"] if job.get("id")}
    groups = {}
    for record_key, entry in data.get("job_log", {}).items():
        if entry["month"] != month:
            continue
        row = dict(entry)
        job = jobs.get(entry.get("job_id"))
        if job and job.get("job_number") == entry["job_number"] and (job.get("kind") or "dispatch") == "dispatch":
            row.update(live_snapshot(row, job), status=job.get("status", ""))
        else:
            row.pop("job_id", None)
            row["record_key"]=record_key
        if not row.get("caller_name") and row.get("contact"):
            row.update(caller_name=row["contact"], caller_contact_id=row.get("contact_id", ""))
        number = reference(row["job_number"]) or row["job_number"]
        groups.setdefault(number, []).append(row)
    rows = []
    for same_number in groups.values():
        # Old records can share a number. Keep every original ticket accessible under one reference.
        same_number.sort(key=lambda r: (bool(r.get("job_id")), r.get("logged_date") or ""), reverse=True)
        first, *others = same_number
        if others:
            first["other_records"] = others
        rows.append(first)
    def sequence(row):
        standard = reference(row["job_number"])
        return (int(standard.split("-")[1]) if standard else 0, row.get("logged_date") or "", row.get("job_number") or "")
    return sorted(rows, key=sequence, reverse=True)


def directory_links(crm, fields):
    """Only bind unambiguous names within the identified customer."""
    for id_key in ("contact_id", "caller_contact_id"):
        fields.pop(id_key, None)
    if not hasattr(crm, "list_customers") or not fields.get("customer"):
        return
    name = lambda v: " ".join(str(v or "").casefold().split())
    matches = [c for c in crm.list_customers() if name(c.get("company_name")) == name(fields["customer"])
               and (not fields.get("customer_id") or fields["customer_id"] == c.get("id"))]
    if len(matches) != 1:
        fields.pop("customer_id", None)
        return
    customer_id = matches[0]["id"]
    fields["customer_id"] = customer_id
    contacts = crm.list_contacts(customer_id=customer_id) if hasattr(crm, "list_contacts") else []
    for key, id_key in (("caller_name", "caller_contact_id"), ("contact", "contact_id")):
        found = [c for c in contacts if fields.get(key) and name(c.get("name")) == name(fields[key])]
        if len(found) == 1:
            fields[id_key] = found[0]["id"]


COLUMNS = {
    "job_number": ("job number", "job #", "job no", "job id", "job reference", "number"),
    "customer": ("customer", "company", "customer name", "company name", "account"),
    "description": ("description", "job description", "scope", "issue", "work requested", "job notes", "notes"),
    "entered_by": ("entered by", "logged by", "taken by", "dispatcher", "created by", "employee"),
    "caller_name": ("caller", "caller name", "called in by", "called by", "requested by", "who called"),
    "contact": ("on-site contact", "onsite contact", "site contact", "contact"),
    "address": ("address", "site address", "job address", "location"),
    "logged_date": ("date", "date entered", "date called", "logged date", "job date"),
}


def parse_csv(content, month, selected):
    if not content:
        raise ValueError("Choose a CSV containing job numbers.")
    try:
        raw = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        raw = content.decode("cp1252")
    if "\0" in raw:
        raise ValueError("Export the worksheet as a CSV UTF-8 file.")
    try:
        dialect = csv.Sniffer().sniff(raw[:4096], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.reader(io.StringIO(raw, newline=""), dialect, strict=True)
    headers = next((r for r in reader if any(s.strip() for s in r)), [])
    if not headers or len(headers) > 100:
        raise ValueError("The CSV needs a header row with at most 100 columns.")
    def key(s):
        return re.sub(r"[^a-z0-9]+", "", s.lower().replace("#", "number"))
    mapping = {}
    for field, aliases in COLUMNS.items():
        if field in selected:
            index = selected[field]
            if index is not None and (type(index) != int or not 0 <= index < len(headers)):
                raise ValueError("Choose a column from this file.")
        else:
            index = next((i for i, h in enumerate(headers) if key(h) in {key(a) for a in aliases}), None)
        if index is not None:
            mapping[field] = index
    if len(set(mapping.values())) != len(mapping):
        raise ValueError("Map each CSV column to one field.")
    output = {"headers": headers, "mapping": mapping, "rows": [], "errors": [], "repeats": 0}
    if "job_number" not in mapping:
        return output
    seen = {}
    for values in reader:
        if not any(v.strip() for v in values):
            continue
        if reader.line_num > 20000:
            raise ValueError("Upload one month at a time (up to 20,000 lines).")
        row = {field: values[i].strip() if i < len(values) else "" for field, i in mapping.items()}
        number = row["job_number"]
        if re.fullmatch(r"[0-9]{1,9}", number):
            number = f"{month[5:7]}{month[2:4]}-{number}"
        number = reference(number)
        if not number or month_of(number, "") != month or len(values) > len(headers):
            if len(output["errors"]) < 10:
                output["errors"].append(f"Line {reader.line_num}: check the job number, selected month and column count.")
            continue
        row.update(job_number=number, month=month, source="csv")
        row["extra"] = [[headers[i] or f"Column {i+1}", value.strip()] for i, value in enumerate(values)
                        if i not in mapping.values() and value.strip()]
        if number in seen:
            if row != seen[number] and len(output["errors"]) < 10:
                output["errors"].append(f"Line {reader.line_num}: two different rows use {number}.")
            output["repeats"] += 1
        else:
            seen[number] = row
            output["rows"].append(row)
    return output
