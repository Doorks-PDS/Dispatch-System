"""Trust a specific authenticated forwarding mailbox for SDC evidence only.

Sender approval never confers access to a workspace or authority to settle a
bill. A message must independently pass provider authentication and the
usual transaction, duplicate, and company checks.
"""

from contextlib import closing
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import sqlite3
import time
from types import SimpleNamespace

from fastapi import HTTPException

from app.services import (
    meta_ad_receipts as ads,
    pds_inquiry_reading as mail,
    sdc_atlas_delivery as delivery,
)
from app.services import sdc_mail_intake as inbox, sdc_spending


def _address(sender):
    if not isinstance(sender, str) or not sender or any(c in sender for c in "\r\n;"):
        return ""
    name, raw = mail.mailbox(sender)
    address = delivery.mailbox(raw.casefold())
    if not address or mail.addresses(sender) != {address} or ("@" in name and name.casefold() != address):
        return ""
    return address


def _base(app, address):
    configured, admins = ads._forward_identity(app)
    return bool(address and (address == configured or address in admins))


def _configured(address):
    return address and address in {
        delivery.mailbox(s.strip().casefold())
        for s in os.getenv("SDC_ATLAS_RECEIPT_FORWARDERS", "").split(",")
    }


def _last(db, address):
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='forwarding_permissions'"
    ).fetchone():
        return None
    row = db.execute(
        "SELECT allowed FROM forwarding_permissions WHERE sender=? ORDER BY rowid DESC LIMIT 1", (address,)
    ).fetchone()
    return bool(row[0]) if row else None


def _allowed(db, address):
    last = _last(db, address)
    return last if last is not None else bool(_configured(address))


def trusted(app, sender):
    address = _address(sender)
    if not app or not address:
        return False
    if _base(app, address):
        return True
    try:
        folder = getattr(app.state, "data_dir", None)
        if not folder:
            return False
        path = Path(folder) / "business_workspaces/sdc/atlas_inbox.sqlite"
        if not path.exists():
            return bool(_configured(address))
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
            return _allowed(db, address)
    except (OSError, sqlite3.Error, ValueError):
        return False


def option(req, db, ident):
    """Only offer trust from a real, authenticated, transaction-specific receipt."""
    row = db.execute(ads._SELECT + "t.id=?", (ident,)).fetchone()
    if not row or not ads._SOURCE.fullmatch(row["source"] or ""):
        return {}
    prior = json.loads(row["fields"])
    address = _address(row["sender"])
    if not address or _base(req.app, address) or ads.is_sender(address):
        return {}
    forward, original, _ = mail.forward(row["subject"], row["body"], row["sender"])
    if not original or not ads.is_sender(forward.get("original_sender")):
        return {}
    if not (prior.get("direct_delivery") is True or prior.get("meta_forward_verified") is True):
        return {}
    if _allowed(db, address):
        return {"trusted_forwarder": address}
    if ads._protected(row, prior) or row["warnings"] != "[]" or row["clipped"] or row["attachments"]:
        return {}
    if prior.get("auto_reason") and prior["auto_reason"] not in ads.RETRY_REASONS:
        return {}
    facts = ads.read(row["subject"], row["body"], row["sender"])
    if (
        not facts
        or not facts.get("meta_transaction")
        or facts.get("auto_reason")
        or ads.missing_fields(facts)
    ):
        return {}
    if not (
        (row["kind"] == "Inquiry" and row["version"] == 2 and prior.get("auto_intake") == "checked")
        or (
            row["kind"] == "Expense receipt"
            and row["version"] == 1
            and prior.get("meta_forward_verified") is True
        )
    ):
        return {}
    from app.services.sdc_finance_evidence import wrong_company

    return {} if wrong_company(row["subject"] + "\n" + row["body"]) else {"trust_forwarder": address}


def decide(req, ident, payload, allow):
    sdc_spending.guard(req)
    actor = req.state.auth_user.get("id")
    if not actor:
        raise HTTPException(403, "Sign in as an SDC office administrator.")
    with inbox.database(req) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT version FROM tickets WHERE id=?", (ident,)).fetchone()
        expected = "trust_forwarder" if allow else "trusted_forwarder"
        if (
            not row
            or row[0] != payload.version
            or not payload.sender
            or option(req, db, ident).get(expected) != payload.sender
        ):
            raise HTTPException(
                409, "The receipt or forwarding approval changed. Reopen the original in Atlas Center."
            )
        db.execute("""CREATE TABLE IF NOT EXISTS forwarding_permissions (
                    sender TEXT NOT NULL, allowed INTEGER NOT NULL, actor TEXT NOT NULL,
                    source_ticket TEXT NOT NULL, approved_at TEXT NOT NULL)""")
        db.execute(
            "INSERT INTO forwarding_permissions VALUES (?,?,?,?,?)",
            (payload.sender, int(allow), actor, ident, datetime.now(timezone.utc).isoformat()),
        )
    if allow:
        from app.services import mail_finance

        mail_finance.process(req, "sdc", None, recover_meta=True)


def _eligible(row):
    if not row or not ads._SOURCE.fullmatch(row["source"] or ""):
        return False
    prior = json.loads(row["fields"])
    return (
        row["kind"] == "Expense receipt"
        and row["version"] == 1
        and not ads._protected(row, prior)
        and prior.get("meta_ad_receipt")
        and prior.get("auto_reason") in ads.RETRY_REASONS
        and not any(
            prior.get(k) for k in ("meta_forward_verified", "direct_delivery", "auto_intake", "meta_retry")
        )
        and not row["clipped"]
        and not row["attachments"]
        and row["warnings"] == "[]"
    )


def _verified(row, email):
    """Re-check only an existing Atlas webhook receipt, against the exact provider copy."""
    from app.routers.pds_moses_center import PlainHTML

    auth = email.get("authentication")
    if not isinstance(auth, dict) or auth.get("dmarc") != "pass" or email.get("attachments"):
        return False
    if email.get("id", row["source"]) != row["source"] or email.get("subject") != row["subject"]:
        return False
    if not _address(row["sender"]) or _address(email.get("from")) != _address(row["sender"]):
        return False
    if email.get("received_for") and inbox.receiving_address() not in mail.addresses(email["received_for"]):
        return False
    raw = email.get("text") or ""
    if not raw.strip():
        parser = PlainHTML()
        parser.feed(email.get("html") or "")
        parser.close()
        raw = "".join(parser.parts).strip()
    if raw != row["body"]:
        return False
    from app.services.sdc_finance_evidence import readable_body

    if email.get("html"):
        parser = PlainHTML()
        parser.feed(email["html"])
        parser.close()
        warnings = []
        if (
            readable_body(row["subject"], raw, "".join(parser.parts).strip(), row["sender"], warnings)
            != raw
            or warnings
        ):
            return False
    return True


def verify_previous(app):
    """Recover missing verification metadata only for untouched Atlas receipts.

    Use the same provider ID as the original webhook. Recheck all local fields
    after network I/O, without holding an inbox lock during the provider read.
    """
    from app.routers.pds_moses_center import provider

    req = SimpleNamespace(app=app, state=SimpleNamespace())
    with inbox.database(req) as db:
        rows = list(
            db.execute(
                ads._SELECT
                + "t.state='Review' AND t.version=1 AND t.kind='Expense receipt' AND "
                + ads._CANDIDATE
                + " ORDER BY t.rowid DESC LIMIT 30"
            )
        )
    counts = dict(eligible=0, verified=0, unverified=0, unavailable=0)
    for row in rows:
        if not _eligible(row) or not _address(row["sender"]):
            continue
        forward, original, _ = mail.forward(row["subject"], row["body"], row["sender"])
        if not original or not ads.is_sender(forward.get("original_sender")):
            continue
        facts = ads.read(row["subject"], row["body"], row["sender"])
        if (
            not facts
            or not facts.get("meta_transaction")
            or facts.get("auto_reason")
            or ads.missing_fields(facts)
        ):
            continue
        if counts["eligible"] >= 5:
            break
        counts["eligible"] += 1
        try:
            # Keep provider reads out of the main startup health check burst.
            # Authentication is independent of sender approval. retry_sources
            # checks current permission again before any expense can be filed.
            if os.getenv("RENDER") == "true":
                time.sleep(0.8)
            try:
                email = provider(row["source"])
            except HTTPException as exc:
                if exc.status_code != 503 or os.getenv("RENDER") != "true":
                    raise
                time.sleep(2)
                email = provider(row["source"])
            if not _verified(row, email):
                counts["unverified"] += 1
                continue
        except Exception:
            counts["unavailable"] += 1
            continue
        with inbox.database(req) as db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute(ads._SELECT + "t.id=?", (row["id"],)).fetchone()
            if not _eligible(current) or dict(current) != dict(row):
                continue
            fields = json.loads(row["fields"])
            fields["meta_forward_verified"] = True
            db.execute("UPDATE tickets SET fields=? WHERE id=?", (json.dumps(fields), row["id"]))
            counts["verified"] += 1
    return counts


def reconcile(app):
    """Compare receipt links with the actual expense register, reporting only counts."""
    req = SimpleNamespace(app=app)
    current, legacy, _ = sdc_spending.read_sources(req)
    entries = sdc_spending.canonical_rows(current, legacy, {})[0]
    index = {
        k: r for r in entries for k in (r.get("id"), r.get("record_id")) if k and not r.get("conflict")
    }
    found = set()
    summary = dict(receipts_matched=0, register_mismatch=0, register_expenses=0)
    with inbox.database(req) as db:
        for row in db.execute("""SELECT fields,record_id FROM tickets WHERE kind='Expense receipt'
                    AND state IN ('Filed','Linked expense') AND json_extract(fields,'$.meta_transaction')=1
                    ORDER BY rowid DESC LIMIT 100"""):
            fields = json.loads(row["fields"])
            entry = index.get(row["record_id"])
            if (
                entry
                and ads.ad_merchant(entry.get("vendor"))
                and fields.get("reference")
                and fields["reference"].casefold() == str(entry.get("reference") or "").casefold()
                and fields.get("date")
                and fields["date"] == entry.get("date")
                and sdc_spending.money(fields.get("amount")) is not None
                and sdc_spending.money(fields.get("amount")) == sdc_spending.money(entry.get("amount"))
            ):
                found.add(entry["id"])
                summary["receipts_matched"] += 1
            else:
                summary["register_mismatch"] += 1
    summary["register_expenses"] = len(found)
    return summary


def catch_up(app):
    # Verify old missing verdicts before processing the queue. Two forwards of
    # one transaction then enter the same duplicate check together.
    log = logging.getLogger("uvicorn.error")
    if os.getenv("RESEND_API_KEY"):
        try:
            counts = verify_previous(app)
            log.info("Atlas receipt verification totals %s", json.dumps(counts))
        except Exception:
            log.warning("Atlas receipt verification unavailable")
    inbox.recover_meta_forwards(app)
    try:
        status = ads.diagnostics(app.state.data_dir, app=app)
        log.info("Atlas receipt status totals %s", json.dumps(status))
        log.info("Atlas expense reconciliation %s", json.dumps(reconcile(app)))
    except Exception:
        log.warning("Atlas expense tally unavailable")


def start(app):
    if os.getenv("RENDER") != "true":
        return
    if not (Path(app.state.data_dir) / "business_workspaces/sdc/atlas_inbox.sqlite").is_file():
        return
    from threading import Thread

    Thread(target=catch_up, args=(app,), name="atlas-receipt-verification", daemon=True).start()
