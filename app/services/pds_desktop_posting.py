"""Office-approved Desktop transactions. Only an acknowledged Add may finalize a handoff."""

from decimal import Decimal, ROUND_HALF_UP
import json
from pathlib import Path
from textwrap import wrap as wrap_address
from datetime import date
from uuid import NAMESPACE_URL, uuid4, uuid5
from xml.etree import ElementTree as ET

from fastapi import HTTPException
from app.services.invoice_terms import due_date
from app.services import pds_qbxml
from app.services import pds_desktop_items as items
from app.services import pds_desktop_directory as directory
from app.services import pds_desktop_numbers as numbers
from app.services import pds_quickbooks_bridge as qb
from app.services import pds_quickbooks_numbering as numbering

CENT = Decimal("0.01")
USD = {"usd", "us dollar", "us dollars", "united states dollar"}


LEGACY_CONNECTOR_ERROR = "Web Connector reported an error. Review the result in QuickBooks."
XML_PARSE_ERROR = "0x80040400"


def journal(request):
    return Path(request.app.state.data_dir) / "pds_desktop_posting.json"


def summary(request, record):
    if not record.get("verified_at"):
        return {}
    scope = directory.company_scope(record)
    results = {}
    for key, post in qb._load(journal(request))["items"].items():
        if post["scope"] != scope:
            continue
        result = {k: post.get(k, "") for k in ("state", "message", "reference", "id")}
        if post.get("work_header"):
            result["work_header"] = post["work_header"]
        if post.get("waiting_items") and post["state"] == "queued":
            result["waiting_items"] = [x["name"] for x in post["waiting_items"]]
        lookup = record.get("number_checks", {}).get(key, {})
        if post["kind"]=="invoice" and post["state"]=="blocked" and post.get("message","").startswith("Possible existing transaction"):
            result["duplicate_candidate"]=post.get("duplicate_candidate")
            result["can_review_duplicate"]=True
        if can_retry_rejected_xml(post, lookup):
            result["retry_check_id"] = lookup["id"]
            label = "invoice" if post["kind"] == "invoice" else "purchase order"
            result["message"] = (
                f"QuickBooks found no {label} for the matched account on the document date. "
                "If the earlier error was an XML parsing error, you can retry with your saved items."
            )
        results[key] = result
    return results


def text_field(value, limit, label):
    value = str(value or "").strip()
    if len(value) > limit or any(not c.isprintable() and c not in "\n\r\t\u00a0\u202f" for c in value):
        raise HTTPException(422, f"Review {label} before posting.")
    return value


def layout(kind, source, check):
    invoice = kind == "invoice"
    raw = source.get("items" if invoice else "line_items") or []
    if isinstance(raw, str):
        raw = json.loads(raw)
    lines = []
    for item in raw:
        qty = qb._money(item.get("qty" if invoice else "quantity"))
        rate = qb._money(item.get("rate"))
        if (
            qty <= 0
            or rate < 0
            or qty != qty.quantize(Decimal(".00001"))
            or rate != rate.quantize(Decimal(".00001"))
        ):
            raise HTTPException(409, "Review line quantity or price precision before posting.")
        name = item.get("item") or item.get("name") or item.get("sku") or ""
        description = text_field(item.get("description") or name, 4095, "line description")
        lines.append(
            dict(
                description=description,
                suggested=str(name),
                code=str(item.get("code") or item.get("sku") or item.get("part_number") or name),
                local_id=str(item.get("catalog_part_id") or item.get("part_id") or ""),
                quantity=format(qty, "f"),
                rate=format(rate, "f"),
                taxable=invoice and bool(item.get("taxable", True)),
            )
        )
        line = lines[-1]
        quote_id = str(item.get("supplier_quote_id") or "")
        if quote_id:
            line["supplier_quote_id"] = quote_id
            line["quote_key"] = "quote:" + numbers.digest(json.dumps([quote_id, line["code"], description]).encode())
        line["source_type"] = ("quote" if quote_id or item.get("supplier_quote_number") or item.get("item_type") in {"quote", "supplier_quote"}
                               else "service" if (item.get("item_type") or item.get("kind")) == "service"
                               else "part" if (item.get("item_type") or item.get("kind")) == "part" else "")
        if not items.reusable_key(line):
            # A generic one-off line can be linked on this reviewed document only.
            line["document_line_key"] = "document:" + numbers.digest(json.dumps([kind, check["version"], len(lines)-1]).encode())
    if not invoice:
        for field in ("tax", "shipping"):
            value = qb._money(source.get(field))
            if value:
                lines.append(
                    dict(
                        description="Supplier " + field,
                        suggested="",
                        quantity="1",
                        rate=format(value, "f"),
                        taxable=False,
                    )
                )
    subtotal = sum(
        (Decimal(line["quantity"]) * Decimal(line["rate"])).quantize(CENT, rounding=ROUND_HALF_UP)
        for line in lines
    )
    if subtotal != Decimal(check["subtotal" if invoice else "total"]):
        raise HTTPException(
            409, "Rounded line amounts differ from the prepared total. Review the document."
        )
    if not invoice and Decimal(check["total"]) != qb._money(source.get("total")):
        raise HTTPException(409, "The purchase order total differs from the saved total.")
    refs = check.get("document_refs", {})
    return dict(
        lines=lines,
        terms=text_field(source.get("terms"), 31, "payment terms") if invoice else "",
        tax_rate=str(qb._money(source.get("tax_rate"))) if invoice else "0",
        job_id=str(source.get("job_id") or ""),
        job=str(refs.get("job") or source.get("job_number") or source.get("work_order") or ""),
        customer_po=(refs.get("customer_po", source.get("po_number") or "") if invoice else ""),
        references=refs,
        work=str(source.get("work") or source.get("description") or ""),
        vendor_address=text_field(source.get("vendor_address"), 205, "vendor address")
        if not invoice
        else "",
        site=text_field(source.get("service_address") or source.get("address"), 205, "jobsite address")
        if invoice
        else "",
        site_confirmed=invoice and bool(str(source.get("service_address") or "").strip()),
        expected=str(source.get("needed_by") or "") if not invoice else "",
        ship_to=text_field(source.get("ship_to"), 205, "ship/bill to address"),
    )


def document_layout(request, record, kind, source, check):
    """Resolve a priced quote to its existing Item List link, including later catalog conversions."""
    from collections import Counter
    from app.services import pds_desktop_masters as masters
    values = layout(kind, source, check)
    if kind == "invoice":
        values["due_date"] = source.get("due_date") or due_date(source.get("terms"), check["date"])
        if not source.get("due_date"):
            from app.services import pds_invoice_tracker as tracker
            sent = tracker.accepted(request).get(source.get("number"))
            if sent:
                from datetime import datetime
                basis = datetime.fromisoformat(sent[0]["completed_at"]).astimezone(tracker.PACIFIC).date()
                values["due_date"] = due_date(source.get("terms"), basis)
    lines = values["lines"]
    typed_quotes = [line for line in lines if not line.get("local_id") and " quote " in str(line.get("code") or "").casefold()]
    if not any(line.get("local_id") or line.get("supplier_quote_id") or line.get("code") for line in lines):
        return values
    quoted = masters.quoted_parts(request) if typed_quotes else []
    for line in typed_quotes:
        same = [q for q in quoted if q["part_number"].casefold() == line["code"].strip().casefold()]
        if len(same) == 1:
            line.update(supplier_quote_id=same[0]["supplier_quote_id"], source_type="quote")
            line["local_id"] = same[0]["id"]
    rows = masters.sources(request, "parts")
    catalog = {str(row["id"]): row for row in rows}
    items.catalog_aliases(lines, rows)
    quote_counts = Counter(p["supplier_quote_id"] for p in catalog.values() if p.get("supplier_quote_id"))
    scope = directory.company_scope(record)
    with directory.connection(request) as db:
        for line in lines:
            local = line.get("local_id")
            part = catalog.get(local, {})
            quote = part.get("supplier_quote_id") or line.get("supplier_quote_id")
            if part:
                line["source_type"] = ("service" if part.get("item_type") == "service" else "quote" if quote or part.get("supplier_quote_number") else "part")
            if quote and quote_counts[quote] <= 1 and line.get("source_type") != "service":
                quote_local = "rfq-" + str(quote)
                if (not local or not directory.link_row(db, scope, "parts", local)) and directory.link_row(db, scope, "parts", quote_local):
                    line["local_id"] = quote_local
    return values


def review_token(check):
    return numbers.digest(json.dumps(check, sort_keys=True).encode())


def learned_settings(db, record, ledger, kind, check, values):
    if kind != 'invoice':
        return {}, {}
    from app.services.pds_desktop_learning import invoice_defaults
    return invoice_defaults(db, record, ledger, check, values, preferred_sales_tax(db, record, kind, values))


def verified_match(line):
    match = line.get("match") or {}
    return not line.get("ambiguous") and (
        match.get("reason") in ("Previously used", "Approved catalog link", "Saved charge match")
        or match.get("verified_code"))


def saved_settings(db, record, ledger, kind, check, values, *, learned=None):
    run = items.status(record).get("run")
    if not run or not all(verified_match(line) for line in values["lines"]):
        return None
    if kind == "supplier_po":
        if all(line["match"].get("id") for line in values["lines"]):
            return {}
        scope = directory.company_scope(record)
        if any(post.get("state")=="created" and post.get("txn") and post.get("reference")
               and post.get("scope")==scope and post.get("kind")==kind and post["check"]["party"]==check["party"]
               for post in ledger["items"].values()):
            return {}
        return None
    if learned is None:
        learned, _ = learned_settings(db, record, ledger, kind, check, values)
    flags = {line["taxable"] for line in values["lines"]}
    if values.get("terms") and not learned["terms"]:
        return None
    if True in flags and not (learned["taxable_code"] and learned["tax_item_id"] and learned["tax_item"]):
        return None
    if False in flags and not learned["exempt_code"]:
        return None
    return learned


def preferred_sales_tax(db, record, kind, values):
    run = items.status(record).get("run")
    if kind != "invoice" or not run or not any(line["taxable"] for line in values["lines"]):
        return None
    if numbers.amount(values["tax_rate"]) != Decimal("7.75"):
        return None
    matches = db.execute("SELECT id,name,tax_rate FROM desktop_items WHERE run=? AND category='tax' AND lower(name)='sales tax'", (run,)).fetchall()
    if len(matches) == 1:
        row = matches[0]
        try:
            if numbers.amount(row["tax_rate"]) == Decimal("7.75"):
                return {"id": row["id"], "name": row["name"], "reason": "Company standard at 7.75%"}
        except ValueError:
            pass
    return None


def checked_suggestions(request, db, record, ledger, kind, lines):
    """Use the same current list evidence for review, saved choices and automatic posting."""
    items.suggestions(db, record, ledger, kind, lines)
    run = items.status(record).get("run")
    if not run:
        return
    stale = directory.stale_auto_parts(request, db, record, {
        line["match"]["id"] for line in lines if (line.get("match") or {}).get("id")})
    for line in lines:
        remote = (line.get("match") or {}).get("id")
        if not remote:
            continue
        if remote in stale:
            line.update(match=None, ambiguous=True, match_detail="Check the saved part link. Its exact catalog match changed.")
            continue
        allowed = items.EXACT_TYPES.get(line.get("source_type") or line.get("catalog_type"))
        if allowed:
            meta = db.execute("SELECT entity FROM desktop_item_types WHERE run=? AND id=?", (run, remote)).fetchone()
            if not meta or meta["entity"] not in allowed:
                # A typed PO line can have its own confirmed receipt even when
                # a catalog service shares the code. Keep that ID visible for
                # office review while preventing an automatic document Add.
                line.update(ambiguous=True, match_detail="Check the item type in the current QuickBooks list.")


def annotate_requests(record, lines):
    from app.services.pds_desktop_dependencies import request_for
    for line in lines:
        if not line.get("can_remember"):
            continue
        try:
            _, pending = request_for(record, line)
        except ValueError as exc:
            line.update(ambiguous=True, match=None, match_detail=str(exc))
            continue
        if pending:
            if pending["state"] in ("queued", "issued") and (line.get("ambiguous") or line.get("match")):
                line.update(ambiguous=True, match=None,
                            match_detail="An item request overlaps a Desktop match. Review the pending item.")
                continue
            line.update(master_request=pending["id"], master_name=pending["name"],
                        master_status=pending["state"], master_detail=pending["detail"])
        elif line.get("ambiguous"):
            line.setdefault("match_detail", "Review the existing QuickBooks items before choosing a match.")
        elif not line.get("match"):
            line.update(suggest_create=True,
                        match_detail="No exact match. Search QuickBooks or create this item here.")


def review(request, kind, number):
    with directory.profile(request) as (_, record):
        if numbering._policies(request)[0][kind] != "quickbooks_assigns_number":
            raise HTTPException(
                409, "In Numbering, choose QuickBooks assigns the number for this document type."
            )
        source, check = numbers.source_and_check(request, record, kind, number, include_references=True,
                                                 auto_match=True)
        values = document_layout(request, record, kind, source, check)
        with directory.connection(request) as db:
            ledger=qb._load(journal(request))
            if any(line.get('local_id') or line.get('catalog_alias') for line in values['lines']):
                directory.auto_link_exact(request,db,record,'parts')
            checked_suggestions(request, db, record, ledger, kind, values["lines"])
            from app.services import pds_desktop_masters as masters
            annotate_requests(record, values["lines"])
            learned, _ = learned_settings(db,record,ledger,kind,check,values)
            saved=saved_settings(db,record,ledger,kind,check,values,learned=learned)
            suggested_tax = preferred_sales_tax(db, record, kind, values)
            party = directory.reviewed_target(
                db,
                record,
                "customers" if kind == "invoice" else "suppliers",
                record["directory"]["run"],
                check["party"],
            )
        return dict(
            values, preferred_tax=suggested_tax, item_catalog=items.status(record),
            account_defaults=masters.account_defaults(record),
            inventory_default=bool(record.get("master_policies", {}).get(
                masters.queue_key(directory.company_scope(record),"policy","parts"), {}).get("inventory")),
            token=review_token(check), saved_settings=saved, learned_settings=learned, document_version=check["version"],
            total=check["total"],
            party_name=party["name"],
            company=record["company"], company_scope=directory.company_scope(record),
            party=check["party"],
        )


def remember_parts(request, kind, number, payload):
    from app.services import pds_desktop_masters as masters
    with directory.profile(request) as (_, record):
        source, check = numbers.source_and_check(request, record, kind, number, include_references=True)
        run = items.status(record).get("run")
        if not payload.confirm or payload.token != review_token(check) or not run or run != payload.item_run:
            raise HTTPException(409, "Reopen the current document and QuickBooks item list.")
        lines = document_layout(request, record, kind, source, check)["lines"]
        if len(lines) != len(payload.item_ids):
            raise HTTPException(409, "Document lines changed. Reopen the review.")
        catalog = {str(part["id"]) for part in masters.sources(request, "parts")}
        saved = {}
        with directory.connection(request) as db:
            for line, remote in zip(lines, payload.item_ids):
                if not remote:
                    continue
                local = line.get("local_id")
                if not local or (local not in catalog and not local.startswith("rfq-")):
                    raise HTTPException(409, "Select a current Doorks catalog part before saving a match.")
                target = db.execute("SELECT id,name FROM desktop_items WHERE run=? AND id=? AND category='line'",
                                    (run, remote)).fetchone()
                if not target:
                    raise HTTPException(409, "The selected QuickBooks item is no longer active.")
                directory.save_link(request, db, record, "parts", local, target, "")
                saved[local] = remote
            if not saved:
                raise HTTPException(422, "Choose a QuickBooks item for a Doorks catalog part.")
        return {"saved": len(saved)}


def master_line(request, record, origin):
    source, check = numbers.source_and_check(request, record, origin["kind"], origin["number"], include_references=True)
    lines = document_layout(request, record, origin["kind"], source, check)["lines"]
    if origin["token"] != review_token(check) or origin["index"] >= len(lines):
        raise HTTPException(409, "The source document changed. Reopen the review.")
    return lines[origin["index"]]


def create_line_item(request, kind, number, payload):
    from app.services import pds_desktop_masters as masters, pds_qbwc as desktop
    origin = dict(kind=kind, number=number, index=payload.index, token=payload.token)
    with directory.profile(request) as (path, record), directory.connection(request) as db:
        if items.status(record).get("run") != payload.item_run:
            raise HTTPException(409, "The QuickBooks item list changed. Reopen the review.")
        line = master_line(request, record, origin)
        identity = items.reusable_key(line)
        if not identity:
            raise HTTPException(422, "Choose an item or service line.")
        scope = directory.company_scope(record)
        local = line.get("local_id") or "line-" + numbers.digest(identity.encode())
        if line.get("local_id"):
            raw = masters.source(request, "parts", local)
        else:
            if line["source_type"] and line["source_type"] != payload.item_type:
                raise HTTPException(409, "Keep the item type from the source document.")
            raw = masters.line_fields(line, kind, payload.item_type)
            if db.execute("SELECT 1 FROM desktop_charge_matches WHERE company=? AND identity=?", (scope, identity)).fetchone():
                raise HTTPException(409, "This line already has a saved match.")
        if kind == "supplier_po" and not payload.expense_account.strip():
            raise HTTPException(422, "Enter the purchase expense account for this item.")
        inventory = getattr(payload, "inventory", False)
        if inventory and payload.item_type != "part":
            raise HTTPException(422, "Choose a physical part for inventory tracking.")
        entity = "ItemInventory" if inventory else raw["entity"]
        name, accounts = masters.checked_fields(raw, "parts", payload.name, payload.income_account,
                                               payload.expense_account, getattr(payload, "asset_account", ""), inventory)
        queue_id = masters.queue_key(scope, "parts", local)
        for label in {name, raw["name"]}:
            status, detail = masters.catalog_state(db, record, "parts", local, label)
            if status == "queued":
                prior = record["master_queue"][queue_id]
                if prior["name"] == name and prior["accounts"] == accounts and prior["entity"] == entity:
                    return item_receipt(payload, prior)
            if status != "available":
                raise HTTPException(409, detail)
        masters.queue_entry(request, record, "parts", local, raw, name, accounts, inventory)
        if not line.get("local_id"):
            record["master_queue"][queue_id].update(origin=origin, line_identity=identity, source_type=payload.item_type)
        desktop._store(path, record)
        return item_receipt(payload, record["master_queue"][queue_id])


def item_receipt(payload, row):
    if getattr(payload,"include_receipt",False):
        return dict(status=row["state"], request_id=row["id"], name=row["name"], detail=row["detail"])
    return {"status": row["state"]}


def remember_line(request, kind, number, payload):
    from app.services import pds_desktop_masters as masters
    with directory.profile(request) as (_, record):
        source, check = numbers.source_and_check(request, record, kind, number, include_references=True)
        lines = document_layout(request, record, kind, source, check)["lines"]
        run = items.status(record).get("run")
        if not run or run != payload.item_run or payload.token != review_token(check) or payload.index >= len(lines):
            raise HTTPException(409, "The document or QuickBooks catalog changed. Reopen the review.")
        line = lines[payload.index]
        identity = items.reusable_key(line)
        if not identity:
            raise HTTPException(422, "This line has no reusable catalog part or standard charge.")
        scope = directory.company_scope(record)
        with directory.connection(request) as db:
            db.execute("BEGIN IMMEDIATE")
            target = db.execute("SELECT id,name FROM desktop_items WHERE run=? AND category='line' AND id=?",(run,payload.item_id)).fetchone()
            if not target:
                raise HTTPException(409, "This item is no longer active in QuickBooks.")
            if line.get("local_id"):
                local=str(line["local_id"])
                if not local.startswith("rfq-") and local not in {str(part["id"]) for part in masters.sources(request,"parts")}:
                    raise HTTPException(409, "The Doorks catalog part changed.")
                directory.save_link(request,db,record,"parts",local,target,payload.previous)
            else:
                old=db.execute("SELECT remote FROM desktop_charge_matches WHERE company=? AND identity=?",(scope,identity)).fetchone()
                current=old["remote"] if old else ""
                if current not in (payload.previous,payload.item_id):
                    raise HTTPException(409, "Someone changed this charge match. Reopen the review.")
                db.execute("""INSERT OR REPLACE INTO desktop_charge_matches(company,identity,remote,actor,approved)
                              VALUES (?,?,?,?,?)""",(scope,identity,payload.item_id,request.state.auth_user["id"],directory.now()))
        return {"id":target["id"],"name":target["name"]}


def enqueue(request, kind, number, payload, *, automatic=None):
    from app.services import pds_desktop_waiting as waiting, pds_qbwc as desktop
    with directory.profile(request) as (path, record):
        key = kind + ":" + number
        if (automatic and automatic.get("trigger") in ("ordered", "accepted_email")
                and key in record.get("awaiting_matches", {})):
            # Sending an ordered PO (or a replay of that action) must never
            # replace the original decision, especially after a manual stop.
            raise HTTPException(409, "Review the existing QuickBooks handoff in Activity.")
        try:
            result = enqueue_locked(request, record, kind, number, payload, request.state.auth_user["id"],
                                    automatic=automatic)
        except waiting.NeedsMatch as exc:
            waiting.record_failure(request, path, record, kind, number, automatic, exc)
            raise
        if record.get("awaiting_matches", {}).pop(kind + ":" + number, None):
            desktop._store(path, record)
        return result


def enqueue_locked(request, record, kind, number, payload, actor, *, automatic=None, approved_pins=None):
    """Caller holds the verified company lock. Both paths apply identical posting guards."""
    key = kind + ":" + number
    scope = directory.company_scope(record)
    ledger = qb._load(journal(request))
    prior = ledger["items"].get(key)
    if automatic:
        from app.services.pds_desktop_auto import choices, outcome, verify_source
        if automatic["company_scope"] != scope:
            raise HTTPException(409, "The QuickBooks company changed. Review the document.")
        ref = numbering._references(request).get(key)
        if ref and ref.get("quickbooks_company_id") == scope:
            if any(k in automatic and ref.get(k) != automatic[k] for k in ("source_hash", "pdf_hash")):
                raise HTTPException(409, "This document changed after linking. Review QuickBooks Activity.")
            return outcome(kind, number, "linked", "Linked to QuickBooks #" + ref["quickbooks_number"])
        if prior and prior.get("scope") == scope and prior.get("state") in ("queued", "issued"):
            if any(k in automatic and prior["check"].get(k) != automatic[k]
                   for k in ("version", "source_hash", "pdf_hash")):
                raise HTTPException(409, "An earlier revision already has a QuickBooks request. Review Activity.")
            return outcome(kind, number, prior["state"], prior["message"], prior.get("waiting_items", ()))
        if prior or key in record.get("number_checks", {}):
            raise HTTPException(409, "Review the existing QuickBooks activity for this document.")
    if key in numbering._references(request):
        raise HTTPException(409, "A QuickBooks transaction is already linked.")
    if prior and (getattr(payload, "use_saved_matches", False) or prior["state"] not in ("blocked", "cancelled") or prior["scope"] != scope):
        raise HTTPException(409, "This document already has a posting request. Refresh Activity.")
    lookup = record.get("number_checks", {}).get(key, {})
    if lookup.get("scope") == scope and lookup.get("state") in ("queued", "matched", "confirmed"):
        raise HTTPException(409, "Finish the existing QuickBooks number check before posting.")
    if numbering._policies(request)[0][kind] != "quickbooks_assigns_number":
        raise HTTPException(
            409, "In Numbering, choose QuickBooks assigns the number for this document type."
        )
    source, check = numbers.source_and_check(request, record, kind, number, include_references=True,
                                             auto_match=bool(automatic), allow_unlinked=bool(automatic))
    if automatic and any(check.get(field) != value for field, value in automatic.items() if field != "trigger"):
        raise HTTPException(409, "The document changed. Review it before queueing.")
    values = document_layout(request, record, kind, source, check)
    if automatic:
        from app.services import pds_desktop_waiting as deferred
        verify_source(request, kind, source, check)
        with directory.connection(request) as db:
            try:
                if not check["party"]:
                    checked_suggestions(request, db, record, ledger, kind, values["lines"])
                    raise deferred.NeedsMatch("Link this customer or supplier in Setup first.")
                payload, expected_settings = choices(request, db, record, ledger, kind, check, values)
            except deferred.NeedsMatch as exc:
                exc.pins = deferred.selection_ids(db, record, ledger, kind, source, check, values, approved_pins)
                raise
            if approved_pins:
                deferred.selection_ids(db, record, ledger, kind, source, check, values, approved_pins)
    if not payload.confirm or payload.token != review_token(check):
        raise HTTPException(409, "Reopen the posting review for the current document and account.")
    if getattr(payload, "use_saved_matches", False):
        with directory.connection(request) as db:
            checked_suggestions(request, db, record, ledger, kind, values["lines"])
            learned, expected_settings = learned_settings(db, record, ledger, kind, check, values)
            saved = saved_settings(db, record, ledger, kind, check, values, learned=learned)
        if (saved is None or any(getattr(payload, field) != value for field, value in saved.items())
                or payload.item_ids != [line["match"]["id"] for line in values["lines"]]
                or payload.items != [line["match"]["name"] for line in values["lines"]]):
            raise HTTPException(409, "Saved QuickBooks choices changed. Open Review for QuickBooks.")
    if len(payload.items) != len(values["lines"]):
        raise HTTPException(422, "Map every line to its QuickBooks item.")
    for line, name in zip(values["lines"], payload.items):
        line["item"] = text_field(name, 159, "QuickBooks item name")
        if not line["item"]:
            raise HTTPException(422, "Enter the QuickBooks item for each line.")
    for field in ("tax_item", "taxable_code", "exempt_code"):
        values[field] = text_field(getattr(payload, field), 31 if field == "tax_item" else 3, field)
    values["source_terms"]=values["terms"]
    if values["terms"]:
        values["terms"] = text_field(payload.terms, 31, "QuickBooks payment terms")
        if not values["terms"]:
            raise HTTPException(422, "Choose matching QuickBooks terms.")
    if kind == "invoice":
        flags = {line["taxable"] for line in values["lines"]}
        if True in flags and (not values["tax_item"] or not values["taxable_code"]):
            raise HTTPException(422, "Enter the QuickBooks sales tax item and taxable code.")
        if False in flags and not values["exempt_code"]:
            raise HTTPException(422, "Enter the QuickBooks non-taxable code.")
    run = items.status(record).get("run", "")
    if payload.item_run is not None and payload.item_run != run:
        raise HTTPException(409, "The item list was refreshed. Reopen the posting review.")
    expected = {}
    if any(payload.item_ids) or payload.tax_item_id:
        with directory.connection(request) as db:
            if not run:
                items.suggestions(db, record, ledger, kind, values["lines"])
            expected = items.bind_selections(db, run, values["lines"], payload.item_ids)
            if payload.tax_item_id:
                tax = db.execute("SELECT 1 FROM desktop_items WHERE run=? AND id=? AND name=? AND category='tax'",
                                 (run, payload.tax_item_id, values["tax_item"])).fetchone()
                if not tax:
                    raise HTTPException(409, "Reopen the review and select the sales tax item again.")
                expected["tax_item"] = payload.tax_item_id
    if automatic or getattr(payload, "use_saved_matches", False):
        expected.update(expected_settings)
    values["expected_ids"] = expected
    from app.services.pds_desktop_dependencies import dependencies
    waiting = dependencies(record, values["lines"], payload)
    post = dict(
        id=uuid4().hex,
        kind=kind,
        number=number,
        scope=scope,
        check=check,
        values=values,
        actor=actor,
        save_returned_number=getattr(payload,"save_returned_number",False),
        queued_at=directory.now(),
        state="queued",
        message="Saved in Doorks. Waiting for Web Connector.",
    )
    if waiting:
        post["waiting_items"] = waiting
        post["message"] = "Saved in Doorks. QuickBooks will verify these items first, then process this document automatically · " + ", ".join(w["name"] for w in waiting)
    if automatic:
        post["queue_trigger"] = automatic["trigger"]
        if not waiting:
            post["message"] = "Queued for the next QuickBooks Web Connector run."
    if prior and prior.get("attempts"):
        post["attempts"] = [*prior["attempts"], {k: v for k, v in prior.items() if k != "attempts"}]
    ledger["items"][key] = post
    qb._save(journal(request), ledger)
    if automatic:
        return outcome(kind, number, post["state"], post["message"], waiting)
    return {"state": post["state"]}


def can_retry_rejected_xml(post, lookup):
    if post.get("state") != "uncertain" or not post.get("submitted_at"):
        return False
    if any(post.get(k) for k in ("txn", "reference", "returned_txn", "returned_reference")):
        return False
    # Version 6.40 kept a generic callback error. The reviewer must confirm the parser
    # rejection for those records as well as for responses carrying a specific code.
    if "connector_error" in post:
        if post["connector_error"] != XML_PARSE_ERROR:
            return False
    elif post.get("message") != LEGACY_CONNECTOR_ERROR:
        return False
    return (
        bool(lookup.get("id"))
        and lookup.get("state") == "review"
        and lookup.get("reference") == ""
        and not lookup.get("txn")
        and lookup.get("scope") == post["scope"]
        and lookup.get("kind") == post["kind"]
        and lookup.get("post_attempt_id", post["id"]) == post["id"]
        and lookup["id"] != post.get("used_check_id")
        and lookup.get("no_rows", lookup.get("message") == numbers.NO_MATCH)
        and all(lookup.get(k) == v for k, v in post["check"].items())
    )


def retry_rejected_xml(request, kind, number, payload):
    key = kind + ":" + number
    with directory.profile(request) as (_, record):
        ledger = qb._load(journal(request))
        post = ledger["items"].get(key, {})
        lookup = record.get("number_checks", {}).get(key, {})
        if (
            not payload.confirmed_parse_rejection
            or post.get("scope") != directory.company_scope(record)
            or post.get("id") != payload.post_id
            or lookup.get("id") != payload.check_id
            or not can_retry_rejected_xml(post, lookup)
        ):
            raise HTTPException(409, "Refresh Activity and review the latest QuickBooks result.")
        try:
            current_source(request, record, post)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        # Retain the office-approved mappings but query every Desktop ID and duplicate again.
        retry = {k: post[k] for k in ("kind", "number", "scope", "check", "values")}
        history = list(post.get("attempts", []))
        history.append({k: v for k, v in post.items() if k != "attempts"})
        retry.update(
            id=uuid4().hex,
            state="queued",
            queued_at=directory.now(),
            actor=request.state.auth_user["id"],
            attempts=history,
            used_check_id=lookup["id"],
            confirmed_parse_rejection=True,
            message="Corrected request queued for the next Web Connector run.",
        )
        ledger["items"][key] = retry
        qb._save(journal(request), ledger)
        return {"state": "queued"}


def review_other_invoice(request, number, payload):
    from app.services import pds_qbwc as desktop
    key="invoice:"+number
    with directory.profile(request) as (path,record):
        ledger=qb._load(journal(request))
        post=ledger["items"].get(key,{})
        if (post.get("state")!="blocked" or post.get("id")!=payload.post_id
                or post.get("scope")!=directory.company_scope(record)
                or not post.get("message","").startswith("Possible existing transaction")):
            raise HTTPException(409,"Reopen the current invoice review.")
        try:
            current_source(request,record,post)
        except ValueError as exc:
            raise HTTPException(409,str(exc)) from exc
        candidate=post.get("duplicate_candidate")
        if (candidate or {}).get("txn","")!=payload.txn:
            raise HTTPException(409,"Review the latest matching invoice.")
        lookup=record.get("number_checks",{}).get(key,{})
        if lookup.get("state") in ("queued","confirmed") or (candidate and lookup.get("state")=="matched" and lookup.get("txn")!=payload.txn):
            raise HTTPException(409,"Review the other matching QuickBooks number first.")
        if candidate:
            post.setdefault("other_invoices",[]).append(candidate)
            if lookup.get("txn")==payload.txn:
                lookup.update(state="review",txn="",reference="",message="Office identified this as another invoice.")
                desktop._store(path,record)
        post.setdefault("duplicate_reviews",[]).append(dict(actor=request.state.auth_user["id"],at=directory.now(),candidate=candidate))
        post.update(state="queued",id=uuid4().hex,identify_only=not candidate,
                    message="Queued to check QuickBooks again.")
        qb._save(journal(request),ledger)
        return {"state":"queued"}


def cancel(request, kind, number, post_id):
    with directory.profile(request) as (_, record):
        ledger = qb._load(journal(request))
        post = ledger["items"].get(kind + ":" + number, {})
        if (
            post.get("scope") != directory.company_scope(record)
            or post.get("id") != post_id
            or post.get("state") != "queued"
        ):
            raise HTTPException(409, "Refresh Activity to see the current posting state.")
        post.update(state="cancelled", message="Posting cancelled before submission.")
        qb._save(journal(request), ledger)
        return {"state": "cancelled"}


def start(request, record, session):
    from app.services.pds_desktop_dependencies import resolve
    ledger = qb._load(journal(request))
    for key, post in ledger["items"].items():
        if post["state"] == "queued" and post["scope"] == directory.company_scope(record):
            if post.get("waiting_items"):
                try:
                    if not resolve(request, record, post):
                        continue
                except ValueError as exc:
                    post.update(state="blocked",message=str(exc))
                qb._save(journal(request), ledger)
                if post["state"] != "queued":
                    continue
            session.update(
                stage="post_check_ready",
                post_key=key,
                post_id=post["id"],
                sequence=session.get("sequence", 1) + 1,
            )
            return True
    return False


def add_text(parent, key, value):
    ET.SubElement(parent, key).text = str(value)


def ref(parent, key, list_id):
    add_text(ET.SubElement(parent, key), "ListID", list_id)


def checks(post):
    values = post["values"]
    entity, party = numbers.TYPES[post["kind"]]
    party_type = party.removesuffix("Ref")
    yield "duplicates", entity, None, None
    yield "party", party_type, "ListID", post["check"]["party"]
    for name in dict.fromkeys(line["item"] for line in values["lines"]):
        yield "item:" + name, "Item", "FullName", name
    if post["kind"] == "invoice":
        if values["terms"]:
            yield "terms", "Terms", "FullName", values["terms"]
        flags = {l["taxable"] for l in values["lines"]}
        if True in flags:
            yield "tax_item", "ItemSalesTax", "FullName", values["tax_item"]
            yield "taxable_code", "SalesTaxCode", "FullName", values["taxable_code"]
        if False in flags:
            yield "exempt_code", "SalesTaxCode", "FullName", values["exempt_code"]


def wrap(messages):
    root = ET.Element("QBXML")
    root.append(messages)
    return pds_qbxml.serialize(root)


def check_xml(post, seq):
    msgs = ET.Element("QBXMLMsgsRq", onError="stopOnError")
    for i, (key, typ, tag, value) in enumerate(checks(post)):
        rq = ET.SubElement(msgs, typ + "QueryRq", requestID=f"{seq}-{i}")
        if key == "duplicates":
            add_text(rq, "MaxReturned", 31)
            dates = ET.SubElement(rq, "TxnDateRangeFilter")
            for field in ("FromTxnDate", "ToTxnDate"):
                add_text(dates, field, post["check"]["date"])
            ref(rq, "EntityFilter", post["check"]["party"])
            for field in (
                "TxnID",
                "RefNumber",
                "Memo",
                *(["ExternalGUID"] if typ=="Invoice" else []),
                *(["Subtotal", "SalesTaxTotal"] if typ == "Invoice" else ["TotalAmount"]),
            ):
                add_text(rq, "IncludeRetElement", field)
        else:
            add_text(rq, tag, value)
            for field in (
                ["ListID", "IsActive", "CurrencyRef"]
                if key == "party"
                else ["ListID", "IsActive", "Name", "FullName"]
                + (["TaxRate"] if key == "tax_item" else ["IsTaxable"] if typ == "SalesTaxCode" else [])
            ):
                add_text(rq, "IncludeRetElement", field)
    return wrap(msgs)


def validate_checks(post, session, body):
    expected = list(checks(post))
    if len(body) > len(expected):
        raise ValueError("Unexpected QuickBooks response. Review the mapping.")
    ids = {}
    for i, (key, typ, tag, value) in enumerate(expected):
        if i >= len(body):
            raise ValueError("QuickBooks did not finish checking the mapped items.")
        rs = body[i]
        if rs.tag != typ + "QueryRs" or rs.get("requestID") != f"{session['sequence']}-{i}":
            raise ValueError("Unexpected QuickBooks response. Review the mapping.")
        rows = list(rs)
        if key == "duplicates":
            code = rs.get("statusCode")
            severity = rs.get("statusSeverity", "").lower()
            empty = not rows and (code, severity) in {("1", "info"), ("500", "warn")}
            if not empty and (code != "0" or severity != "info"):
                raise ValueError("QuickBooks could not check for duplicate transactions.")
            if len(rows) >= 31:
                raise ValueError("Too many transactions on the account that day. Review in QuickBooks.")
            for row in rows:
                if row.tag != typ + "Ret":
                    raise ValueError("Unexpected duplicate-check result.")
                amount = (
                    numbers.amount(row.findtext("Subtotal"))
                    + numbers.amount(row.findtext("SalesTaxTotal", "0"))
                    if typ == "Invoice"
                    else numbers.amount(row.findtext("TotalAmount"))
                )
                memo_match=f"Doorks {post['number']}" in row.findtext("Memo", "")
                guid=str(uuid5(NAMESPACE_URL,"doorks:"+post["scope"]+":"+post["kind"]+":"+post["number"]))
                own_guid=row.findtext("ExternalGUID","").strip("{}").lower()==guid
                if own_guid or memo_match:
                    raise ValueError("This transaction identifies the same Doorks document. Find its assigned QuickBooks number.")
                if amount == Decimal(post["check"]["total"]):
                    if typ=="Invoice" and row.findtext("TxnID") and row.findtext("RefNumber"):
                        candidate=dict(txn=row.findtext("TxnID"),reference=row.findtext("RefNumber"),total=str(amount))
                        if candidate in post.get("other_invoices",[]):
                            continue
                        post["duplicate_candidate"]=candidate
                    raise ValueError(
                        f"Possible existing transaction. QuickBooks has a transaction for this account and date (number {row.findtext('RefNumber') or 'unavailable'}, total {amount:.2f}). Use Find assigned QuickBooks number before posting."
                    )
            continue
        if (
            rs.get("statusCode") != "0"
            or rs.get("statusSeverity", "").lower() != "info"
            or len(rows) != 1
            or not rows[0].findtext("ListID")
        ):
            raise ValueError(
                f"QuickBooks could not verify {typ} {value}. Check its exact name and active status."
            )
        row = rows[0]
        if row.findtext("IsActive", "true").lower() != "true":
            raise ValueError(f"{typ} {value} is inactive in QuickBooks.")
        if key == "party":
            currency = row.findtext("CurrencyRef/FullName")
            if (
                row.tag != typ + "Ret"
                or row.findtext("ListID") != value
                or (row.find("CurrencyRef") is not None and (currency or "").casefold() not in USD)
            ):
                raise ValueError(
                    "Review the linked QuickBooks account and its currency. USD is required."
                )
        else:
            if (row.findtext("FullName") or row.findtext("Name") or "").casefold() != value.casefold():
                raise ValueError(f"QuickBooks returned a different name for {value}.")
            if key.startswith("item:") and row.tag not in items.PRICED_TYPES:
                raise ValueError(f"{value} cannot be used as a priced item on this document.")
            if key.startswith("item:") and post.get("queue_trigger"):
                for line in post["values"]["lines"]:
                    allowed = items.EXACT_TYPES.get(line.get("source_type") or line.get("catalog_type"))
                    if line["item"] == value and allowed and row.tag not in allowed:
                        raise ValueError(f"The item type for {value} changed. Review the document.")
            if key == "tax_item" and numbers.amount(row.findtext("TaxRate")) != Decimal(
                post["values"]["tax_rate"]
            ):
                raise ValueError("The QuickBooks sales tax rate differs from the invoice rate.")
            if typ == "SalesTaxCode" and row.findtext("IsTaxable", "").lower() != (
                "true" if key == "taxable_code" else "false"
            ):
                raise ValueError(f"The taxable setting on {value} differs from the invoice.")
        expected_id = post["values"].get("expected_ids", {}).get(key)
        if expected_id and row.findtext("ListID") != expected_id:
            raise ValueError(f"The QuickBooks identity for {value} changed. Reopen the review and select the item again.")
        ids[key] = row.findtext("ListID")
    return ids


def add_xml(post, seq):
    entity, party = numbers.TYPES[post["kind"]]
    msgs = ET.Element("QBXMLMsgsRq", onError="stopOnError")
    rq = ET.SubElement(msgs, entity + "AddRq", requestID=str(seq))
    doc = ET.SubElement(rq, entity + "Add")
    ids, values = post["ids"], post["values"]
    invoice = post["kind"] == "invoice"
    ref(doc, party, ids["party"])
    add_text(doc, "TxnDate", post["check"]["date"])
    addresses = (
        [("BillAddress", values["ship_to"]), ("ShipAddress", values["site"])]
        if invoice
        else [("VendorAddress", values["vendor_address"]), ("ShipAddress", values["ship_to"])]
    )
    for tag, value in addresses:
        if not value:
            continue
        address = ET.SubElement(doc, tag)
        lines = [part for line in value.splitlines() for part in wrap_address(line, 41)]
        if len(lines) > 5:
            raise ValueError(
                "The address needs more than five lines in QuickBooks. Shorten it before posting."
            )
        for i, line in enumerate(lines, 1):
            add_text(address, "Addr" + str(i), line)
    if invoice and len(values["customer_po"]) > 25:
        raise ValueError("The customer PO exceeds the QuickBooks 25-character limit. Review the job before posting.")
    if values["customer_po"]:
        add_text(doc, "PONumber", values["customer_po"])
    if "terms" in ids:
        ref(doc, "TermsRef", ids["terms"])
    if invoice and (due := values.get("due_date") or due_date(values.get("terms"), post["check"]["date"])):
        add_text(doc, "DueDate", due)
    if "tax_item" in ids:
        ref(doc, "ItemSalesTaxRef", ids["tax_item"])
    if values["expected"]:
        add_text(doc, "ExpectedDate", date.fromisoformat(values["expected"]).isoformat())
    if invoice:
        # Desktop already prints RefNumber, DueDate, PONumber and the original
        # amount on statements. Its memo prints too. Keep all scope in Desc.
        add_text(doc, "Memo", text_field("Doorks " + post["number"], 4095, "invoice reference"))
    else:
        memo = "Doorks " + post["number"] + (" | Job " + values["job"] if values["job"] else "")
        refs = values.get("references", {})
        for label, value in (("Customer PO", refs.get("customer_po")), ("Customer WO", refs.get("customer_work_order")),
                             ("Source estimate", refs.get("source_estimate")), ("Ticket estimate", refs.get("ticket_estimate")),
                             ("Service customer", refs.get("service_customer"))):
            if value and not (label == "Ticket estimate" and value == refs.get("source_estimate")):
                memo += " | " + label + " " + value
        text_field(memo, 4095, "document references")
        if values["work"] and len(memo) < 4094:
            narrative = values["work"][:4094-len(memo)]
            memo += "\n" + narrative
        add_text(doc, "Memo", text_field(memo, 4095, "memo"))
    add_text(doc, "IsToBePrinted", "false")
    add_text(doc, "IsToBeEmailed", "false")
    if invoice:
        ref(doc, "CustomerSalesTaxCodeRef", ids.get("taxable_code") or ids["exempt_code"])
    if values.get("references") or (invoice and values.get("job")):
        if values["job"] and len(values["job"]) <= (29 if invoice else 25):
            add_text(doc, "Other" if invoice else "Other1", values["job"])
        if not invoice and len(post["number"]) <= 29:
            add_text(doc, "Other2", post["number"])
    identity = uuid5(
        NAMESPACE_URL, "doorks:" + post["scope"] + ":" + post["kind"] + ":" + post["number"]
    )
    add_text(doc, "ExternalGUID", "{" + str(identity) + "}")
    for line in values["lines"]:
        item = ET.SubElement(doc, entity + "LineAdd")
        ref(item, "ItemRef", ids["item:" + line["item"]])
        add_text(item, "Desc", line["description"])
        add_text(item, "Quantity", line["quantity"])
        rate = Decimal(line["rate"])
        add_text(item, "Rate", format(rate, ".2f") if rate == rate.quantize(CENT) else line["rate"])
        if invoice:
            ref(item, "SalesTaxCodeRef", ids["taxable_code" if line["taxable"] else "exempt_code"])
    if invoice:
        # Description-only lines carry no price, quantity or item mapping.
        refs = [f'Doorks invoice {post["number"]}']
        if values.get("job"):
            refs.append(f'Work order / job {values["job"]}')
        body = " · ".join(refs)
        if values.get("work", "").strip():
            body += "\n" + values["work"].strip()
        for offset in range(0, len(body), 4095):
            note = ET.SubElement(doc, "InvoiceLineAdd")
            add_text(note, "Desc", text_field(body[offset:offset+4095], 4095, "invoice description"))
    for field in [
        "TxnID",
        "RefNumber",
        "TxnDate",
        party,
        "CurrencyRef",
        *(["Subtotal", "SalesTaxTotal"] if invoice else ["TotalAmount"]),
        *(["EditSequence", "Memo", "Other"] if invoice and values.get("job") else []),
    ]:
        add_text(rq, "IncludeRetElement", field)
    return wrap(msgs)


def current_source(request, record, post):
    if numbering._policies(request)[0][post["kind"]] != "quickbooks_assigns_number":
        raise ValueError("The numbering policy changed. Review it before posting.")
    key = post["kind"] + ":" + post["number"]
    if key in numbering._references(request):
        raise ValueError("This document already has a confirmed QuickBooks number.")
    source, check = numbers.source_and_check(request, record, post["kind"], post["number"],
                                             include_references="document_refs" in post["check"])
    if check != post["check"]:
        raise ValueError("The document or linked account changed. Review it again.")
    return source


def transmit(request, record, session):
    ledger = qb._load(journal(request))
    post = ledger["items"].get(session["post_key"], {})
    if (
        post.get("id") != session["post_id"]
        or post.get("scope") != directory.company_scope(record)
        or post.get("state") != "queued"
    ):
        session["stage"] = "verified"
        return ""
    try:
        source = current_source(request, record, post)
        if session["stage"] in ("post_check_ready", "post_check_requested"):
            session["stage"] = "post_check_requested"
            return check_xml(post, session["sequence"])
        if session["stage"] != "post_add_ready":
            return ""
        if post.get("queue_trigger"):
            from app.services.pds_desktop_auto import verify_selections
            verify_selections(request, record, ledger, source, post)
        xml = add_xml(post, session["sequence"])
    except (HTTPException, ValueError) as exc:
        post.update(state="blocked", message=str(getattr(exc, "detail", exc)))
        session["stage"] = "verified"
        qb._save(journal(request), ledger)
        return ""
    # The optional header step is restricted to invoices issued by this build.
    job = post["values"].get("job") or ""
    post["check_work_header"] = (post["kind"]=="invoice" and bool(job)
                                 and len(job)<=29 and job.isprintable() and job==job.strip())
    # Fence retries durably BEFORE releasing even one financial write to Desktop.
    post.update(
        state="issued",
        submitted_at=directory.now(),
        message="Submitted to Desktop. If no receipt arrives, check QuickBooks before taking further action.",
    )
    qb._save(journal(request), ledger)
    session["stage"] = "post_add_requested"
    return xml


def consume(request, record, session, response, hresult):
    from app.services import pds_qbwc as desktop

    ledger = qb._load(journal(request))
    post = ledger["items"].get(session["post_key"], {})
    is_add = session["stage"] == "post_add_requested"
    session["stage"] = "verified"
    if (
        post.get("id") != session["post_id"]
        or post.get("scope") != directory.company_scope(record)
        or post.get("state") != ("issued" if is_add else "queued")
    ):
        return "100"
    try:
        if hresult:
            post["connector_error"] = hresult.strip().lower()[:32]
            if is_add and post["connector_error"] == XML_PARSE_ERROR:
                raise ValueError("QuickBooks rejected the request while parsing XML. Check for an assigned number with the number field blank.")
            raise ValueError(LEGACY_CONNECTOR_ERROR)
        root = desktop._parse_xml(response)
        body = root.find("QBXMLMsgsRs")
        if root.tag != "QBXML" or body is None:
            raise ValueError("Incomplete QuickBooks reply.")
        if not is_add:
            post.pop("duplicate_candidate",None)
            post["ids"] = validate_checks(post, session, body)
            if post.get("identify_only"):
                raise ValueError("The previous matching invoice was not found. Reopen Review for QuickBooks to post.")
            qb._save(journal(request), ledger)
            session.update(stage="post_add_ready", sequence=session["sequence"] + 1)
            return "95"
        entity, party = numbers.TYPES[post["kind"]]
        if (
            len(body) != 1
            or body[0].tag != entity + "AddRs"
            or body[0].get("requestID") != str(session["sequence"])
        ):
            raise ValueError("Unexpected QuickBooks receipt. Check the transaction before continuing.")
        rs = body[0]
        if (
            rs.get("statusSeverity", "").lower() == "error"
            and rs.get("statusCode") not in (None, "", "0")
            and not len(rs)
        ):
            post.update(
                state="blocked",
                message="QuickBooks rejected this document: "
                + rs.get("statusMessage", "Check the Web Connector log.")[:350],
            )
        else:
            rows = rs.findall(entity + "Ret")
            if len(rows) == 1:
                post["returned_txn"] = (rows[0].findtext("TxnID") or "")[:128]
                post["returned_reference"] = (rows[0].findtext("RefNumber") or "")[:11]
            if (
                len(rows) != 1
                or rs.get("statusCode") != "0"
                or not numbers.transaction_matches(
                    rows[0], dict(post["check"], reference=""), entity, party
                )
            ):
                raise ValueError(
                    "Check the transaction in Desktop. Its returned number, account, date or amount needs review."
                )
            post.update(
                state="created",
                reference=rows[0].findtext("RefNumber"),
                txn=rows[0].findtext("TxnID"),
                received_at=directory.now(),
                message="Created in QuickBooks. Confirm the returned number for the saved document.",
            )
            # The receipt survives browser refreshes, connector restarts and interrupted local acknowledgment.
    except (ValueError, ET.ParseError, HTTPException) as exc:
        post.update(
            state="uncertain" if is_add else "blocked", message=str(getattr(exc, "detail", exc))[:500]
        )
    qb._save(journal(request), ledger)
    if post["state"] == "created":
        attach_check(record, post)
        if post.get("save_returned_number") and post.get("actor"):
            # The validated receipt is durable before local numbering/PDF work starts.
            try:
                numbers.save_checked_reference(request,record,post["kind"],post["number"],
                    record["number_checks"][post["kind"]+":"+post["number"]],post["actor"],"connector_receipt")
            except (HTTPException, OSError, ValueError) as exc:
                post["message"]="Created in QuickBooks. Number needs review: "+str(getattr(exc,"detail",exc))[:250]
            else:
                post["message"]="Created in QuickBooks. Assigned number saved."
            qb._save(journal(request),ledger)
        if post.get("check_work_header"):
            from app.services import pds_work_order_header
            pending = pds_work_order_header.begin(post, session, rows[0])
            qb._save(journal(request),ledger)
            if pending:
                return "96"
    return "100"


def attach_check(record, post):
    record.setdefault("number_checks", {})[post["kind"] + ":" + post["number"]] = dict(
        post["check"],
        id=post["id"],
        state="matched",
        kind=post["kind"],
        scope=post["scope"],
        reference=post["reference"],
        txn=post["txn"],
        message="QuickBooks returned this number. Confirm it for the saved document.",
    )
