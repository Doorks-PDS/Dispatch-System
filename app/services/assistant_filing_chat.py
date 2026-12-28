"""Read the current customer PO queue or SDC receipt evidence without filing or sending."""

from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
import json
import re
import sqlite3
from zoneinfo import ZoneInfo

from fastapi import HTTPException

from app.services import office_conversation, pds_center_access, sdc_spending


PO = r"(?:p\.?\s?o\.?s?|purchase orders?)"
PO_REQUEST = re.compile(
    rf"\b(?:(?:revised|updated|corrected|replacement|amended|new) (?:customer |client )?{PO}|"
    rf"(?:customers?|clients?) (?:sent|replied|emailed|returned).{{0,40}}{PO}|"
    rf"(?:did they|did the customer|has the customer) (?:send|sent|reply|replied|email|respond).{{0,24}}{PO}|"
    rf"{PO} (?:number )?(?:change requests?|changes|updates?|revisions?|replies|responses?|corrections)|"
    rf"{PO}.{{0,24}}(?:came (?:back|in)|emailed back|sent back|received|replied)|"
    rf"(?:respond|repl(?:y|ied)|sent back|send back|received?|get|got) .{{0,28}}{PO}\b.{{0,24}}invoices?)\b"
)
REUPLOAD = re.compile(r"\bre[ -]?upload(?:ed|ing|s)?\b")
META = re.compile(r"\b(?:meta|facebook|instagram|fb)\b")
FINANCE = re.compile(r"\b(?:bills?|invoices?|expenses?|receipts?|payments?|charges?|transactions?|billing)\b")
SOURCE = re.compile(r"\b(?:forward(?:ed|ing)?|inbox|e-?mail(?:ed|s)?|atlas cent(?:er|re))\b")
STATUS = re.compile(
    r"\b(?:filed?|posted?|saved?|added?|recorded?|uploaded?|processed?|processing|stuck|missing|"
    r"waiting|pending|auto[ -]?filed|automatically|failed|duplicates?|held|unfiled|received)\b"
)
DETAIL = re.compile(
    r"(?:why(?: not| is (?:it|that|this) (?:stuck|pending|held|in review)| didn\x27t (?:you|it) (?:post|file)(?: it)?)?"
    r"|what(?:'s| is) (?:missing|wrong|holding (?:this|it) up)|where did (?:it|that) go|"
    r"did (?:it|that) (?:post|file|get filed|go through)|what happened to (?:it|that one)|"
    r"open (?:it|that one)|show (?:me )?(?:its |the )?(?:source|original|reason))"
)
PACIFIC = ZoneInfo("America/Los_Angeles")


def _text(raw, size=90):
    return " ".join(str(raw or "").split())[:size]


def _answer(workspace, answer, links=(), **extra):
    return dict(workspace=workspace, answer=answer, read_only=True, navigation=list(links), matches=[], **extra)


def handle(request, payload, workspace):
    if (
        workspace not in {"sdc", "pds"}
        or not getattr(request.app.state, "data_dir", None)
        or getattr(payload.task_context, "attachment_id", "")
        or len(payload.message) > 400
    ):
        return
    text = " ".join(payload.message.casefold().replace("’", "'").split()).strip(" .!?")
    if re.search(
        r"\b(?:search the web|look online|public web|web search|teach (?:atlas|moses)|lesson|training)\b", text
    ):
        return
    if workspace == "pds":
        return _moses(request, payload, text)
    if not getattr(payload.job_context, "job_id", "") and not payload.task_context:
        return _atlas(request, payload, text)


def _moses(request, payload, text):
    if re.search(r"\b(?:vendor|supplier|atlas|sdc|shipment|tracking|parts order|delivery date)\b", text):
        return
    previous = payload.history[-1] if payload.history else {}
    follow = (
        previous.get("role") == "assistant"
        and previous.get("content", "").startswith("Customer PO replies")
        and re.fullmatch(
            r"(?:what about |which |show (?:me )?)?(?:(?:the )?(?:unmatched|ready|blocked|pending) ones|"
            r"js\d{5,}|(?:job )?#?\d{4}-\d+|(?:only )?those ready for re[ -]?upload|"
            r"ones (?:are |still |still need )?(?:blocked|unmatched|pending|review|re[ -]?upload))",
            text,
        )
    )
    po_query = PO_REQUEST.search(text)
    if not (
        follow or po_query or REUPLOAD.search(text) and re.search(r"\b(?:invoices?|pos?|js\d{5,})\b", text)
    ):
        return
    if not follow and not re.search(
        r"\b(?:how|what|where|when|which|who|show|check|list|pull|review|any|open|see|look|"
        r"find|did|has|have|are|is|were|was|got|came|replies|ready|unmatched|status|waiting|pending)\b",
        text,
    ):
        return
    if not pds_center_access.unlocked(request):
        return _answer("pds", "Customer PO replies require PDS office administrator access.")
    from app.services.pds_po_review_queue import reviews

    board = dict(target="billing_board", kind="invoice", drafts=True, label="Review PO replies on Draft Board")
    try:
        rows = reviews(request)
    except HTTPException as exc:
        if exc.status_code != 503:
            raise
        return _answer(
            "pds",
            "I couldn’t verify the PO replies. Check the original email and saved invoice first.",
            [board],
        )
    job_id = getattr(payload.job_context, "job_id", "") or getattr(payload.task_context, "job_id", "")
    invoice = re.search(r"\bjs\d{5,}\b", text)
    job = re.search(r"\b\d{4}-\d+\b", text)
    if invoice:
        rows = [r for r in rows if str(r.get("number") or "").casefold() == invoice[0]]
    if job:
        rows = [r for r in rows if r.get("job_number") == job[0]]
    if job_id:
        rows = [r for r in rows if r.get("job_id") == job_id]
    if "unmatched" in text:
        rows = [r for r in rows if r["status"] == "unmatched"]
    elif "blocked" in text:
        rows = [r for r in rows if r.get("blocked")]
    elif REUPLOAD.search(text) and (not po_query or "ready" in text) or follow and "ready" in text:
        rows = [r for r in rows if r["status"] == "reupload" and not r.get("blocked")]
    elif follow and ("pending" in text or "review" in text):
        rows = [r for r in rows if r["status"] == "review" and not r.get("blocked")]
    title = "Customer PO replies"
    if not rows:
        return _answer(
            "pds",
            title + " · No matches in the current review queue. Check the original email in Moses Center.",
            [board],
        )
    totals = [
        sum(r["status"] == value and not r.get("blocked") for r in rows)
        for value in ("review", "reupload", "unmatched")
    ]
    summary = f"{title} · {totals[0]} to review · {totals[1]} to reupload · {totals[2]} unmatched"
    if len(rows) > sum(totals):
        summary += f" · {len(rows) - sum(totals)} blocked"
    lines = [summary]
    links = [board]
    for row in rows[:5]:
        if row.get("blocked"):
            lines.append("Blocked · " + _text(row.get("number")) + " · " + _text(row["blocked"], 180))
            continue
        if row["status"] == "unmatched":
            lines.append(
                "Unmatched · " + (_text(row.get("warning")) or "Verify the customer, job and invoice.")
            )
            continue
        info = [_text(row.get(k)) for k in ("customer", "job_number", "number")]
        if row.get("current_po") and row["status"] == "review":
            info.append("Current PO " + _text(row["current_po"]))
        po = _text(row.get("po_number"))
        if po:
            info.append(("Updated PO " if row["status"] == "reupload" else "Proposed PO ") + po)
        info.append(
            _text(row.get("warning"), 230)
            or ("Reupload invoice" if row["status"] == "reupload" else "Review PO")
        )
        lines.append(" · ".join(filter(None, info)))
        if row.get("job_id"):
            links.append(dict(target="job", job_id=row["job_id"], label="Open job " + _text(row["job_number"])))
    if len(rows) > 5:
        lines.append(f"Open the Draft Board for {len(rows) - 5} more.")
    lines.append(
        "Use Customer PO replies on the Draft Board to verify the change. Finish the upload in the customer portal."
    )
    return _answer("pds", "\n".join(lines), links)


def _read_tickets(request):
    """Listing an inbox can retry filing. This query never runs a retry or opens an attachment."""
    from app.services import meta_ad_receipts as ads

    path = Path(request.app.state.data_dir) / "business_workspaces/sdc/atlas_inbox.sqlite"
    if not path.is_file():
        raise FileNotFoundError("Atlas inbox unavailable")
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        rows = db.execute("""SELECT t.id,t.kind,t.state,t.received,t.record_id,t.fields,t.version,
            (t.sender <> t.original_sender OR t.subject LIKE 'FW:%' OR t.subject LIKE 'FWD:%') AS forwarded,
            COALESCE(f.folder,'') AS folder
            FROM tickets t LEFT JOIN inbox_folders f ON t.id=f.ticket
            WHERE COALESCE(f.folder,'') != 'Trash' AND t.state != 'Trash'
            ORDER BY t.received DESC,t.rowid DESC LIMIT 1001""").fetchall()
        checks = {}
        suggestions = ads.suggestions(db, checks=checks)
    items = []
    for row in rows[:1000]:
        key = row["id"]
        fields = json.loads(row["fields"])
        if not isinstance(fields, dict):
            raise ValueError("Invalid receipt details")
        if fields.get("reply_example") or fields.get("mail_signal") or fields.get("customer_request"):
            continue
        meta = bool(
            fields.get("meta_ad_receipt")
            or ads.ad_merchant(fields.get("vendor"))
            or key in suggestions
            or key in checks
        )
        if not meta and row["kind"] not in {"Supplier bill", "Expense receipt"}:
            continue
        detail = dict(row)
        detail.update(fields={**fields, **suggestions.get(key, {})}, meta=meta, check=checks.get(key))
        items.append(detail)
    return items, len(rows) > 1000


def _status(request, row, accounts):
    """Recheck the record ID instead of treating a message in History as a posted charge."""
    from app.routers import accounting_ledger as ledger

    fields = row["fields"]
    filing = fields.get("auto_filing") or {}
    if row["state"] in {"Filed", "Linked expense"}:
        collection = filing.get("collection") or ("bills" if row["kind"] == "Supplier bill" else "expenses")
        if collection not in {"expenses", "bills", "payments"}:
            return "review", "Check the accounting record."
        if collection not in accounts:
            if collection == "expenses":
                records = sdc_spending.overview(request, period="all")["items"]
            else:
                # ledger.path creates the directory, which a status check must not do.
                path = Path(request.app.state.data_dir) / "accounting_ledger/sdc" / (collection + ".json")
                with ledger.LOCK:
                    records = sdc_spending.read_json(path, [], "Accounting ledger")
            if not isinstance(records, list) or any(not isinstance(r, dict) for r in records):
                raise ValueError("Invalid accounting ledger")
            accounts[collection] = {
                v: r
                for r in records
                for v in (r.get("record_id"), r.get("id"))
                if v and not r.get("deleted_at") and r.get("status") != "Voided"
            }
        current = accounts[collection].get(row["record_id"])
        if (
            not current
            or current.get("conflict")
            or (filing.get("record") and filing["record"] != row["record_id"])
        ):
            return "review", "The linked accounting record needs verification."
        amount = sdc_spending.money(current.get("amount"))
        if amount is None or amount != sdc_spending.money(fields.get("amount")):
            return "review", "Verify the amount against the linked record."
        label = {"expenses": "Expenses", "payments": "Payments", "bills": "Supplier bills"}[collection]
        if row["state"] == "Linked expense" or filing.get("created") is False:
            return "linked", f"Linked to existing {label} record. No new entry."
        return "filed", f"Filed in {label}."
    if row["state"] == "Supporting copy":
        return "other", "Supporting copy. Check the primary email."
    if row["state"] not in {"Review", "Flagged"} or row["folder"] == "Reviewed":
        return "other", "Reviewed message. No filing confirmed."
    if fields.get("auto_intake") in {"pending", "waiting"}:
        return "pending", "Processing. No filing confirmed yet."
    reason = fields.get("auto_reason") or row["check"]
    return "review", _text(
        reason, 210
    ) or "Check the original, payment evidence and transaction or bill number."


def _atlas(request, payload, text):
    if re.search(r"\b(?:moses|pds|priority doors?|trash|statement|sales|campaign performance|revenue)\b", text):
        return
    prior = getattr(request.state, "atlas_mail_context", {}) if payload.saved_thread else {}
    last = prior.get("filing_query") if not prior.get("paused") else None
    pick = office_conversation.PICK.fullmatch(text) if last else None
    choice = (pick and not pick[2]) or (last and DETAIL.fullmatch(text))
    narrow = last and re.fullmatch(
        r"(?:(?:which|what|show me|just|only|how about|what about) )?(?:the )?(?:ones (?:that |are |were )?)?"
        r"(?:still )?(?:need (?:my )?(?:review|attention)|need me|pending|stuck|filed|posted|duplicates?|unfiled|other receipts|bills)(?: ones)?",
        text,
    )
    meta = bool(META.search(text))
    if not (choice or narrow):
        if not FINANCE.search(text) or not (meta or SOURCE.search(text)):
            return
        if not meta and not (STATUS.search(text) or "forwarded" in text):
            return
        if re.search(
            r"\b(?:where (?:do|should|can) (?:i|we) forward|forwarding address|where to forward|"
            r"how (?:do|can) (?:i|we) forward|send .{0,20} (?:to|for) |pay this|approve|delete|void)\b",
            text,
        ) or not re.search(
            r"\b(?:did|does|do|where|why|what|which|check|show|list|find|status|open|read|"
            r"review|file|process|are|were|has|have|any|missing|stuck|got|received|uploaded|pull|forwarded)\b",
            text,
        ):
            return
    sdc_spending.guard(request)
    query = (
        dict(last)
        if choice or narrow
        else dict(meta=meta, kind="", vendor="", period="", forwarded="forwarded" in text)
    )
    if not choice:
        if narrow and ("other receipts" in text or "bills" in text):
            query.update(meta=False, kind="", vendor="", other="other receipts" in text)
        if not query["meta"] and not ("bill" in text and "receipt" in text):
            if re.search(r"\b(?:bills?|invoices?)\b", text):
                query["kind"] = "Supplier bill"
            elif re.search(r"\b(?:receipts?|expenses?)\b", text):
                query["kind"] = "Expense receipt"
        period = re.search(r"\b(today|yesterday|this week|this month)\b", text)
        if period:
            query["period"] = period[1]
        vendor = re.search(
            r"\bfrom (?!my |the |our |today|yesterday|this )(.{2,50}?)(?: today| yesterday| this week| this month)?$",
            text,
        )
        if vendor and not query["meta"]:
            query["vendor"] = vendor[1]
    try:
        rows, truncated = _read_tickets(request)
        rows = [
            r
            for r in rows
            if (not query["meta"] or r["meta"])
            and (not query.get("other") or not r["meta"])
            and (not query.get("forwarded") or r["forwarded"] or r["fields"].get("atlas_forward"))
            and (not query["kind"] or r["kind"] == query["kind"])
            and (not query["vendor"] or query["vendor"] in str(r["fields"].get("vendor") or "").casefold())
        ]
        if query["period"]:
            today = datetime.now(PACIFIC).date()
            start = {
                "today": today,
                "yesterday": today - timedelta(days=1),
                "this week": today - timedelta(days=today.weekday()),
                "this month": today.replace(day=1),
            }[query["period"]]
            end = start if query["period"] == "yesterday" else today
            rows = [
                r
                for r in rows
                if start <= datetime.fromisoformat(r["received"]).astimezone(PACIFIC).date() <= end
            ]
        if choice:
            options = prior["options"]
            index = (
                office_conversation.selection(pick[1], prior.get("selected"), len(options))
                if pick
                else prior.get("selected")
            )
            if index is None or not 0 <= index < len(options):
                return _answer(
                    "sdc", "Choose a listed receipt or bill first.", options, atlas_mail_context=prior
                )
            rows = [r for r in rows if r["id"] == options[index]["case_id"]]
            if not rows:
                return _answer(
                    "sdc",
                    "That ticket is no longer available in this list. Refresh Atlas Center.",
                    [dict(target="atlas_inbox", label="Open Atlas Center")],
                    atlas_mail_context={},
                )
        accounts = {}
        for row in rows:
            row["status"], row["reason"] = _status(request, row, accounts)
    except (sqlite3.Error, OSError, ValueError, TypeError, AttributeError, KeyError, HTTPException) as exc:
        if isinstance(exc, HTTPException) and exc.status_code in (401, 403):
            raise
        return _answer(
            "sdc",
            "I couldn’t verify those records. Check Atlas Center before forwarding a second copy.",
            [dict(target="atlas_inbox", label="Open Atlas Center")],
            atlas_mail_context={},
        )
    if not choice:
        if re.search(
            r"\b(?:unfiled|stuck|held|pending|need (?:my )?(?:review|attention)|need me|missing|failed)\b", text
        ):
            rows = [r for r in rows if r["status"] in {"review", "pending"}]
        elif "duplicate" in text:
            rows = [r for r in rows if r["status"] == "linked"]
        elif narrow and ("posted" in text or "filed" in text):
            rows = [r for r in rows if r["status"] == "filed"]
    memory = {**prior, "selected": index} if choice else {}
    return _atlas_result(rows, query, truncated, memory)


def _atlas_result(rows, query, truncated, memory):
    if query["meta"]:
        label = (
            "Meta ad receipt"
            if rows and all(r["fields"].get("meta_ad_receipt") for r in rows)
            else "possible ad receipt"
        )
    else:
        label = {"Expense receipt": "receipt", "Supplier bill": "bill"}.get(query["kind"], "document")
    if len(rows) != 1:
        label += "s"
    if query.get("forwarded"):
        label = "forwarded " + label
    totals = {
        state: sum(r["status"] == state for r in rows)
        for state in ("filed", "linked", "review", "pending", "other")
    }
    names = {"review": "to review", "other": "reviewed separately", "pending": "processing"}
    lines = [
        f"{len(rows)} {label} · " + " · ".join(f"{n} {names.get(key, key)}" for key, n in totals.items() if n)
    ]
    if not rows:
        lines = [f"I found 0 {label} for that search. Check Atlas Center before forwarding another copy."]
    if query["period"]:
        lines.append("Received " + query["period"] + " in Pacific time.")
    if truncated:
        lines.append("Checked the latest 1,000 messages outside Trash.")
    tickets = []
    for n, row in enumerate(rows[:5], 1):
        fields = row["fields"]
        amount = sdc_spending.money(fields.get("amount"))
        vendor = _text(fields.get("vendor") or ("Meta ads" if row["meta"] else row["kind"]), 48)
        title = " · ".join(
            filter(
                None, [vendor, _text(fields.get("date"), 10), f"${amount:,.2f}" if amount is not None else ""]
            )
        )
        tickets.append(dict(target="atlas_ticket", case_id=row["id"], label=f"Check {n} · {title}"))
        lines.append(f"{n}. {title} · {row['reason']}")
        if memory and fields.get("meta_date_source") == "Original Meta receipt date":
            lines.append("The payment date was missing. Atlas used the original Meta receipt date.")
    if len(rows) > 5:
        lines.append("Showing the latest five matches. Open Atlas Center for more.")
    if not memory:
        memory = dict(
            filing_query=query,
            options=tickets,
            selected=0 if len(tickets) == 1 else None,
            versions={r["id"]: r["version"] for r in rows[:5]},
        )
    links = [
        *tickets,
        dict(
            target="atlas_inbox",
            kind="Meta receipts" if query["meta"] and totals["review"] else "",
            label="Open Atlas Center",
        ),
    ]
    if query["kind"] != "Supplier bill":
        links.append(dict(target="sdc_expenses", label="Check expenses"))
    if query["kind"] == "Supplier bill" or any(r["kind"] == "Supplier bill" for r in rows):
        links.append(dict(target="sdc_bills", label="Check supplier bills"))
    return _answer("sdc", "\n".join(lines), links, atlas_mail_context=memory, atlas_mail_links=tickets)
