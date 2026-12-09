"""Office-approved master additions and invoice balance reads for a paired Desktop company."""

from collections import Counter
import hashlib
import json
import re
from datetime import date
from decimal import Decimal, InvalidOperation
from uuid import uuid4
from xml.etree import ElementTree as ET

from fastapi import HTTPException
from app.services import pds_desktop_directory as directory, pds_desktop_items as items
from app.services import pds_desktop_numbers as numbers, pds_desktop_posting as posting
from app.services import pds_quickbooks_numbering as numbering

KINDS = {"customers": "Customer", "suppliers": "Vendor", "vendors": "Vendor", "parts": "ItemNonInventory"}


def sources(request, kind):
    if kind == "parts":
        from app.routers import data

        return [
            v
            for v in data._read_parts_catalog(data._parts_path(request)).get("items", [])
            if v.get("id") and not v.get("catalog_archived")
        ]
    return directory.local_rows(request, kind)


def quoted_parts(request):
    from app.routers import pds_supplier_quotes as quotes
    rows = quotes._read(quotes._folder(request) / "requests.json")
    return [dict(id="rfq-" + r["id"], item_type="quote", supplier_quote_id=r["id"],
                 part_number=r["supplier_name"] + " Quote " + r["supplier_quote_number"],
                 description=r["description"], supplier_rate=r["supplier_cost"])
            for r in rows if r.get("id") and not r.get("discarded_at") and r.get("supplier_quote_number")
            and r.get("status") in {"quote_received", "ready_for_estimate"} and r.get("supplier_cost") is not None]


def fields(row, kind):
    if kind == "parts":
        return dict(
            name=row.get("part_number") or row.get("description") or "",
            description=row.get("description") or "",
            price=row.get("price"),
            cost=row.get("supplier_rate"),
            entity="ItemService" if row.get("item_type") == "service" else "ItemNonInventory",
            **({"quote_id": row["supplier_quote_id"]} if row.get("item_type") == "quote" else {}),
        )
    return dict(
        name=directory.local_name(row, kind),
        entity=KINDS[kind],
        email=(row.get("invoice_email") if kind == "customers" else "") or row.get("email") or "",
        phone=row.get("phone_number") or row.get("phone") or "",
        address=row.get("billing_address") or row.get("address") or "",
        city=(row.get("city") or "") if not row.get("billing_address") else "",
        state=(row.get("state") or "") if not row.get("billing_address") else "",
        postal=(row.get("zip_code") or "") if not row.get("billing_address") else "",
    )


def line_fields(line, kind, item_type):
    return dict(name=line.get("code") or line.get("suggested") or line["description"], description=line["description"],
                entity="ItemService" if item_type == "service" else "ItemNonInventory",
                price=line["rate"] if kind == "invoice" else None, cost=line["rate"] if kind == "supplier_po" else None)


def source_revision(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def source(request, kind, local):
    rows = quoted_parts(request) if kind == "parts" and local.startswith("rfq-") else sources(request, kind)
    matches = [r for r in rows if r.get("id") == local]
    if len(matches) != 1:
        raise HTTPException(409, "Select a current Doorks record with a unique ID.")
    return fields(matches[0], kind)


def clean(text, limit):
    text = str(text or "").strip()
    if not text or len(text) > limit or not text.isprintable():
        raise HTTPException(422, f"Enter printable text within {limit} characters.")
    return text


def queue_key(scope, kind, local):
    return hashlib.sha256(json.dumps([scope, kind, local]).encode()).hexdigest()


def catalog_state(db, record, kind, local, name):
    scope = directory.company_scope(record)
    existing = directory.link_row(db, scope, kind, local)
    if existing:
        if kind == "parts":
            found = db.execute(
                "SELECT name FROM desktop_items WHERE run=? AND id=?",
                (items.status(record).get("run", ""), existing),
            ).fetchone()
        else:
            found = db.execute(
                "SELECT json_extract(data,'$.name') FROM names WHERE run=? AND id=? AND entity=?",
                (directory.summary(record)["run"], existing, KINDS[kind]),
            ).fetchone()
        if not found:
            return (
                "review",
                "The previously linked Desktop record is absent from the current active list. Review the existing match.",
            )
        return "linked", "QuickBooks · " + found[0]
    queue = record.get("master_queue", {}).get(queue_key(scope, kind, local))
    if queue and queue["state"] not in ("blocked", "rejected"):
        return queue["state"], queue["detail"]
    if kind == "parts":
        run = items.status(record).get("run")
        if not run:
            return "review", "Read the Desktop item list first."
        match = db.execute(
            "SELECT name FROM desktop_items WHERE run=? AND (leaf_key=? OR full_key=? OR part_key=?) LIMIT 1",
            (run, *[items.key(name)] * 3),
        ).fetchone()
    else:
        run = directory.summary(record)["run"]
        if not run:
            return "review", "Read the Desktop customer/vendor directory first."
        match = db.execute(
            "SELECT 1 FROM names WHERE run=? AND (lower(json_extract(data,'$.name'))=lower(?) OR search=?) LIMIT 1",
            (run, name, directory.norm(name)),
        ).fetchone()
        if not match and kind == "customers":
            compact = directory.compact_name(name)
            match = db.execute(
                f"SELECT 1 FROM names WHERE run=? AND entity='Customer' AND {directory.PACKED_NAME} IN (?,?,?,?) LIMIT 1",
                (run, compact, 'the'+compact, 'a'+compact, 'an'+compact),
            ).fetchone()
    if match:
        return "review", "A saved Desktop name matches. Review the existing entry."
    return "available", queue["detail"] if queue else ""


def browse(request, kind, term):
    with directory.profile(request, require_catalog=False) as (_, record), directory.connection(
        request
    ) as db:
        scope = directory.company_scope(record)
        matches = []
        rows = sources(request, kind)
        for row in (quoted_parts(request) + rows if kind == "parts" else rows):
            local, name = row.get("id"), fields(row, kind)["name"]
            if local and name and term.casefold() in name.casefold():
                status, detail = catalog_state(db, record, kind, local, name)
                matches.append(
                    dict(
                        id=local,
                        name=name,
                        status=status,
                        detail=detail,
                        revision=source_revision(fields(row, kind)),
                        item_type=row.get("item_type", "part"),
                        price=row.get("price"),
                        cost=row.get("supplier_rate"),
                    )
                )
                if len(matches) == 60:
                    break
        recent = [
            dict(name=r["name"], kind=r["kind"], state=r["state"], detail=r["detail"])
            for r in reversed(list(record.get("master_queue", {}).values()))
            if r["scope"] == scope
        ]
        rule = record.get("master_policies", {}).get(
            queue_key(scope, "policy", kind), {"enabled": False, "revision": ""}
        )
        return dict(items=matches, recent=recent[:40], policy=policy_view(rule))


def checked_fields(raw, kind, name, income_account, expense_account, asset_account, inventory):
    name = clean(name, 31 if kind == "parts" else 41)
    if ":" in name:
        raise HTTPException(422, "Choose a top-level name without a colon.")
    if inventory and (kind != "parts" or raw["entity"] == "ItemService" or raw.get("quote_id")):
        raise HTTPException(422, "Inventory tracking applies to physical catalog parts.")
    if kind != "parts":
        caps = {"email": 1023, "phone": 21, "city": 31, "state": 21, "postal": 13}
        if any(
            len(raw.get(k, "") or "") > n or any(not c.isprintable() for c in raw.get(k, "") or "")
            for k, n in caps.items()
        ):
            raise HTTPException(422, "Review the contact fields for QuickBooks length or formatting.")
        lines = raw.get("address", "").splitlines()
        if len(lines) > 5 or any(len(line) > 41 or not line.isprintable() for line in lines if line):
            raise HTTPException(
                422,
                "Review the address in Doorks. Desktop allows five address lines with 41 characters each.",
            )
    accounts = {}
    if kind == "parts":
        for label in ("price", "cost"):
            if raw.get(label) not in ("", None):
                try:
                    value = Decimal(str(raw[label]))
                    if (
                        not value.is_finite()
                        or value < 0
                        or value > 999999999
                        or value != value.quantize(Decimal(".00001"))
                    ):
                        raise ValueError()
                except (InvalidOperation, ValueError):
                    raise HTTPException(422, "Review the catalog price and supplier cost before approving.")
        accounts = {"income": clean(income_account, 159)}
        if raw["entity"] != "ItemService" or expense_account:
            accounts["expense"] = clean(expense_account, 159)
        if inventory:
            accounts["asset"] = clean(asset_account, 159)
    return name, accounts


def policy_view(rule):
    return {
        k: v
        for k, v in rule.items()
        if k in ("enabled", "revision", "income_account", "expense_account", "asset_account", "inventory")
    }


def save_policy(
    request,
    kind,
    enabled,
    previous,
    income_account="",
    expense_account="",
    asset_account="",
    inventory=False,
):
    from app.services import pds_qbwc as desktop

    with directory.profile(request, require_catalog=False) as (path, record), directory.connection(
        request
    ) as db:
        scope = directory.company_scope(record)
        key = queue_key(scope, "policy", kind)
        policies = record.setdefault("master_policies", {})
        old = policies.get(key, {})
        if old.get("revision", "") != previous:
            raise HTTPException(409, "Another administrator changed this setup. Refresh before saving.")
        if enabled:
            catalog = (
                items.status(record).get("run") if kind == "parts" else directory.summary(record)["run"]
            )
            if not catalog:
                raise HTTPException(409, "Refresh the Desktop lists before enabling future additions.")
            checked_fields(
                {"entity": KINDS[kind]},
                kind,
                "Setup",
                income_account,
                expense_account,
                asset_account,
                inventory,
            )
        generation = uuid4().hex
        baseline = old.get("baseline") if old.get("enabled") and enabled else generation
        if enabled and generation == baseline:
            db.execute(
                "CREATE TABLE IF NOT EXISTS master_baseline (generation TEXT,local TEXT,PRIMARY KEY(generation,local))"
            )
            db.execute("INSERT INTO master_baseline VALUES (?,?)", (generation, ""))
            db.executemany(
                "INSERT OR IGNORE INTO master_baseline VALUES (?,?)",
                [(generation, r["id"]) for r in sources(request, kind) if r.get("id")],
            )
            db.commit()  # Persist the snapshot before referencing it in the paired connector profile.
        rule = dict(
            enabled=enabled,
            scope=scope,
            kind=kind,
            actor=str(request.state.auth_user["id"]),
            revision=generation,
            baseline=baseline,
            inventory=inventory,
            income_account=income_account,
            expense_account=expense_account,
            asset_account=asset_account,
        )
        for entry in record.get("master_queue", {}).values():
            if (
                entry["scope"] == scope
                and entry["kind"] == kind
                and entry.get("automatic")
                and entry["state"] == "queued"
            ):
                entry.update(
                    state="blocked", detail="Automatic approval changed. Review this record individually."
                )
        policies[key] = rule
        desktop._store(path, record)
        return policy_view(rule)


def discover(request, record, session):
    scope = directory.company_scope(record)
    policies = [
        r for r in record.get("master_policies", {}).values() if r["scope"] == scope and r["enabled"]
    ]
    if not policies:
        return
    queue = record.setdefault("master_queue", {})
    count = 0
    with directory.connection(request) as db:
        for rule in policies:
            kind = rule["kind"]
            baseline = {
                r[0]
                for r in db.execute(
                    "SELECT local FROM master_baseline WHERE generation=?", (rule["baseline"],)
                )
            }
            if not (
                items.status(record).get("run") if kind == "parts" else directory.summary(record)["run"]
            ):
                continue
            if "" not in baseline:
                continue  # A missing snapshot cannot authorize historical records.
            active = sources(request, kind)

            def key_name(r):
                label = directory.norm(fields(r, kind)["name"])
                return re.sub(r" (llc|inc|corp|ltd)$", "", label) if kind != "parts" else label

            counts = Counter(key_name(r) for r in active)
            for localrow in active:
                local = localrow.get("id")
                key = queue_key(scope, kind, local)
                if not local or local in baseline or key in queue:
                    continue
                raw = fields(localrow, kind)
                inventory = rule["inventory"] and raw["entity"] != "ItemService"
                entry = dict(
                    scope=scope,
                    local=local,
                    kind=kind,
                    entity="ItemInventory" if inventory else raw["entity"],
                    name=raw["name"],
                    source=raw,
                    actor=rule["actor"],
                    automatic=rule["revision"],
                    id=uuid4().hex,
                )
                try:
                    if counts[key_name(localrow)] != 1:
                        raise HTTPException(
                            409, "Multiple Doorks records share this name. Review their identities first."
                        )
                    name, accounts = checked_fields(
                        raw,
                        kind,
                        raw["name"],
                        rule["income_account"],
                        rule["expense_account"] if raw["entity"] != "ItemService" else "",
                        rule["asset_account"],
                        inventory,
                    )
                    status, detail = catalog_state(db, record, kind, local, name)
                    if status != "available":
                        entry.update(state="blocked", detail=detail)
                    else:
                        entry.update(
                            state="queued",
                            detail="Approved by the future-record setup. Awaiting Desktop checks.",
                            accounts=accounts,
                        )
                except HTTPException as exc:
                    entry.update(state="blocked", detail=str(exc.detail))
                queue[key] = entry
                count += 1
                if count >= 15:
                    return


def queue_entry(request, record, kind, local, raw, name, accounts, inventory):
    scope = directory.company_scope(record)
    key = queue_key(scope, kind, local)
    record.setdefault("master_queue", {})[key] = dict(
        scope=scope,
        local=local,
        kind=kind,
        entity="ItemInventory" if inventory else raw["entity"],
        name=name,
        source=raw,
        accounts=accounts,
        actor=str(request.state.auth_user["id"]),
        id=uuid4().hex,
        state="queued",
        detail="Waiting for Desktop name and account checks.",
    )


def enqueue(
    request,
    kind,
    local,
    name,
    revision,
    income_account="",
    expense_account="",
    asset_account="",
    inventory=False,
):
    from app.services import pds_qbwc as desktop

    with directory.profile(request, require_catalog=False) as (path, record), directory.connection(
        request
    ) as db:
        raw = source(request, kind, local)
        if source_revision(raw) != revision:
            raise HTTPException(409, "The Doorks record changed. Refresh and review its current fields.")
        name, accounts = checked_fields(
            raw, kind, name, income_account, expense_account, asset_account, inventory
        )
        scope = directory.company_scope(record)
        key = queue_key(scope, kind, local)
        for label in {name, raw["name"]}:
            status, detail = catalog_state(db, record, kind, local, label)
            if status in ("queued", "issued", "created"):
                return dict(status=status)
            if status != "available":
                raise HTTPException(409, detail)
        queue_entry(request, record, kind, local, raw, name, accounts, inventory)
        desktop._store(path, record)
        return dict(status="queued")


def confirmed_ref(request, record, number):
    ref = numbering._references(request).get("invoice:" + number, {})
    if ref.get("quickbooks_company_id") != directory.company_scope(record) or not ref.get(
        "quickbooks_record_id"
    ):
        raise HTTPException(409, "Confirm this invoice and its company in QuickBooks first.")
    return ref


INVOICE_PAY_URL = re.compile(r"https://connect\.intuit\.com/portal/app/CommerceNetwork/view/[A-Za-z0-9_-]+(?:\?[A-Za-z0-9_&=%.-]+)?")


def setup_invoice(request, number, pay_url):
    from app.services import pds_qbwc as desktop

    number = clean(number, 48).upper()
    if pay_url and not INVOICE_PAY_URL.fullmatch(pay_url):
        raise HTTPException(
            422, "Paste the invoice-specific QuickBooks Pay Now link from the issued invoice."
        )
    with directory.profile(request) as (path, record):
        ref = confirmed_ref(request, record, number)
        doc = request.app.state.documents_store.get_document(number + ".pdf") or {}
        customer = doc.get("customer_id")
        if not customer:
            raise HTTPException(409, "Link the saved invoice to a CRM customer first.")
        party = directory.reference_for(request, record, "customers", customer, "")
        if not party:
            raise HTTPException(409, "Confirm the Desktop customer match first.")
        scope = directory.company_scope(record)
        table = record.setdefault("portal_invoices", {})
        if pay_url and any(
            r["pay_url"].split("?")[0] == pay_url.split("?")[0]
            and (r["scope"], r["number"]) != (scope, number)
            for r in table.values()
        ):
            raise HTTPException(409, "This payment link already belongs to another invoice.")
        table[queue_key(scope, "invoice", number)] = dict(
            number=number,
            scope=scope,
            txn=ref["quickbooks_record_id"],
            customer=customer,
            party=party["list_id"],
            reference=ref["quickbooks_number"],
            pay_url=pay_url,
            id=uuid4().hex,
        )
        desktop._store(path, record)
        return dict(status="queued")


def follow_confirmed_invoices(request, record):
    """Discover already confirmed transactions for read-only portal balances."""
    if not directory.summary(record)["run"]:
        return
    scope = directory.company_scope(record)
    table = record.setdefault("portal_invoices", {})
    added = 0
    with directory.connection(request) as db:
        for key, reference in numbering._references(request).items():
            if not key.startswith("invoice:") or reference.get("quickbooks_company_id") != scope:
                continue
            number = key.removeprefix("invoice:")
            if not numbers.qb.INVOICE_RE.fullmatch(number):
                continue
            slot = queue_key(scope, "invoice", number)
            if (
                slot in table
                or not reference.get("quickbooks_record_id")
                or not reference.get("quickbooks_number")
            ):
                continue
            doc = request.app.state.documents_store.get_document(number + ".pdf") or {}
            customer = doc.get("customer_id")
            party = directory.link_row(db, scope, "customers", customer) if customer else ""
            if not party or numbers.source_hash("invoice", doc) != reference.get("source_hash"):
                continue
            table[slot] = dict(
                number=number,
                scope=scope,
                txn=reference["quickbooks_record_id"],
                customer=customer,
                party=party,
                reference=reference["quickbooks_number"],
                pay_url="",
                id=uuid4().hex,
            )
            added += 1
            if added >= 30:
                break


def start(request, record, session):
    scope = directory.company_scope(record)
    if not session.get("master_discovered"):
        discover(request, record, session)
        follow_confirmed_invoices(request, record)
        session["master_discovered"] = True
    for key, row in record.get("master_queue", {}).items():
        if (
            row["scope"] == scope
            and row["state"] == "queued"
            and (not row.get("automatic") or session.get("master_auto_count", 0) < 15)
        ):
            if row.get("automatic"):
                session["master_auto_count"] = session.get("master_auto_count", 0) + 1
            session.update(stage="master_check_ready", master_key=key)
            return True
    seen = session.setdefault("portal_checked", [])
    from app.services import pds_po_receipt_sync as receipts
    if len(seen) >= 30:
        return receipts.start(request,record,session)
    for key, row in sorted(
        record.get("portal_invoices", {}).items(), key=lambda pair: pair[1].get("attempted_at", "")
    ):
        if row["scope"] == scope and key not in seen:
            session.update(stage="balance_ready", master_key=key)
            seen.append(key)
            return True
    return receipts.start(request,record,session)


def probes(row):
    if row["kind"] == "parts":
        yield "Item", row["name"], ""
    else:
        for typ in ("Customer", "Vendor", "Employee", "OtherName"):
            yield typ, row["name"], ""
    for role, name in row["accounts"].items():
        yield "Account", name, role


def transmit(request, record, session):
    stage = session["stage"]
    key = session["master_key"]
    msgs = ET.Element("QBXMLMsgsRq", onError="continueOnError")
    put = posting.add_text
    if stage.startswith("balance_"):
        row = record["portal_invoices"][key]
        row["attempted_at"] = directory.now()
        query = ET.SubElement(msgs, "InvoiceQueryRq", requestID=row["id"])
        put(query, "TxnID", row["txn"])
        put(query, "IncludeLinkedTxns", "true")
        session["stage"] = "balance_requested"
        return posting.wrap(msgs)
    row = record["master_queue"][key]
    if stage in ("master_add_requested",) or row["state"] != "queued":
        return ""
    if stage.startswith("master_check"):
        for i, (typ, name, role) in enumerate(probes(row)):
            query = ET.SubElement(msgs, typ + "QueryRq", requestID=f"{row['id']}-{i}")
            if role and name.isdigit():
                put(query, "ActiveStatus", "ActiveOnly")
                for field in ("ListID", "FullName", "AccountNumber", "AccountType", "IsActive"):
                    put(query, "IncludeRetElement", field)
            elif role:
                put(query, "FullName", name)
            else:
                put(query, "MaxReturned", 15)
                put(query, "ActiveStatus", "All")
                filt = ET.SubElement(query, "NameFilter")
                put(filt, "MatchCriterion", "Contains")
                search_name = (
                    re.sub(r"[ ,]+(?:llc|inc\.?|corp\.?|ltd\.?)$", "", name, flags=re.I)
                    if row["kind"] != "parts"
                    else name
                )
                put(filt, "Name", search_name or name)
                for tag in ("ListID", "Name", "FullName", "IsActive"):
                    put(query, "IncludeRetElement", tag)
        session["stage"] = "master_check_requested"
    else:
        try:
            if row.get("origin"):
                line = posting.master_line(request, record, row["origin"])
                current = line_fields(line, row["origin"]["kind"], row["source_type"])
                with directory.connection(request) as db:
                    if db.execute("SELECT 1 FROM desktop_charge_matches WHERE company=? AND identity=?",
                                  (row["scope"], row["line_identity"])).fetchone():
                        raise ValueError("The office already linked this line. Review the saved match.")
            else:
                current = source(request, row["kind"], row["local"])
            if current != row["source"]:
                raise ValueError("The Doorks record changed. Review it again.")
        except (HTTPException, ValueError) as exc:
            row.update(state="blocked", detail=str(getattr(exc, "detail", exc)))
            session["stage"] = "verified"
            return ""
        add = ET.SubElement(
            ET.SubElement(msgs, row["entity"] + "AddRq", requestID=row["id"]), row["entity"] + "Add"
        )
        put(add, "Name", row["name"])
        if row["kind"] == "parts":
            inventory = row["entity"] == "ItemInventory"
            both = "expense" in row["account_ids"]
            values = (
                add if inventory else ET.SubElement(add, "SalesAndPurchase" if both else "SalesOrPurchase")
            )
            desc = current["description"][:4095]
            if desc:
                put(values, "SalesDesc" if both else "Desc", desc)
            if current.get("price") not in ("", None):
                put(values, "SalesPrice" if both else "Price", format(Decimal(str(current["price"])), "f"))
            posting.ref(values, "IncomeAccountRef" if both else "AccountRef", row["account_ids"]["income"])
            if both:
                if desc:
                    put(values, "PurchaseDesc", desc)
                if current.get("cost") not in ("", None):
                    put(values, "PurchaseCost", format(Decimal(str(current["cost"])), "f"))
                posting.ref(
                    values,
                    "COGSAccountRef" if inventory else "ExpenseAccountRef",
                    row["account_ids"]["expense"],
                )
            if inventory:
                posting.ref(values, "AssetAccountRef", row["account_ids"]["asset"])
        else:
            # Only copy contact fields supported by this request. Reject bad source data before issuing a write.
            address = current.get("address", "")
            if address or any(current.get(k) for k in ("city", "state", "postal")):
                node = ET.SubElement(add, "BillAddress" if row["entity"] == "Customer" else "VendorAddress")
                for i, line in enumerate(address.splitlines()[:5], 1):
                    put(node, "Addr" + str(i), line)
                for key, tag in [("city", "City"), ("state", "State"), ("postal", "PostalCode")]:
                    if current.get(key):
                        put(node, tag, current[key])
            if current.get("phone"):
                put(add, "Phone", current["phone"][:21])
            if current.get("email") and len(current["email"]) <= 1023:
                put(add, "Email", current["email"])
        row.update(
            state="issued",
            detail="Sent to Desktop. If the receipt is missing, reconcile in Desktop before retrying.",
        )
        session["stage"] = "master_add_requested"
    return posting.wrap(msgs)


def money(value):
    try:
        n = Decimal(value)
        if not n.is_finite() or n != n.quantize(Decimal(".01")):
            raise ValueError()
        return format(n, ".2f")
    except (InvalidOperation, TypeError):
        raise ValueError("Invalid Desktop amount.") from None


def consume(request, record, session, response, hresult):
    from app.services import pds_qbwc as desktop

    stage, key = session["stage"], session["master_key"]
    balance = stage == "balance_requested"
    checking = stage == "master_check_requested"
    row = record["portal_invoices" if balance else "master_queue"][key]
    try:
        if hresult:
            raise ValueError("Desktop reported a connection or request error.")
        root = desktop._parse_xml(response)
        body = root.find("QBXMLMsgsRs")
        if body is None:
            raise ValueError("Missing Desktop receipt.")
        if checking:
            expected = list(probes(row))
            if len(body) != len(expected):
                raise ValueError("Desktop did not finish checking names and accounts.")
            ids = {}
            for i, (rs, (typ, name, role)) in enumerate(zip(body, expected)):
                no_match = (
                    not role
                    and len(rs) == 0
                    and rs.get("statusCode") == "500"
                    and rs.get("statusSeverity", "").lower() == "warn"
                )
                success = (
                    rs.get("statusCode") in ("0", "1") and rs.get("statusSeverity", "").lower() == "info"
                )
                if (
                    rs.tag != typ + "QueryRs"
                    or rs.get("requestID") != f"{row['id']}-{i}"
                    or not (success or no_match)
                ):
                    raise ValueError("Desktop could not verify the list. Review the name and accounts.")
                if not role:
                    if len(rs):
                        raise ValueError(
                            "A similar or inactive Desktop name exists. Review and link the existing record."
                        )
                else:
                    candidates = rs.findall("AccountRet")
                    if name.isdigit():
                        candidates = [item for item in candidates if item.findtext("AccountNumber") == name]
                    acc = candidates[0] if len(candidates) == 1 else None
                    allowed = (
                        {"Income", "OtherIncome"}
                        if role == "income"
                        else {"Expense", "OtherExpense", "CostOfGoodsSold"}
                    )
                    if row["entity"] == "ItemInventory" and role in ("expense", "asset"):
                        allowed = {"CostOfGoodsSold"} if role == "expense" else {"OtherCurrentAsset"}
                    if (
                        acc is None
                        or acc.findtext("AccountType") not in allowed
                        or acc.findtext("IsActive", "true").lower() != "true"
                        or (not name.isdigit() and (acc.findtext("FullName") or acc.findtext("Name") or "").casefold() != name.casefold())
                        or not acc.findtext("ListID")
                    ):
                        raise ValueError(f"Verify the active {role} account number or exact full name.")
                    ids[role] = acc.findtext("ListID")
            row["account_ids"] = ids
            session["stage"] = "master_add_ready"
            return "80"
        if len(body) != 1 or body[0].get("requestID") != row["id"]:
            raise ValueError("Unmatched Desktop receipt.")
        rs = body[0]
        typ = "Invoice" if balance else row["entity"]
        if rs.tag != typ + ("QueryRs" if balance else "AddRs"):
            raise ValueError("Unexpected Desktop response type.")
        if rs.get("statusCode") != "0" or rs.get("statusSeverity", "").lower() != "info":
            if not balance and rs.get("statusSeverity", "").lower() == "error" and not len(rs):
                row.update(
                    state="rejected",
                    detail="Desktop rejected the add. Review the name, accounts and Desktop error "
                    + str(rs.get("statusCode"))[:12]
                    + ".",
                )
            raise ValueError("Desktop did not confirm this record.")
        ret = rs.find(typ + "Ret")
        if ret is None or len(rs) != 1:
            raise ValueError("Missing Desktop result.")
        if balance:
            if (ret.findtext("TxnID"), ret.findtext("CustomerRef/ListID"), ret.findtext("RefNumber")) != (
                row["txn"],
                row["party"],
                row["reference"],
            ):
                raise ValueError("Invoice identity changed.")
            amount = money(ret.findtext("BalanceRemaining"))
            payments = []
            for link in ret.findall("LinkedTxn"):
                if link.findtext("TxnType") == "ReceivePayment":
                    day = date.fromisoformat(link.findtext("TxnDate") or "").isoformat()
                    payments.append(
                        dict(date=day, amount=money(abs(Decimal(link.findtext("Amount") or "NaN"))))
                    )
            from app.services.pds_paid_invoices import settled_amount
            row.update(balance=amount, payments=payments, as_of=directory.now(), error="",
                       settled_amount=settled_amount(ret, amount, payments))
            from app.services.pds_materials_deposit import apply_payment
            apply_payment(request, record, row)
        else:
            lid = ret.findtext("ListID")
            if (
                not lid
                or (ret.findtext("FullName") or ret.findtext("Name")) != row["name"]
                or ret.findtext("IsActive", "true").lower() != "true"
            ):
                raise ValueError("Desktop returned an unexpected list identity.")
            with directory.connection(request) as db:
                existing = directory.link_row(db, row["scope"], row["kind"], row["local"])
                if existing and existing != lid:
                    raise ValueError("The Doorks link changed while Desktop was processing.")
                if row["kind"] == "customers" and db.execute(
                    "SELECT 1 FROM links WHERE company=? AND kind='customers' AND remote=? AND local!=?",
                    (row["scope"], lid, row["local"]),
                ).fetchone():
                    raise ValueError("A different customer already uses this account. Review shared billing in Setup.")
                db.execute(
                    "INSERT OR IGNORE INTO links VALUES (?,?,?,?,?,?)",
                    (row["scope"], row["kind"], row["local"], lid, row["actor"], directory.now()),
                )
                if directory.link_row(db, row["scope"], row["kind"], row["local"]) != lid:
                    raise ValueError("The returned entry is linked elsewhere. Reconcile in Desktop.")
                if row["kind"] == "parts":
                    if row.get("line_identity"):
                        saved = db.execute("SELECT remote FROM desktop_charge_matches WHERE company=? AND identity=?",
                                           (row["scope"], row["line_identity"])).fetchone()
                        if saved and saved["remote"] != lid:
                            raise ValueError("The line match changed. Reconcile the returned item in QuickBooks.")
                        db.execute("INSERT OR IGNORE INTO desktop_charge_matches VALUES (?,?,?,?,?)",
                                   (row["scope"], row["line_identity"], lid, row["actor"], directory.now()))
                    run = items.status(record).get("run")
                    canon = items.key(row["name"])
                    if run:
                        db.execute(
                            "INSERT OR REPLACE INTO desktop_items VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                            (
                                run,
                                lid,
                                row["name"],
                                canon,
                                canon,
                                row["source"]["name"],
                                items.key(row["source"]["name"]),
                                "line",
                                "",
                                row["source"]["description"],
                                items.key(row["source"]["description"]),
                            ),
                        )
                else:
                    data = directory._entry(ret, row["entity"])
                    if not data:
                        raise ValueError("Unexpected nested or inactive Desktop name.")
                    db.execute(
                        "INSERT OR REPLACE INTO names VALUES (?,?,?,?,?)",
                        (
                            directory.summary(record)["run"],
                            row["entity"],
                            lid,
                            directory.norm(row["name"]),
                            json.dumps(data),
                        ),
                    )
            row.update(state="created", detail="Created and linked to Desktop.", list_id=lid)
    except (ValueError, TypeError, InvalidOperation, ET.ParseError) as exc:
        if balance:
            row.update(error=str(exc), balance=None, payments=[])
        elif checking:
            row.update(state="blocked", detail=str(exc))
        elif row["state"] != "rejected":
            row.update(state="issued", detail="Result requires reconciliation in QuickBooks. " + str(exc))
    session["stage"] = "verified"
    return "100"
