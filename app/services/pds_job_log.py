"""Monthly PDS dispatch register. Stored atomically with the ticket and number counter."""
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
    return {**{k: job.get(k, "") for k in keys}, "job_number": job["job_number"],
            "description": job.get("job_notes") or job.get("description", ""),
            "entered_by": job.get("created_by_name") or job.get("created_by", "")}


def record(data, job):
    number = job["job_number"]
    day = office_day()
    data.setdefault("job_log", {})[reference(number) or number] = {
        **snapshot(job), "job_id": job["id"], "month": month_of(number, day),
        "logged_date": day, "source": "dispatch"}


def entries(data, month):
    jobs = {job["id"]: job for job in data["jobs"] if job.get("id")}
    rows = []
    for entry in data.get("job_log", {}).values():
        if entry["month"] != month:
            continue
        row = dict(entry)
        job = jobs.get(entry.get("job_id"))
        if job and job.get("job_number") == entry["job_number"] and job.get("kind") == "dispatch":
            row.update(snapshot(job), status=job.get("status", ""))
        else:
            row.pop("job_id", None)
        rows.append(row)
    def sequence(row):
        standard = reference(row["job_number"])
        return int(standard.split("-")[1]) if standard else 0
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
