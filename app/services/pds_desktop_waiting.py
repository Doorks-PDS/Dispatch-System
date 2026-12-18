"""Continue a newly finalized PDS handoff after its missing Desktop links arrive.

This is not a scan of historical prepared, sent or approved documents. An office
administrator's exact authorization is captured on first finalization only and
can be withdrawn before it becomes a normal, cancellable posting request.
"""
from datetime import datetime, timezone, timedelta
import logging
from uuid import uuid4

from fastapi import HTTPException
from app.services import pds_desktop_directory as directory
from app.services import pds_desktop_items as items


class NeedsMatch(HTTPException):
    """The source passed validation, but a current mapping is missing."""
    def __init__(self, detail):
        super().__init__(409, detail)


def selection_ids(db, record, ledger, kind, source, check, values, previous):
    """Preserve verified choices across list refreshes and manual linking."""
    from app.services import pds_desktop_posting as posting
    pins = {}
    local = check["document_refs"]["local_customer"] if kind == "invoice" else source.get("supplier_id")
    if local:
        pins["local"] = local
    if check.get("party"):
        pins["party"] = check["party"]
        if kind == "invoice":
            learned, expected = posting.learned_settings(db, record, ledger, kind, check, values)
            pins.update(expected)
            if learned.get("tax_item_id"):
                pins["tax_item"] = learned["tax_item_id"]
    for i, line in enumerate(values["lines"]):
        if line.get("ambiguous") or line.get("master_status") in ("review", "uncertain"):
            raise HTTPException(409, f"Line {i+1} · Review the QuickBooks item before queueing.")
        if posting.verified_match(line) and line["match"].get("id"):
            pins[str(i)] = line["match"]["id"]
    if previous and any(pins.get(k) != v for k, v in previous.items()):
        raise HTTPException(409, "A previously resolved match changed. Review the document.")
    return pins


def record_failure(request, path, record, kind, number, automatic, exc):
    from app.services import pds_qbwc as desktop
    key = kind + ":" + number
    if (not automatic or automatic.get("trigger") not in ("accepted_email", "ordered")
            or not automatic.get("source_hash") or not automatic.get("version")
            or kind == "invoice" and not automatic.get("pdf_hash")
            or not getattr(exc, "pins", None)
            or key in record.get("awaiting_matches", {})):
        return
    row = dict(id=uuid4().hex, kind=kind, number=number,
               actor=request.state.auth_user["id"], intent=automatic,
               pins=exc.pins, reason=exc.detail, approved=directory.now())
    record.setdefault("awaiting_matches", {})[key] = row
    desktop._store(path, record)
    exc.detail += " Doorks will recheck on Web Connector after matching. You can stop this in QuickBooks Hub."


def summary(record, scope, posted):
    return {k: dict(id=p["id"], reason=p["reason"])
            for k, p in record.get("awaiting_matches", {}).items()
            if k not in posted and p["intent"]["company_scope"] == scope and not p.get("stopped")}


def stop(request, kind, number, approval):
    from app.services import pds_qbwc as desktop
    from app.services import pds_desktop_posting as posting, pds_quickbooks_bridge as qb
    key = kind + ":" + number
    with directory.profile(request, require_catalog=False) as (path, record):
        matches = record.get("awaiting_matches", {})
        row = matches.get(key)
        if (not row or row.get("stopped") or row["id"] != approval or row["intent"]["company_scope"] != directory.company_scope(record)
                or key in qb._load(posting.journal(request))["items"]):
            raise HTTPException(409, "Refresh QuickBooks Activity. This handoff changed or already queued.")
        # Keep a tombstone so a delayed copy of the original action cannot re-arm it.
        row.update(stopped=directory.now(), stopped_by=request.state.auth_user["id"])
        desktop._store(path, record)
    return {"state": "stopped"}


def recheck(request, record, session):
    """Run only under the authenticated, verified company lock. Never issue an Add here."""
    from app.services import pds_desktop_posting as posting
    waiting = record.get("awaiting_matches")
    if not waiting or not directory.summary(record)["run"] or not items.status(record).get("run"):
        return
    scope = directory.company_scope(record)
    # A session may load lists, verify new items and post other documents.
    # Recheck after new evidence, not after each page or network retry.
    run = [directory.summary(record)["run"], items.status(record)["run"], session.get("resolved_master", "")]
    if session.get("rechecked_matches") == run:
        return
    session["rechecked_matches"] = run
    store = getattr(request.app.state, "users_store", None)
    for key, row in list(waiting.items()):
        intent = row["intent"]
        if row.get("stopped"):
            continue
        if scope != intent["company_scope"]:
            waiting.pop(key)
            continue
        try:
            actor = store and store.get_by_id(row["actor"])
            if (not actor or actor.get("id") != row["actor"] or actor.get("role") != "office_admin"
                    or not actor.get("active", True)
                    or datetime.now(timezone.utc) - datetime.fromisoformat(row["approved"]) > timedelta(days=30)):
                waiting.pop(key)
                continue
            posting.enqueue_locked(request, record, row["kind"], row["number"], None,
                                   row["actor"], automatic=intent, approved_pins=row["pins"])
        except NeedsMatch as exc:
            row["reason"] = exc.detail
            row["pins"].update(exc.pins)
            continue
        except HTTPException:
            # Any changed source, old posting, failed precondition or cancelled
            # request must go back through the ordinary office review path.
            pass
        except Exception:
            # A local inconsistency must not abort independent connector work.
            logging.getLogger(__name__).exception("Deferred Desktop handoff needs review")
        waiting.pop(key)
