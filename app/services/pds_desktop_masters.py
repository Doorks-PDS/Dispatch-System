"""Office-approved master additions and invoice balance reads for a paired Desktop company."""

from collections import Counter
import hashlib
import json
import re
import sqlite3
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


def recover_typed_part(db, record, local, owner, target, code):
    """Move only a confirmed temporary typed-line link to its exact physical SKU.

    Keep the original master request and charge mapping for document replay.
    Caller has checked uniqueness in both catalogs and the posting history.
    """
    scope = directory.company_scope(record)
    identity = "code:" + code
    remote = target["id"]
    if (items.reusable_key({"code": code}) != identity or code in ("trip", "fuel")
            or owner != "line-" + numbers.digest(identity.encode())):
        return False
    row = record.get("master_queue", {}).get(queue_key(scope, "parts", owner), {})
    if (row.get("state") not in ("linked", "created") or not row.get("received_at")
            or not row.get("actor") or row.get("scope") != scope or row.get("kind") != "parts"
            or row.get("local") != owner or row.get("catalog_id") or row.get("list_id") != remote
            or row.get("line_identity") != identity or row.get("source_type") != "part"
            or row.get("origin", {}).get("kind") not in ("invoice", "supplier_po")
            or items.key(row.get("source", {}).get("name")) != code
            or items.key(row.get("name")) != target["full_key"]
            or row.get("entity", "") + "Ret" != target["entity"]
            or directory.is_auto_link_suppressed(db, scope, "parts", owner)):
        return False
    charges = db.execute("""SELECT identity,actor FROM desktop_charge_matches
        WHERE company=? AND remote=? LIMIT 2""", (scope, remote)).fetchall()
    if len(charges) != 1 or tuple(charges[0]) != (identity, row["actor"]):
        return False
    changed = db.execute("""UPDATE OR IGNORE links SET local=?,actor='automatic-exact',approved=?
        WHERE company=? AND kind='parts' AND local=? AND remote=? AND actor=?""",
        (local, directory.now(), scope, owner, remote, row["actor"]))
    return changed.rowcount == 1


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
    if queue and queue["state"] in ("linked", "created"):
        return "review", "The previously confirmed Doorks link has been removed. Review the existing record."
    if queue and queue["state"] not in ("blocked", "rejected"):
        return queue["state"], queue["detail"]
    # Different source IDs (e.g. a typed line and the catalog SKU) must not
    # create two Desktop records before the connector has returned a ListID.
    wanted = items.key(name)
    if wanted and any(other.get("scope") == scope
                      and (other.get("kind") == "parts") == (kind == "parts")
                      and other.get("state") in ("queued", "issued", "uncertain")
                      and wanted in {items.key(other.get("name")), items.key(other.get("source", {}).get("name"))}
                      for other in record.get("master_queue", {}).values()):
        return "review", "This name is already waiting for QuickBooks. Review the existing request."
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


def account_defaults(record):
    """Offer proven accounts for the same company and item type. Desktop revalidates on every Add."""
    scope = directory.company_scope(record)
    choices = {}
    for row in record.get("master_queue", {}).values():
        if (row["scope"] != scope or row["kind"] != "parts" or row["state"] != "created"
                or not row.get("list_id") or not row.get("account_ids") or not row.get("accounts")):
            continue
        choices.setdefault(row["entity"], set()).add(tuple(sorted(row["accounts"].items())))
    defaults = {kind: dict(next(iter(options))) for kind, options in choices.items() if len(options) == 1}
    examples = items.status(record).get("account_examples", [])
    if "ItemNonInventory" not in choices and len(examples) == 1 and examples[0]["count"] >= 2:
        defaults["ItemNonInventory"] = {role:examples[0][role] for role in ("income","expense")}
    rule = record.get("master_policies", {}).get(queue_key(scope, "policy", "parts"), {})
    if rule.get("enabled"):
        entity = "ItemInventory" if rule["inventory"] else "ItemNonInventory"
        defaults[entity] = dict(income=rule["income_account"], expense=rule["expense_account"])
        if rule["inventory"]:
            defaults[entity]["asset"] = rule["asset_account"]
        defaults.setdefault("ItemService", dict(income=rule["income_account"]))
    return defaults


def browse(request, kind, term, history_only=False):
    with directory.profile(request, require_catalog=False) as (_, record), directory.connection(
        request
    ) as db:
        scope = directory.company_scope(record)
        matches = []
        rows = []
        if not history_only:
            rows = sources(request, kind)
            directory.auto_link_exact(request, db, record, kind, rows)
            if kind == "parts":
                rows = quoted_parts(request) + rows
        for row in rows:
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
            dict(name=r["name"], kind=r["kind"], state=r["state"], detail=r["detail"],
                 local=r.get("catalog_id") or r["local"], queue_local=r["local"],
                 list_id=r.get("list_id", ""), queued_at=r.get("queued_at", ""),
                 issued_at=r.get("issued_at", ""), received_at=r.get("received_at", ""))
            for r in reversed(list(record.get("master_queue", {}).values()))
            if r["scope"] == scope
        ]
        recent.sort(key=lambda r: (r["state"] in ("queued", "issued"),
                                     r["received_at"] or r["issued_at"] or r["queued_at"]), reverse=True)
        if kind == "parts":
            automatic = dict(db.execute("""SELECT remote,local FROM links WHERE company=?
                AND kind='parts' AND actor='automatic-exact'""", (scope,)))
            for entry in recent[:40]:
                if (entry["kind"] == "parts" and entry["local"].startswith("line-")
                        and entry["list_id"] in automatic and entry["state"] in ("created", "linked")):
                    entry.update(local=automatic[entry["list_id"]], detail="Confirmed and linked to the Doorks catalog.")
            if matches:
                shown = {m["id"] for m in matches}
                stale = directory.stale_auto_parts(request, db, record,
                    {remote for remote, local in automatic.items() if local in shown})
                review = {automatic[remote] for remote in stale}
                for match in matches:
                    if match["id"] in review:
                        match.update(status="review", detail="The exact part match changed. Verify the QuickBooks item.")
        rule = record.get("master_policies", {}).get(
            queue_key(scope, "policy", kind), {"enabled": False, "revision": ""}
        )
        return dict(items=matches, scope=scope, recent=recent[:40], policy=policy_view(rule),
                    account_defaults=account_defaults(record) if kind == "parts" else {},
                    account_examples=items.status(record).get("account_examples", []) if kind == "parts" else [])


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
            directory.auto_link_exact(request, db, record, kind, active)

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
                    queued_at=directory.now(),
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
                    if status == "linked":
                        entry.update(state="linked", detail=detail,
                                     list_id=directory.link_row(db, scope, kind, local), received_at=directory.now())
                    elif status != "available":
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
        queued_at=directory.now(),
        detail="Saved in Doorks. Waiting for Web Connector to verify the name and accounts.",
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


def current_source(request, record, row):
    if row.get("origin"):
        line = posting.master_line(request, record, row["origin"])
        current = line_fields(line, row["origin"]["kind"], row["source_type"])
        with directory.connection(request) as db:
            if db.execute("SELECT 1 FROM desktop_charge_matches WHERE company=? AND identity=?",
                          (row["scope"], row["line_identity"])).fetchone():
                raise ValueError("The office already linked this line. Review the saved match.")
    else:
        current = source(request, row["kind"], row["local"])
    with directory.connection(request) as db:
        if directory.link_row(db, row["scope"], row["kind"], row["local"]):
            raise ValueError("The office already linked this record. Review the saved match.")
    if current != row["source"]:
        raise ValueError("The Doorks record changed. Review it again.")
    return current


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
                tags = ["ListID", "Name", "IsActive"]
                if typ in ("Customer", "Item"):
                    tags.append("FullName")
                if typ == "Customer":
                    tags.extend(["ParentRef", "Sublevel", "Email", "Phone", "BillAddress"])
                elif typ == "Vendor":
                    tags.extend(["Email", "Phone", "VendorAddress"])
                for tag in tags:
                    put(query, "IncludeRetElement", tag)
        session["stage"] = "master_check_requested"
    else:
        try:
            current = current_source(request, record, row)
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
            issued_at=directory.now(),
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


def po_catalog_target(request, db, row, lid):
    """Persist a confirmed freeform PO item privately, without changing any saved prices."""
    from app.routers import data
    from app.services.pds_catalog_guard import catalog_lock, atomic_json

    path = data._parts_path(request)
    kind = row["source_type"]
    raw = row["source"]
    number = row["name"]
    aliases = {items.key(number), items.key(raw["name"])} - {"", "part", "service", "other", "item", "misc"}
    with catalog_lock(path):
        catalog = data._read_parts_catalog(path)
        matches = [item for item in catalog["items"] if items.key(item.get("part_number")) in aliases]
        if len(matches) > 1 or not aliases:
            return ""
        if matches:
            part = matches[0]
            local = part.get("id")
            if (not local or sum(r.get("id") == local for r in catalog["items"]) != 1
                    or part.get("catalog_archived") or part.get("active") is False
                    or any(part.get(k) for k in ("supplier_quote_id", "supplier_quote_number",
                                                 "archived_at", "deleted_at", "deactivated_at"))
                    or part.get("item_type", "part") != kind
                    or directory.is_auto_link_suppressed(db, row["scope"], "parts", local)
                    or directory.link_row(db, row["scope"], "parts", local) not in ("", lid)):
                return ""
            return local
        local = uuid4().hex
        part = dict(id=local, part_number=number, description=raw["description"] or number,
                    item_type=kind, supplier_rate=raw["cost"], price="", manufacturer="",
                    supplier="", supplier_id="", min_stock=None, store_private=True,
                    store_inquiry_only=True, price_kind="supplier", price_source_date=date.today().isoformat())
        catalog["items"].append(part)
        atomic_json(path, catalog)
        return local


def bind_desktop_id(request, db, row, lid):
    local = row["local"]
    if row.get("origin", {}).get("kind") == "supplier_po" and row.get("source_type") in ("part","service"):
        try:
            if not db.execute("SELECT 1 FROM links WHERE company=? AND kind='parts' AND remote=?",
                              (row["scope"], lid)).fetchone():
                row["catalog_id"] = po_catalog_target(request, db, row, lid)
        except (OSError, HTTPException, ValueError):
            row["catalog_id"] = ""
        local = row.get("catalog_id") or local
    existing = directory.link_row(db, row["scope"], row["kind"], local)
    if existing and existing != lid:
        raise ValueError("The Doorks link changed while Desktop was processing.")
    if row["kind"] == "customers" and db.execute(
        "SELECT 1 FROM links WHERE company=? AND kind='customers' AND remote=? AND local!=?",
        (row["scope"], lid, row["local"]),
    ).fetchone():
        raise ValueError("A different customer already uses this account. Review shared billing in Setup.")
    db.execute(
        "INSERT OR IGNORE INTO links VALUES (?,?,?,?,?,?)",
        (row["scope"], row["kind"], local, lid, row["actor"], directory.now()),
    )
    if directory.link_row(db, row["scope"], row["kind"], local) != lid:
        raise ValueError("The returned entry is linked elsewhere. Reconcile in Desktop.")
    if row["kind"] == "parts":
        if row.get("line_identity"):
            saved = db.execute("SELECT remote FROM desktop_charge_matches WHERE company=? AND identity=?",
                               (row["scope"], row["line_identity"])).fetchone()
            if saved and saved["remote"] != lid:
                raise ValueError("The line match changed. Reconcile the returned item in QuickBooks.")
            db.execute("INSERT OR IGNORE INTO desktop_charge_matches VALUES (?,?,?,?,?)",
                       (row["scope"], row["line_identity"], lid, row["actor"], directory.now()))


def save_desktop_link(request, record, row, ret):
    lid = ret.findtext("ListID")
    if (
        not lid
        or len(lid) > 64 or items.key(ret.findtext("FullName") or ret.findtext("Name")) != items.key(row["name"])
        or ret.findtext("IsActive", "true").lower() not in ("true", "1")
    ):
        raise ValueError("Desktop returned an unexpected list identity.")
    with directory.connection(request) as db:
        bind_desktop_id(request, db, row, lid)
        if row["kind"] == "parts":
            run = items.status(record).get("run")
            actual = ret.findtext("FullName") or ret.findtext("Name")
            canon = items.key(actual)
            if run:
                db.execute("INSERT OR REPLACE INTO desktop_item_types VALUES (?,?,?)", (run, lid, ret.tag))
                db.execute(
                    "INSERT OR REPLACE INTO desktop_items VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        run,
                        lid,
                        actual,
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
                record["item_catalog"]["count"] = db.execute(
                    "SELECT COUNT(*) FROM desktop_items WHERE run=?", (run,)).fetchone()[0]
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
            record["directory"]["counts"][row["entity"]] = db.execute(
                "SELECT COUNT(*) FROM names WHERE run=? AND entity=?",
                (directory.summary(record)["run"], row["entity"])).fetchone()[0]
    row["list_id"] = lid


def existing_target(row, rs):
    """The live query includes substrings. A longer SKU alone does not occupy the requested name."""
    if len(rs) >= 15 or rs.get("iteratorRemainingCount", "0") != "0":
        raise ValueError("Desktop returned too many similar names. Check the exact QuickBooks name.")
    selected = None
    for ret in rs:
        name = ret.findtext("FullName") or ret.findtext("Name") or ""
        label = items.key(name)
        desired = items.key(row["name"])
        if (row["kind"] == "parts" and ret.tag in items.PRICED_TYPES and ret.findtext("ListID")
                and desired in label and label.rsplit(":", 1)[-1] != desired
                and directory.norm(label.rsplit(":", 1)[-1]) != directory.norm(desired)):
            continue
        if (selected is not None or ret.tag != row["entity"] + "Ret" or label != desired
                or row["kind"] not in KINDS or items.key(row["source"]["name"]) != desired
                or ret.findtext("IsActive", "true").lower() not in ("true", "1")):
            raise ValueError("A similar or inactive Desktop name exists. Review the existing record.")
        selected = ret
    return selected


def completed_link(row, state, detail):
    if "catalog_id" in row:
        detail += (" Saved in the Doorks catalog." if row["catalog_id"] else
                   " PO match saved. Review the Doorks catalog before adding a part.")
    row.update(state=state, detail=detail, received_at=directory.now())


def check_local_owner(request, row):
    if row["source"].get("quote_id") or row.get("source_type") == "quote":
        raise ValueError("Review the supplier quote before linking an existing Desktop item.")
    if not row.get("origin"):
        matches = [item for item in sources(request, row["kind"])
                   if items.key(fields(item, row["kind"])["name"]) == items.key(row["name"])]
        if (len(matches) != 1 or matches[0].get("active") is False or matches[0].get("deactivated_at")
                or matches[0].get("deleted_at") or matches[0].get("archived_at")):
            raise ValueError("Check duplicate or inactive Doorks records before linking.")


def recover_issued(request, record, run):
    """Reconcile missing receipts only against a newly completed list. Never replay an Add."""
    scope = directory.company_scope(record)
    if not run or not record.get("verified_at"):
        return
    if run == items.status(record).get("run"):
        kinds = {"parts"}
    elif run == directory.summary(record)["run"]:
        kinds = {"customers", "suppliers", "vendors"}
    else:
        return
    pending = [r for r in record.get("master_queue", {}).values()
               if r["scope"] == scope and r["kind"] in kinds and r["state"] == "issued"]
    # Suppliers and service vendors share Desktop's Vendor list. A customer
    # with the same name belongs to a different list.
    counts = Counter((KINDS[r["kind"]], items.key(r["name"])) for r in pending)
    for row in pending:
        kind = row["kind"]
        name = items.key(row["name"])
        if (not name or counts[KINDS[kind], name] != 1
                or name != items.key(row["source"]["name"]) or row["source"].get("quote_id")):
            continue
        try:
            with directory.connection(request) as db:
                if directory.is_auto_link_suppressed(db, scope, kind, row["local"]):
                    continue
                if kind == "parts":
                    hits = db.execute("""SELECT d.id,d.full_key,t.entity FROM desktop_items d
                        LEFT JOIN desktop_item_types t ON d.run=t.run AND d.id=t.id
                        WHERE d.run=? AND ? IN (d.full_key, d.leaf_key, d.part_key) LIMIT 2""", (run, name)).fetchall()
                    if len(hits) != 1 or hits[0]["full_key"] != name or hits[0]["entity"] != row["entity"]+"Ret":
                        continue
                    lid = hits[0]["id"]
                else:
                    if row["entity"] != KINDS[kind] or ":" in name:
                        continue
                    candidates = [json.loads(r[0]) for r in db.execute(
                        "SELECT data FROM names WHERE run=? AND entity=?", (run, KINDS[kind]))]
                    hits = [r for r in candidates if items.key(r["name"]) == name]
                    local = directory.source_row(request, kind, row["local"])
                    if (len(hits) != 1 or hits[0].get("active") is False
                            or directory.contacts_conflict(local, hits[0], kind)):
                        continue
                    lid = hits[0]["id"]
                    if kind in ("suppliers", "vendors") and db.execute(
                            "SELECT 1 FROM links WHERE company=? AND kind IN ('suppliers','vendors') AND remote=?",
                            (scope, lid)).fetchone():
                        continue
                current_source(request, record, row)
                check_local_owner(request, row)
                bind_desktop_id(request, db, row, lid)
            row["list_id"] = lid
            completed_link(row, "linked", "Verified and linked during the QuickBooks list refresh.")
        except (ValueError, HTTPException, sqlite3.DatabaseError, OSError):
            continue  # Preserve the uncertain status until the office can reconcile it.


def link_existing(request, record, row, ret):
    current_source(request, record, row)
    with directory.connection(request) as db:
        if directory.is_auto_link_suppressed(db, row["scope"], row["kind"], row["local"]):
            raise ValueError("This record was unlinked previously. Review the match in Doorks.")
    if row["kind"] != "parts":
        remote = directory._entry(ret, row["entity"])
        local = directory.source_row(request, row["kind"], row["local"])
        if not remote or directory.contacts_conflict(local, remote, row["kind"]):
            raise ValueError("Review the contact information on the existing Desktop record.")
    check_local_owner(request, row)
    save_desktop_link(request, record, row, ret)
    completed_link(row, "linked", "Found the exact active record in QuickBooks and linked it in Doorks.")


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
        if root.tag != "QBXML" or body is None:
            raise ValueError("Missing Desktop receipt.")
        if checking:
            if row["state"] != "queued":
                session["stage"] = "verified"
                return "100"
            expected = list(probes(row))
            if len(body) != len(expected):
                raise ValueError("Desktop did not finish checking names and accounts.")
            ids = {}
            target = None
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
                ):
                    raise ValueError("Desktop returned a different check. Review the name and accounts.")
                if role and target is not None:
                    continue  # A verified link does not create an item or assign its accounts.
                if not (success or no_match):
                    if role:
                        raise ValueError(f"Verify the active {role} account number or exact full name.")
                    raise ValueError("Desktop could not verify the list. Review the name and accounts.")
                if not role:
                    match = existing_target(row, rs)
                    if match is not None:
                        if target is not None:
                            raise ValueError("Multiple matching Desktop names require review.")
                        target = match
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
                        or acc.findtext("IsActive", "true").lower() not in ("true", "1")
                        or (not name.isdigit() and (acc.findtext("FullName") or acc.findtext("Name") or "").casefold() != name.casefold())
                        or not acc.findtext("ListID")
                    ):
                        raise ValueError(f"Verify the active {role} account number or exact full name.")
                    ids[role] = acc.findtext("ListID")
            if target is not None:
                try:
                    link_existing(request, record, row, target)
                except HTTPException as exc:
                    raise ValueError(str(exc.detail)) from exc
                session["stage"] = "verified"
                return "100"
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
                    state="rejected", received_at=directory.now(),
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
            # Apply the same receipt checks on individual and batch invoice reads.
            from app.services.pds_native_receivables import applied_payments
            subtotal = ret.findtext("Subtotal")
            payments = []
            if subtotal:
                total = Decimal(money(subtotal)) + Decimal(money(ret.findtext("SalesTaxTotal") or "0"))
                payments = applied_payments(ret, total, Decimal(amount))
            from app.services.pds_paid_invoices import settled_amount
            row.update(balance=amount, payments=payments, as_of=directory.now(), error="",
                       settled_amount=settled_amount(ret, amount, payments))
            from app.services.pds_materials_deposit import apply_payment
            apply_payment(request, record, row)
        else:
            save_desktop_link(request, record, row, ret)
            completed_link(row, "created", "Created in QuickBooks and linked in Doorks.")
    except (ValueError, TypeError, InvalidOperation, ET.ParseError, sqlite3.DatabaseError) as exc:
        if balance:
            row.update(error=str(exc), balance=None, payments=[])
        elif checking:
            row.update(state="blocked", detail=str(exc), received_at=directory.now())
        elif row["state"] != "rejected":
            row.update(state="issued", detail="Result requires reconciliation in QuickBooks. " + str(exc))
    session["stage"] = "verified"
    return "100"
