"""Prepare an editable PDS sick call from the employee directory and office calendar."""
import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import HTTPException


def require_office(request):
    if not getattr(request.state, "auth_user", None):
        raise HTTPException(401, "Sign in to record sick time")
    if (request.session.get("active_platform") != "pds"
            or request.state.auth_role not in {"office", "office_admin"}):
        raise HTTPException(403, "PDS office access required")


def directory(request):
    from app.routers.pds_scheduling import _people

    staff = {}
    for row in request.app.state.employees_store.list():
        name = str(row.get("name") or "").strip()
        if row.get("id") and name and row.get("active") is not False and str(row.get("status") or "active").strip().lower() == "active":
            identifier = str(row["id"])
            staff[identifier] = {"id": identifier, "name": name}
    for row in _people(request):
        name = row["name"].strip()
        if name:
            staff.setdefault(row["id"], {"id": row["id"], "name": name})
    return list(staff.values())


def office_today():
    return datetime.now(ZoneInfo("America/Los_Angeles")).date()


def sick_call(request, message):
    text = " ".join(message.lower().replace("’", "'").split())
    if not re.search(r"\b(sick|ill|called out|calling out)\b", text):
        return None
    if re.search(r"\b(if|whether|maybe|not|isn't|wasn't|don't|cancel|policy|balance|history)\b", text):
        return None
    plain = re.sub(r"^(?:hey\s+)?moses[,.:! ]+", "", text)
    if re.match(r"^(?:who|what|when|why|how|is|are|did|was|has|show|list|check)\b", plain):
        return None
    if not re.search(r"\b(is|was|out|called|calling|mark|record|register|log|schedule|add|put|off)\b|'s\b", plain):
        return None
    require_office(request)
    staff = directory(request)
    names = [x for x in staff if re.search(r"(?<!\w)" + re.escape(x["name"].casefold()) + r"(?!\w)", plain)]
    if not names:
        names = [x for x in staff if re.search(r"(?<!\w)" + re.escape(x["name"].split()[0].casefold()) + r"(?!\w)", plain)]
    today = office_today()
    # Unknown dates should be chosen in the review instead of defaulting to today.
    dates = re.findall(r"\b\d{4}-\d{2}-\d{2}\b", plain)
    count = re.search(r"\b(\d{1,3}|one|two|three|four|five|six|seven)\s+days?\b", plain)
    start = end = None
    uncertain = re.search(r"\b(mon(day)?|tue(s(day)?)?|wed(nesday)?|thu(rs(day)?)?|fri(day)?|sat(urday)?|sun(day)?|next|last|week|month|jan\w*|feb\w*|march|apr\w*|may|june|july|aug\w*|sept?\w*|oct\w*|nov\w*|dec\w*|through|until|multiple|several|couple|half|hours?|afternoon|morning only)\b|\d/\d", plain)
    try:
        if dates and len(dates) <= 2 and not (len(dates) == 1 and uncertain):
            start, end = date.fromisoformat(dates[0]), date.fromisoformat(dates[-1])
        elif not dates and (not uncertain or re.search(r"today (?:through|until) tomorrow", plain)):
            start = today + timedelta(days=1 if "tomorrow" in plain and "today" not in plain else -1 if "yesterday" in plain else 0)
            end = today + timedelta(days=1) if "today" in plain and "tomorrow" in plain else start
        if start and count and len(dates) <= 1:
            value = count[1]
            days = int(value) if value.isdigit() else "one two three four five six seven".split().index(value) + 1
            end = start + timedelta(days=days - 1)
    except (ValueError, OverflowError):
        start = end = None
    if not start or not end or end < start:
        start = end = None
    return {"employee_id": names[0]["id"] if len(names) == 1 else "",
            "start_date": start.isoformat() if start else "", "end_date": end.isoformat() if end else ""}
