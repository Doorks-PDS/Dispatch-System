"""QuickBooks item catalog and suggestions for office-reviewed document lines."""
from uuid import uuid4

from fastapi import HTTPException

from app.services import pds_desktop_directory as directory

PRICED_TYPES = {
    "ItemServiceRet", "ItemNonInventoryRet", "ItemInventoryRet",
    "ItemInventoryAssemblyRet", "ItemOtherChargeRet", "ItemFixedAssetRet",
}
OTHER_TYPES = {"ItemGroupRet", "ItemSalesTaxGroupRet", "ItemSubtotalRet", "ItemDiscountRet", "ItemPaymentRet"}
TAX_TYPE = "ItemSalesTaxRet"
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
        db.execute("DELETE FROM desktop_items WHERE run != ?", (status(record).get("run", ""),))
    session.update(stage="page_ready", entity="Item", run=uuid4().hex,
                   sequence=session.get("sequence", 1) + 1, cursor="", counts={})
    return True


def save_page(request, record, session, rows, remaining):
    entries = []
    for row in rows:
        if row.tag in OTHER_TYPES:
            continue
        if row.tag not in PRICED_TYPES and row.tag != TAX_TYPE:
            raise ValueError("Unexpected QuickBooks item type")
        if (row.findtext("IsActive") or "true").lower() == "false":
            continue
        name = row.findtext("FullName") or row.findtext("Name")
        identifier = row.findtext("ListID")
        if not identifier or not name:
            raise ValueError("Missing QuickBooks item identity")
        part = row.findtext("ManufacturerPartNumber") or ""
        description = (row.findtext("SalesDesc") or row.findtext("SalesAndPurchase/SalesDesc")
                       or row.findtext("SalesOrPurchase/Desc") or "")
        entries.append((session["run"], identifier, name, key(name), key(name.rsplit(":", 1)[-1]),
                        part, key(part), "tax" if row.tag == TAX_TYPE else "line", row.findtext("TaxRate") or "", description[:600], key(description[:600])))
    with directory.connection(request) as db:
        db.executemany("INSERT OR REPLACE INTO desktop_items VALUES (?,?,?,?,?,?,?,?,?,?,?)", entries)
        if not remaining:
            count = db.execute("SELECT COUNT(*) FROM desktop_items WHERE run=?", (session["run"],)).fetchone()[0]
            record["item_catalog"] = dict(scope=directory.company_scope(record), run=session["run"],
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


def line_identity(line):
    # Older posted handoffs have only the original suggested name and description.
    if line.get("local_id"):
        return "part:" + str(line["local_id"])
    code = key(line.get("code") or line.get("suggested"))
    if code in {"labor","labour"}:
        return "labor:"+key(line.get("description"))
    if code and code not in {"item", "part", "custom", "other", "service", "misc"}:
        return "code:" + code
    desc = key(line.get("description"))
    return "description:" + desc if desc else ""


def suggestions(db, record, ledger, kind, lines):
    run = status(record).get("run", "")
    scope = directory.company_scope(record)
    # Use the latest successful posting for each local item, including pre-upgrade receipts.
    history = {}
    different_choices = {}
    posts = sorted((p for p in ledger["items"].values() if p.get("state") == "created"
                    and p.get("scope") == scope and p.get("kind") in ("invoice", "supplier_po")),
                   key=lambda p: p.get("received_at", ""))
    for post in posts:
        for line in post["values"]["lines"]:
            if post["kind"] != kind and (not line.get("local_id") or not run):
                continue
            name = line["item"]
            if identifier := post.get("ids", {}).get("item:" + name):
                identity = line_identity(line)
                if identity:
                    history[identity] = (identifier, name)
                    different_choices.setdefault(identity, set()).add(identifier)
    for line in lines:
        previous = history.get(line_identity(line))
        line["match"] = None
        if run and line.get("local_id"):
            linked = directory.link_row(db, scope, "parts", str(line["local_id"]))
            active = db.execute("SELECT name FROM desktop_items WHERE run=? AND id=? AND category='line'", (run, linked)).fetchone() if linked else None
            if active:
                line["match"] = dict(id=linked, name=active["name"], reason="Approved catalog link")
                continue
            if linked:
                line["ambiguous"] = True
                continue
        if previous:
            identifier, name = previous
            if run:
                row = db.execute("SELECT name FROM desktop_items WHERE run=? AND category='line' AND id=?",
                                 (run, identifier)).fetchone()
                if not row:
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
        found = {}
        for term in candidates:
            for row in db.execute("""SELECT id,name FROM desktop_items WHERE run=? AND category='line'
                AND (full_key=? OR leaf_key=? OR part_key=?) LIMIT 2""", (run, term, term, term)):
                found[row["id"]] = row["name"]
        if len(found) > 1:
            line["ambiguous"] = True
        if len(found) == 1:
            identifier, name = next(iter(found.items()))
            line["match"] = dict(id=identifier, name=name, reason="Exact match")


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
