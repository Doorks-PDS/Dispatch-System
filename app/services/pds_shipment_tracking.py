"""Supplier shipment facts for job tickets and the open-work queue."""
import logging
import re
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from email.utils import parsedate_to_datetime

PACIFIC = ZoneInfo("America/Los_Angeles")
DATE = (r"(?:\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}(?:/\d{2,4})?|"
        r"[A-Za-z]{3,9}\.?[ \t]+\d{1,2}(?:,[ \t]*\d{4}|[ \t]+\d{4})?|"
        r"today|tomorrow|in[ \t]+\d{1,2}[ \t]+days?)")
ETA = re.compile(r"\b(?:estimated delivery|expected delivery|scheduled delivery|delivery date|"
                 r"delivery (?:is )?(?:now )?(?:scheduled|rescheduled) for|"
                 r"expected arrival|estimated arrival|arriving|arrives|delivery expected|ETA)"
                 r"(?:\s+date)?[ \t:]*(?:(?:is|on|by|(?:has )?changed to)[ \t]+)?\s*"
                 r"(?:(?:Mon(?:day)?|Tue(?:sday)?|Wed(?:nesday)?|Thu(?:rsday)?|Fri(?:day)?|Sat(?:urday)?|Sun(?:day)?),?\s+)?"
                 r"(" + DATE + r")\b", re.I)
PENDING = re.compile(r"\b(?:delivery date|scheduled delivery|estimated delivery|expected delivery|eta)"
                     r"\s*[:–-]?\s*(?:is )?(?:pending|unavailable|to be determined|unknown|TBD)\b", re.I)
DELAY = re.compile(r"\b(?:shipment|package|parcel|delivery) (?:(?:is |has been |was )?delayed|delay)\b", re.I)
REVISION = re.compile(r"\b(?:revised (?=ETA|estimated delivery|delivery date)|"
                      r"(?:delivery date|ETA) (?:has )?changed to)\b", re.I)
OTHER_DATE = re.compile(r"\b(?:\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}(?:/\d{2,4})?|"
                        r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.? +\d{1,2}|"
                        r"today|tomorrow)\b", re.I)


def carrier_update_text(text):
    """Remove only carrier timing phrases from the supplier hold check."""
    return REVISION.sub(" ", DELAY.sub(" ", PENDING.sub(" ", text)))


def delivery_confirmed(text):
    return bool(re.search(r'(?im)^(?:fw(?:d)?:\s*)?(?:your |the )?(?:(?:package|shipment|order|parcel) (?:has been |was |is )?)?delivered\b|^delivery confirmed\b',text)
                and not re.search(r'(?i)\b(?:not delivered|attempted|expected|failed|undelivered|will be delivered|exception|dispute)\b',text))


def unclear_timing(text):
    dates = list(ETA.finditer(text))
    pending = PENDING.search(text)
    revision = DELAY.search(text) or REVISION.search(text)
    if delivery_confirmed(text) and (dates or pending or revision):
        return True
    if revision and OTHER_DATE.search(ETA.sub(" ", text)):
        return True
    if not dates:
        return bool(revision and not pending)
    if len(dates) > 1 or pending:
        return True
    # Do not turn a date range, old/new pair or an alternative into one promise.
    suffix = text[dates[0].end():]
    return bool(re.match(r"\s*(?:[-–—/]|through\b|to\b|or\b)\s*(?:\d|[A-Za-z]{3,9}\b)", suffix, re.I))


def message_time(row):
    raw = row.get("received_at") or row.get("created", "")
    match = re.search(r"(?im)^\s*(?:Sent|Date):[ \t]*(.+)$", row.get("body", ""))
    if match and re.match(r"(?i)^\s*(?:fw|fwd):", row.get("subject", "")):
        local = match[1].strip()
        for fmt in ("%A, %B %d, %Y %I:%M %p", "%B %d, %Y %I:%M %p"):
            try:
                return datetime.strptime(local, fmt).replace(tzinfo=PACIFIC)
            except ValueError:
                pass
        try:
            stamp = parsedate_to_datetime(local)
            return stamp if stamp.tzinfo else stamp.replace(tzinfo=PACIFIC)
        except (ValueError, TypeError, OverflowError):
            return None
    try:
        stamp = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def expected_date(text, stamp):
    match = ETA.search(text or "")
    if not match:
        return ""
    token = " ".join(match[1].lower().replace(",", "").replace(".", "").split())
    day = stamp.astimezone(PACIFIC).date() if stamp else None
    if token in ("today", "tomorrow") or token.startswith("in "):
        offset = int(token.split()[1]) if token.startswith("in ") else int(token == "tomorrow")
        return (day + timedelta(days=offset)).isoformat() if day else ""
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%B %d %Y", "%b %d %Y",
                "%m/%d", "%B %d", "%b %d"):
        try:
            explicit = "%Y" in fmt or "%y" in fmt
            if explicit:
                return datetime.strptime(token, fmt).date().isoformat()
            if day:
                result = datetime.strptime(f"{token} {day.year}", fmt + " %Y").date()
                if day.month == 12 and result.month == 1:
                    result = result.replace(year=day.year + 1)
                return result.isoformat()
        except ValueError:
            continue
    return ""


def notice_text(row):
    from app.services import pds_inquiry_reading as reading
    _, original, _ = reading.forward(row.get("subject", ""), row.get("body", ""), row.get("sender", ""))
    text = original or row.get("body", "")
    text = re.split(r"(?im)^\s*(?:-----Original Message-----|On .+ wrote:)", text, maxsplit=1)[0]
    excerpts = [f.get("excerpt") or "" for f in row.get("files", []) if not f.get("signature_image")]
    return "\n".join([row.get("subject", ""), text, *excerpts])


def notice_date(row):
    return expected_date(notice_text(row), message_time(row))


def delivery_pending(row):
    return bool(PENDING.search(notice_text(row)))


def record_notice(order, row, tracking):
    primary = order.get("tracking_number") or tracking
    parcels = order.setdefault("shipment_notices", {})
    previous = parcels.get(tracking, {})
    stamp = message_time(row)
    stamp = stamp.astimezone(timezone.utc).isoformat() if stamp else ""
    if previous and (not stamp or stamp <= previous.get("at", "")):
        return
    eta = notice_date(row)
    text=notice_text(row)
    delivered=delivery_confirmed(text)
    if previous.get('delivered') and not delivered:
        return
    if delivered:
        eta=''
    pending = bool(PENDING.search(text))
    updated_eta = bool(eta or pending or delivered)
    parcels[tracking] = dict(at=stamp, carrier=row.get("carrier") or previous.get("carrier", ""),
                             eta=eta if updated_eta else previous.get("eta", ""))
    if delivered:
        parcels[tracking]['delivered']=True
    elif pending or (not updated_eta and previous.get('pending')):
        parcels[tracking]['pending']=True
    order["tracking_number"] = primary
    if primary == tracking and updated_eta:
        order.update(arrival_date=eta, expected_arrival_date=eta)


def attach(rows, orders):
    by_job = {row.get("id"): row for row in rows if row.get("id") and row.get("kind") != "task"}
    for order in orders:
        if not isinstance(order, dict):
            continue
        row = by_job.get(order.get("job_id"))
        primary = str(order.get("tracking_number") or "").strip()
        if row is None or not primary:
            continue
        notices = order.get("shipment_notices") or {}
        for tracking in dict.fromkeys([primary, *notices]):
            notice = notices.get(tracking, {})
            eta = notice.get("eta", "")
            if tracking == primary:
                eta = order.get("arrival_date") or order.get("expected_arrival_date") or ""
            label = " · ".join(filter(None, (order.get("po_number"), notice.get("carrier"), "Tracking " + tracking)))
            if notice.get('delivered'):
                label += ' · Carrier reported delivery'
                eta=''
            elif notice.get('pending') and not eta:
                label += ' · Delivery date pending'
            if eta:
                try:
                    arrival = date.fromisoformat(eta)
                    label += " · Expected " + arrival.strftime("%b %d, %Y").replace(" 0", " ")
                except ValueError:
                    pass
            row.setdefault("shipment_labels", []).append(label)
            row.setdefault("shipments", []).append(dict(po=order.get("po_number", ""), carrier=notice.get("carrier") or "",
                                                         tracking=tracking, expected=eta))


def attach_to_jobs(request, rows, current=None):
    from app.routers import pds_purchase_orders as orders
    if not rows or not getattr(request.app.state, "data_dir", None):
        return
    import sqlite3
    path, _ = orders._paths(request, create=False)
    try:
        if current is None:
            current=orders._read(path, [])
        attach(rows,current)
        from pathlib import Path
        import json
        from contextlib import closing
        from app.services import pds_supplier_notices as notices
        inbox=Path(request.app.state.data_dir)/'moses_intake.sqlite3'
        if not inbox.is_file():return
        jobs={r['id']:r for r in rows if r.get('id') and r.get('kind')!='task'}
        relevant=[o for o in current if o.get('job_id') in jobs and notices.open_order(o)]
        if not relevant:return
        with closing(sqlite3.connect(inbox.resolve().as_uri()+'?mode=ro',uri=True,timeout=1)) as db:
            saved=db.execute("""SELECT data FROM cases WHERE data LIKE '%"auto_notice"%'
                                ORDER BY rowid DESC""")
            links=notices.active_links((json.loads(raw) for raw, in saved),relevant)
        for order in relevant:
            notice=links.get(order.get('id'))
            if notice:
                status={'Will-call pickup':'Ready for pickup','Shipment':'Shipment update'}.get(notice['kind'],'Order confirmed')
                if notice.get('packing_source'):
                    status='Packing slip linked'
                jobs[order['job_id']].setdefault('shipment_labels',[]).append(order['po_number']+' · '+status)
                jobs[order['job_id']].setdefault('shipments',[]).append(dict(po=order['po_number'],status=status))
    except (ValueError, OSError, sqlite3.Error):
        logging.getLogger(__name__).warning("Shipment references unavailable for job tickets")
