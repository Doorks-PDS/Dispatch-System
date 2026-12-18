"""QuickBooks item catalog and suggestions for office-reviewed document lines."""
import re
from uuid import uuid4

from fastapi import HTTPException

from app.services import pds_desktop_directory as directory

PRICED_TYPES = {
    "ItemServiceRet", "ItemNonInventoryRet", "ItemInventoryRet",
    "ItemInventoryAssemblyRet", "ItemOtherChargeRet", "ItemFixedAssetRet",
}
OTHER_TYPES = {"ItemGroupRet", "ItemSalesTaxGroupRet", "ItemSubtotalRet", "ItemDiscountRet", "ItemPaymentRet"}
TAX_TYPE = "ItemSalesTaxRet"
EXACT_TYPES = {
    "service": {"ItemServiceRet"},
    "part": {"ItemNonInventoryRet", "ItemInventoryRet", "ItemInventoryAssemblyRet"},
}
READ_FIELDS = ["ListID", "Name", "FullName", "IsActive", "ManufacturerPartNumber", "TaxRate", "SalesDesc", "SalesOrPurchase", "SalesAndPurchase"]


def key(text):
    return " ".join(str(text or "").casefold().split())


def status(record):
    if not record.get("verified_at"):
        return {}
    scope = directory.company_scope(record)
    catalog = record.get("item_catalog", {})
    return dict(catalog if catalog.get("scope") == scope else {},
                requested=record.get("items_requested") == scope)


def queue(request):
    from app.services import pds_qbwc as desktop
    with directory.profile(request, require_catalog=False) as (path, record):
        record["items_requested"] = directory.company_scope(record)
        desktop._store(path, record)
        return status(record)


def start_pending(request, record, session):
    if record.get("items_requested") != directory.company_scope(record):
        return False
    with directory.connection(request) as db:
        db.execute("DELETE FROM desktop_part_accounts WHERE run != ?", (status(record).get("run", ""),))
        db.execute("DELETE FROM desktop_item_types WHERE run != ?", (status(record).get("run", ""),))
        db.execute("DELETE FROM desktop_items WHERE run != ?", (status(record).get("run", ""),))
    session.update(stage="page_ready", entity="Item", run=uuid4().hex,
                   sequence=session.get("sequence", 1) + 1, cursor="", counts={})
    return True


def save_page(request, record, session, rows, remaining):
    entries, types, accounts = [], [], []
    for row in rows:
        if row.tag in OTHER_TYPES:
            continue
        if row.tag not in PRICED_TYPES and row.tag != TAX_TYPE:
            raise ValueError("Unexpected QuickBooks item type")
        if (row.findtext("IsActive") or "true").lower() not in ("true","1"):
            continue
        name = row.findtext("FullName") or row.findtext("Name")
        identifier = row.findtext("ListID")
        if not identifier or not name:
            raise ValueError("Missing QuickBooks item identity")
        part = row.findtext("ManufacturerPartNumber") or ""
        description = (row.findtext("SalesDesc") or row.findtext("SalesAndPurchase/SalesDesc")
                       or row.findtext("SalesOrPurchase/Desc") or "")
        if row.tag == "ItemNonInventoryRet":
            income = (row.findtext("SalesAndPurchase/IncomeAccountRef/FullName") or "").strip()
            expense = (row.findtext("SalesAndPurchase/ExpenseAccountRef/FullName") or "").strip()
            if income != expense and all(value and value.isprintable() and len(value) <= 159
                                         for value in (income,expense)):
                accounts.append((session["run"],identifier,income,expense))
        types.append((session["run"], identifier, row.tag))
        entries.append((session["run"], identifier, name, key(name), key(name.rsplit(":", 1)[-1]),
                        part, key(part), "tax" if row.tag == TAX_TYPE else "line", row.findtext("TaxRate") or "", description[:600], key(description[:600])))
    with directory.connection(request) as db:
        # Replayed pages replace a ListID rather than counting its accounts twice.
        db.executemany("DELETE FROM desktop_part_accounts WHERE run=? AND id=?",
                       [(run,identifier) for run,identifier,_ in types])
        db.executemany("INSERT INTO desktop_part_accounts VALUES (?,?,?,?)",accounts)
        db.executemany("INSERT OR REPLACE INTO desktop_item_types VALUES (?,?,?)", types)
        db.executemany("INSERT OR REPLACE INTO desktop_items VALUES (?,?,?,?,?,?,?,?,?,?,?)", entries)
        if not remaining:
            count = db.execute("SELECT COUNT(*) FROM desktop_items WHERE run=?", (session["run"],)).fetchone()[0]
            examples = db.execute("""SELECT income,expense,count(*) AS count FROM desktop_part_accounts
                WHERE run=? GROUP BY income,expense ORDER BY count DESC,income,expense LIMIT 40""",
                (session["run"],))
            record["item_catalog"] = dict(account_examples=[dict(row) for row in examples], scope=directory.company_scope(record), run=session["run"],
                                          updated_at=directory.now(), count=count)
            record.pop("items_requested", None)


def search(request, term, category, run):
    with directory.profile(request, require_catalog=False) as (_, record):
        current = status(record).get("run")
        if not current or run != current:
            raise HTTPException(409, "Reopen the review to use the current QuickBooks item list.")
        with directory.connection(request) as db:
            term = key(term)
            words=term.split()
            criteria=" AND ".join("(instr(full_key, ?) OR instr(part_key, ?) OR instr(description_key, ?))" for _ in words) or "1"
            params=[piece for word in words for piece in (word,word,word)]
            rows = db.execute(f"""
                SELECT id,name,part,tax_rate,description FROM desktop_items
                WHERE run=? AND category=? AND {criteria}
                ORDER BY (full_key=? OR leaf_key=? OR (part_key!='' AND part_key=?)) DESC,
                         (instr(leaf_key, ?)=1) DESC, full_key, id LIMIT 40
            """, (run, category, *params, term, term, term, term))
            return [dict(row) for row in rows]


# Service presets and invoice visit labels share an identity. Other custom
# labor (overtime, different crew sizes, etc.) still needs an exact selection.
STANDARD = {
    "code:trip": {"trip", "trip charge"},
    "code:fuel": {"fuel", "fuel surcharge"},
    "service:single": {"labor", "labour", "single tech labor", "single technician labor", "single labor"},
    "service:crew": {"crew labor", "crew tech labor", "crew technician labor"},
}
CHARGES = {"ItemServiceRet", "ItemOtherChargeRet"}


def line_identity(line):
    # Older posted handoffs have only the original suggested name and description.
    if line.get("local_id"):
        return "part:" + str(line["local_id"])
    if line.get("quote_key") or line.get("document_line_key"):
        return line.get("quote_key") or line["document_line_key"]
    code = key(line.get("code") or line.get("suggested"))
    standard_code={"trip charge":"code:trip","fuel surcharge":"code:fuel",
                   "crew labor":"service:crew","crew tech labor":"service:crew",
                   "single labor":"service:single","single tech labor":"service:single"}
    if code in standard_code:
        return standard_code[code]
    if code in {"labor", "labour", "crew"}:
        description = key(line.get("description"))
        service = re.fullmatch(
            r"(single|crew)(?: tech(?:nician)?)? labor"
            r"(?:\s*[·–-]\s*(?:trip #?\d+\s*[·–-]\s*)?\d{4}-\d{2}-\d{2})?", description)
        if service:
            return "service:crew" if service[1].startswith("crew") else "service:single"
        if code in {"labor","labour"} and description in {"labor","labour","single technician labor"}:
            return "service:single"
        if code == "crew":
            return "service:crew"
        return "labor:" + description
    if code and code not in {"item", "part", "custom", "other", "service", "misc"}:
        return "code:" + code
    desc = key(line.get("description"))
    return "description:" + desc if desc else ""


def reusable_key(line):
    identity = line_identity(line)
    if line.get("local_id"):
        return identity
    return line.get("quote_key") or (identity if identity.startswith(("code:", "service:")) else line.get("document_line_key", ""))


def catalog_aliases(lines, rows):
    """A typed SKU and a picked catalog item may identify the same saved or pending link.

    Keep the original document identity for edits, approvals and receipt validation.
    Never infer a catalog ID from a description, quote, generic charge or duplicate.
    """
    from collections import Counter
    counts = Counter(key(row.get("part_number")) for row in rows)
    ids = Counter(str(row["id"]) for row in rows)
    by_number = {key(row.get("part_number")): row for row in rows}
    for line in lines:
        code = key(line.get("code"))
        if (not code or code in {"trip", "fuel"} or line.get("source_type") == "quote" or line.get("quote_key")
                or reusable_key({"code": code}) != "code:" + code):
            continue
        row = by_number.get(code)
        if not row:
            continue
        if counts[code] != 1 or ids[str(row["id"])] != 1:
            if not line.get("local_id"):
                line["catalog_conflict"] = True
            continue
        local = str(row["id"])
        kind = row.get("item_type") or "part"
        if (kind not in EXACT_TYPES or row.get("supplier_quote_id") or row.get("supplier_quote_number")
                or row.get("active") is False or row.get("deleted_at") or row.get("archived_at")
                or row.get("deactivated_at") or line.get("local_id") not in (None, "", local)
                or line.get("source_type") not in (None, "", kind)):
            continue
        line["catalog_alias"] = local
        line["catalog_type"] = kind


def identities(line):
    """Only a unique, exact catalog number can bridge a code to a part ID."""
    identity = reusable_key(line)
    if not identity:
        return ()
    alias = line.get("catalog_alias")
    if not alias:
        return (identity,)
    return (identity, "code:" + key(line["code"]) if line.get("local_id") else "part:" + alias)


def approved_alias(db, scope, run, line, history, different_choices):
    """Use the same company-scoped match, guarding against conflicting prior selections."""
    keys = identities(line)
    if len(keys) != 2:
        return False
    local = line["catalog_alias"]
    if directory.is_auto_link_suppressed(db, scope, "parts", local):
        line["ambiguous"] = True
        return True
    approved = directory.link_row(db, scope, "parts", local)
    saved = db.execute("SELECT remote FROM desktop_charge_matches WHERE company=? AND identity=?",
                       (scope, "code:" + key(line["code"]))).fetchone()
    line["stored_match_id"] = (approved if line.get("local_id") else saved[0] if saved else "") or ""
    if line["stored_match_id"] and not (approved and saved):
        return False  # Preserve the office selection for the line's original identity.
    selections = {value for value in (approved, saved[0] if saved else None) if value}
    if not selections and keys[1] not in history:
        return False
    if not selections:
        for k in keys:
            selections.update(different_choices.get(k, ()))
    if len(selections) != 1:
        line["ambiguous"] = True
        return True
    identifier, = selections
    active = db.execute("""SELECT d.name,t.entity FROM desktop_items d
        JOIN desktop_item_types t ON d.run=t.run AND d.id=t.id
        WHERE d.run=? AND d.id=? AND d.category='line'""", (run, identifier)).fetchone()
    from app.services import pds_desktop_numbers as numbers
    charge_local = "line-" + numbers.digest(("code:" + key(line["code"])).encode())
    if (not active or active["entity"] not in EXACT_TYPES[line["catalog_type"]]
            or db.execute("SELECT 1 FROM links WHERE company=? AND kind='parts' AND remote=? AND local NOT IN (?,?)",
                          (scope, identifier, local, charge_local)).fetchone()):
        line["ambiguous"] = True
        return True
    reason = "Approved catalog link" if approved else "Saved charge match" if saved else "Previously used"
    line["match"] = dict(id=identifier, name=active["name"], reason=reason)
    return True


def suggestions(db, record, ledger, kind, lines):
    run = status(record).get("run", "")
    scope = directory.company_scope(record)
    # Use the latest successful posting for each local item, including pre-upgrade receipts.
    history = {}
    different_choices = {}
    alias_codes = {"code:" + key(line["code"]) for line in lines
                   if line.get("catalog_alias") and line.get("local_id")}
    # An unconfirmed automatic selection cannot teach another automatic selection.
    posts = sorted((p for p in ledger["items"].values() if p.get("state") in ("created", "queued", "issued")
                    and (p.get("state") == "created" or not p.get("queue_trigger"))
                    and p.get("scope") == scope and p.get("kind") in ("invoice", "supplier_po")),
                   key=lambda p: p.get("received_at", ""))
    for post in posts:
        for line in post["values"]["lines"]:
            if post["kind"] != kind and (not run or (not line.get("local_id") and line_identity(line) not in alias_codes)):
                continue
            name = line["item"]
            if post.get("state") == "created":
                identifier = post.get("ids", {}).get("item:" + name)
            else:
                # A person selected this exact ListID during an approved queue operation.
                identifier = post["values"].get("expected_ids", {}).get("item:" + name) if run else None
            if identifier:
                identity = line_identity(line)
                if identity:
                    history[identity] = (identifier, name)
                    different_choices.setdefault(identity, set()).add(identifier)
    for line in lines:
        previous = history.get(line_identity(line))
        line["match"] = None
        line["can_remember"] = bool(run and reusable_key(line))
        if line.get("catalog_conflict"):
            line["ambiguous"] = True
            continue
        if run and approved_alias(db, scope, run, line, history, different_choices):
            continue
        if run and line.get("local_id"):
            linked = directory.link_row(db, scope, "parts", str(line["local_id"]))
            line["stored_match_id"] = linked or ""
            active = db.execute("SELECT name FROM desktop_items WHERE run=? AND id=? AND category='line'", (run, linked)).fetchone() if linked else None
            if active:
                line["match"] = dict(id=linked, name=active["name"], reason="Approved catalog link")
                continue
            if linked:
                line["ambiguous"] = True
                continue
        identity = reusable_key(line)
        if run and identity and not line.get("local_id"):
            saved = db.execute("SELECT remote FROM desktop_charge_matches WHERE company=? AND identity=?",(scope,identity)).fetchone()
            if saved:
                active = db.execute("SELECT name FROM desktop_items WHERE run=? AND category='line' AND id=?",(run,saved["remote"])).fetchone()
                line["stored_match_id"] = saved["remote"]
                if active:
                    line["match"] = dict(id=saved["remote"],name=active["name"],reason="Saved charge match")
                else:
                    line["ambiguous"] = True
                continue
        if previous:
            identifier, name = previous
            if run:
                row = db.execute("SELECT name FROM desktop_items WHERE run=? AND category='line' AND id=?",
                                 (run, identifier)).fetchone()
                if not row:
                    line["ambiguous"] = True
                    continue
                name = row["name"]
            if run and len(different_choices[line_identity(line)]) > 1:
                # An old, inactive ID may have been replaced intentionally.
                active = {row[0] for row in db.execute(
                    "SELECT id FROM desktop_items WHERE run=? AND category='line' AND id IN ("
                    + ",".join("?" for _ in different_choices[line_identity(line)]) + ")",
                    (run, *different_choices[line_identity(line)]),
                )}
                if len(active) > 1:
                    line["ambiguous"] = True
                    continue
            line["match"] = dict(id=identifier, name=name, reason="Previously used")
            continue
        if not run:
            continue
        candidates = {key(line.get(f)) for f in ("code", "suggested", "description")} - {""}
        standard = STANDARD.get(line_identity(line), set()) if kind == "invoice" else set()
        if standard:
            # A generic LABOR code can carry a crew description. Never substitute
            # a single-tech labor item when the actual line describes a crew.
            candidates = standard
        found = {}
        for term in candidates:
            for row in db.execute("""SELECT id,name FROM desktop_items WHERE run=? AND category='line'
                AND (full_key=? OR leaf_key=? OR part_key=?) LIMIT 2""", (run, term, term, term)):
                found[row["id"]] = row["name"]
        if len(found) > 1:
            line["ambiguous"] = True
        if len(found) == 1:
            identifier, name = next(iter(found.items()))
            expected_type = EXACT_TYPES.get(line.get("source_type") or line.get("catalog_type"))
            if expected_type:
                meta = db.execute("SELECT entity FROM desktop_item_types WHERE run=? AND id=?",
                                  (run, identifier)).fetchone()
                if meta and meta["entity"] not in expected_type:
                    line["ambiguous"] = True
                    continue
            if line.get("local_id") and db.execute(
                    "SELECT 1 FROM links WHERE company=? AND kind='parts' AND remote=? AND local!=?",
                    (scope, identifier, str(line["local_id"]))).fetchone():
                line["ambiguous"] = True
                continue
            line["match"] = dict(id=identifier, name=name, reason="Exact match")
            code = key(line.get("code"))
            if code and code not in {"labor", "labour", "crew", "item", "part", "custom", "other", "service", "misc"}:
                exact = db.execute("SELECT 1 FROM desktop_items WHERE run=? AND id=? AND ? IN (full_key,leaf_key)",
                                   (run, identifier, code)).fetchone()
                if exact:
                    line["match"]["verified_code"] = True
            if standard:
                meta = db.execute("SELECT entity FROM desktop_item_types WHERE run=? AND id=?",
                                  (run, identifier)).fetchone()
                # Keep a same-named stock item visible as a suggestion only.
                line["match"]["verified_code"] = bool(meta and meta["entity"] in CHARGES
                                                       and key(name.rsplit(":", 1)[-1]) in standard)


def bind_selections(db, run, lines, selected):
    if not selected:
        return {}
    if len(selected) != len(lines):
        raise HTTPException(422, "Review each QuickBooks item selection.")
    expected = {}
    for line, identifier in zip(lines, selected):
        if not identifier:
            continue  # A manually typed item still goes through the live Desktop preflight.
        name = line["item"]
        if run:
            valid = db.execute("SELECT 1 FROM desktop_items WHERE run=? AND id=? AND name=? AND category='line'",
                               (run, identifier, name)).fetchone()
        else:
            match = line.get("match") or {}
            valid = match.get("id") == identifier and match.get("name") == name
        if not valid or expected.get("item:" + name, identifier) != identifier:
            raise HTTPException(409, "The selected item changed. Reopen the posting review.")
        expected["item:" + name] = identifier
    return expected
