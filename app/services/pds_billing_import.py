"""Preview and apply PDS billing recipients from a verified Desktop list or an office CSV."""

from collections import Counter, defaultdict
from contextlib import nullcontext
import csv
import hashlib
import io
import json

from fastapi import HTTPException
from app.services import pds_desktop_directory as directory
from app.services import pds_quickbooks_bridge as qb
from app.services.file_transaction import file_transaction
from app.services.moses_pds_document_email import _mailboxes


FIELDS = ("invoice_email", "invoice_cc")
HEADERS = {
    "company": "company",
    "company name": "company",
    "customer": "company",
    "customer name": "company",
    "customer full name": "company",
    "full name": "company",
    "doorks id": "local",
    "customer id": "local",
    "invoice email": "invoice_email",
    "ap email": "invoice_email",
    "billing email": "invoice_email",
    "main email": "invoice_email",
    "email address": "invoice_email",
    "email": "invoice_email",
    "e mail": "invoice_email",
    "cc": "invoice_cc",
    "cc e mail": "invoice_cc",
    "cc email address": "invoice_cc",
    "cc email": "invoice_cc",
    "invoice cc": "invoice_cc",
    "billing cc": "invoice_cc",
}


def normalized(value):
    return " ".join(str(value or "").split()).casefold()


def parsed_fields(email, cc):
    to = _mailboxes(email, field="Invoice To")
    copies = _mailboxes(cc, field="Invoice CC")
    copies = [address for address in copies if address.casefold() not in {item.casefold() for item in to}]
    if len(to) + len(copies) > 11:
        raise HTTPException(422, "Reduce the billing list to leave room for the invoice archive.")
    return {"invoice_email": "; ".join(to), "invoice_cc": "; ".join(copies)}


def csv_rows(text, customers):
    headers = csv.reader(io.StringIO(text.lstrip("\ufeff")), strict=True)
    columns = next(headers, [])
    mapped = [HEADERS.get(normalized(x.replace("_", " ").replace("-", " "))) for x in columns]
    known = [key for key in mapped if key]
    if (
        len(set(known)) != len(known)
        or not {"company", "local"}.intersection(known)
        or not set(FIELDS).intersection(known)
    ):
        raise HTTPException(
            422,
            "Use one Company Name or Doorks ID column and a billing Email or CC column. Remove duplicate billing columns.",
        )
    names = defaultdict(list)
    for cid, customer in customers.items():
        names[normalized(customer.get("company_name"))].append(cid)
    result = []
    for values in headers:
        if not any(values):
            continue
        if len(result) >= 10000:
            raise HTTPException(422, "Split CSV files larger than 10,000 rows.")
        if len(values) != len(mapped):
            raise HTTPException(422, f"Check the column count on CSV line {headers.line_num}.")
        row = {key: value.strip() for key, value in zip(mapped, values) if key}
        name, cid = row.get("company", ""), row.get("local", "")
        if cid:
            if cid not in customers or (
                name and normalized(name) != normalized(customers[cid]["company_name"])
            ):
                cid = ""
        elif len(matches := names.get(normalized(name), [])) == 1:
            cid = matches[0]
        result.append((cid, name, row.get("invoice_email", ""), row.get("invoice_cc", "")))
    if not result:
        raise HTTPException(422, "The CSV contains no customer rows.")
    return result


def desktop_rows(request, record, customers, include_names):
    scope, run = directory.company_scope(record), record["directory"]["run"]
    with directory.connection(request) as db:
        links = dict(
            db.execute("SELECT local,remote FROM links WHERE company=? AND kind='customers'", (scope,))
        )
        local_by_remote = defaultdict(list)
        for local, remote in sorted(links.items()):
            local_by_remote[remote].append(local)
        records = [
            json.loads(r[0])
            for r in db.execute(
                "SELECT data FROM names WHERE run=? AND entity='Customer' ORDER BY id", (run,)
            )
        ]
    names = defaultdict(list)
    for cid, local in customers.items():
        names[normalized(local.get("company_name"))].append(cid)
    remote_counts = Counter(normalized(r["name"]) for r in records)
    result, matches, unmatched = [], {}, 0
    for remote in records:
        key = normalized(remote["name"])
        locals_for_payer = local_by_remote.get(remote["id"], [])
        how = "Linked ListID"
        if not locals_for_payer and include_names and key and remote_counts[key] == 1 and len(names[key]) == 1:
            proposed = names[key][0]
            if proposed not in links:
                locals_for_payer, how = [proposed], "Exact company name"
        if len(locals_for_payer) > 1:
            how = "Shared billing account"
        active = [cid for cid in locals_for_payer if cid in customers]
        if not active:
            unmatched += 1
        for local in active:
            result.append((local, remote["name"], remote.get("email", ""), remote.get("cc", "")))
            matches[local] = dict(
                how=how,
                remote=remote["id"],
                qb_name=remote["name"],
                qb_address=remote.get("address", ""),
                billing_address=customers[local].get("billing_address", ""),
            )
    return result, matches, unmatched


def planned(rows, customers, scope, matches=None):
    counts = Counter(cid for cid, *_ in rows if cid)
    items = []
    for cid, name, email, cc in rows:
        customer = customers.get(cid, {})
        current = {k: str(customer.get(k) or "") for k in FIELDS}
        item = dict(id=cid, name=customer.get("company_name") or name, current=current, changes={})
        if matches and cid in matches:
            item["match"] = matches[cid]
        if not customer:
            status = "Unmatched"
        elif counts[cid] != 1:
            status = "Duplicate source"
        else:
            try:
                incoming = parsed_fields(email, cc)
                changes = {}
                for key, val in incoming.items():
                    if val and set(normalized(v) for v in _mailboxes(val, field=key)) != set(
                        normalized(v) for v in _mailboxes(current[key], field=key)
                    ):
                        changes[key] = val
                item["changes"] = changes
                status = (
                    ("Review change" if any(current[k] for k in changes) else "Ready")
                    if changes
                    else ("Up to date" if any(incoming.values()) else "No billing email")
                )
            except HTTPException:
                status = "Check email format"
        items.append(dict(item, status=status))
    token = hashlib.sha256(
        json.dumps([scope, items], sort_keys=True, ensure_ascii=True).encode()
    ).hexdigest()
    return {"revision": token, "items": items}


def batch(request, payload, *, commit=False):
    qb._admin(request)
    from_desktop = payload.source == "desktop"
    if (from_desktop and payload.csv_text) or (not from_desktop and not payload.csv_text):
        raise HTTPException(422, "Choose either the Desktop list or a CSV file.")
    crm = request.app.state.crm_store
    context = directory.profile(request) if from_desktop else nullcontext((None, {}))
    with context as (_, record), file_transaction(crm.customers_path):
        customers = {row["id"]: row for row in crm.list_customers() if row.get("id")}
        if from_desktop:
            source, matches, unmatched = desktop_rows(request, record, customers, payload.include_names)
            scope = [directory.company_scope(record), record["directory"]["run"], payload.include_names]
        else:
            matches, unmatched = {}, 0
            try:
                source = csv_rows(payload.csv_text, customers)
            except csv.Error as exc:
                raise HTTPException(422, "Invalid CSV quoting or field size.") from exc
            scope = ["csv", hashlib.sha256(payload.csv_text.encode()).hexdigest()]
        plan = planned(source, customers, scope, matches)
        plan["unmatched_desktop"] = unmatched
        if not commit:
            return plan
        if plan["revision"] != payload.revision:
            raise HTTPException(
                409, "The billing list or customer records changed. Preview the current rows."
            )
        picked = set(payload.selected)
        conflicts = set(payload.replace)
        allowed = {row["id"]: row for row in plan["items"] if row["status"] in ("Ready", "Review change")}
        if (
            not picked
            or not picked <= allowed.keys()
            or conflicts != {i for i in picked if allowed[i]["status"] == "Review change"}
        ):
            raise HTTPException(422, "Confirm each selected replacement and choose only eligible rows.")
        # One atomic replacement, retaining original file order and unrelated records.
        records = crm._load_items(crm.customers_path)
        for row in records:
            if row.get("id") in picked:
                row.update(allowed[row["id"]]["changes"])
        crm._save_items(crm.customers_path, records)
        return {"updated": len(picked)}


def fill_for_link(request, local, run, remote):
    """Read back the committed link, then copy only a reviewed, conflict-free billing pair."""
    crm = request.app.state.crm_store
    with directory.profile(request) as (_, record), directory.connection(request) as db, file_transaction(
        crm.customers_path
    ):
        if directory.link_row(db, directory.company_scope(record), "customers", local) != remote:
            raise HTTPException(409, "The customer link changed. Review billing recipients again.")
        row = directory.reviewed_target(db, record, "customers", run, remote)
        customer = directory.source_row(request, "customers", local)
        plan = planned(
            [(local, row["name"], row.get("email", ""), row.get("cc", ""))], {local: customer}, run
        )
        item = plan["items"][0]
        if item["status"] == "Ready":
            crm.update_customer(local, item["changes"])
        return item["status"]
