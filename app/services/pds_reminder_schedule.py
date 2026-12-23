"""Shared Pacific calendar and per-company rate limit for automatic PDS reminders."""
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo


PACIFIC = ZoneInfo("America/Los_Angeles")
FIRST_HOUR = 7
END_HOUR = 17
RECHECK = 15 * 60
MAX_ATTEMPTS = 20


def in_window(now):
    return FIRST_HOUR <= now.astimezone(PACIFIC).hour < END_HOUR


def reminder_dates(issued, due):
    """Only the two-day notice and the due date. Never predate the invoice."""
    if not issued or not due or due < issued:
        return []
    return ([due - timedelta(days=2)] if (due-issued).days > 2 else []) + [due]


def next_contact(dates, today, history, last_invoice=None):
    """A missed heads-up expires that day. Never backfill it the day before due."""
    if not dates:
        return None
    last = max((datetime.fromisoformat(h["at"]).astimezone(PACIFIC).date() for h in history),
               default=date.min)
    last = max(last, last_invoice or date.min)
    if last < today and (today >= dates[-1] or today in dates):
        return today
    return next((day for day in dates if day > today), today + timedelta(days=1))


def reserve(config, now):
    """Called inside the ledger lock. Persist the reservation with the Sending entry."""
    window = int(now.timestamp()) // RECHECK
    counter = config.get("automatic_window", {})
    count = counter.get("count", 0) if counter.get("id") == window else 0
    if count >= MAX_ATTEMPTS:
        return False
    config["automatic_window"] = {"id": window, "count": count + 1}
    return True


def fresh_balance(timestamp, now):
    try:
        age = now - datetime.fromisoformat(timestamp)
    except (ValueError, TypeError):
        return False
    return -timedelta(minutes=5) <= age <= timedelta(hours=24)
