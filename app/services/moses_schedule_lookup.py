"""Resolve conversational job references against the current PDS visit calendar."""
import re
from datetime import date, timedelta

from fastapi import HTTPException

from app.routers.pds_scheduling import _current_employee_id, _identity, _people
from app.services.pds_sick_leave import office_today
from app.services.pds_visit_slot import ORDINALS, instruction_lines, primary_visit, scheduled_visits, visit_slot

WEEK = "monday tuesday wednesday thursday friday saturday sunday".split()
MONTHS = "january february march april may june july august september october november december".split()
MONTH_DATE = r"(?:" + "|".join(MONTHS) + r")\s+\d{1,2}(?:st|nd|rd|th)?(?:,?\s+\d{4})?"
DAY = re.compile(r"\b(?:day after tomorrow|today|tonight|tomorrow|yesterday|(?:(?:next|last|this past|past|this upcoming|upcoming|this) )?(?:" + "|".join(WEEK) + r")|" + MONTH_DATE + r"|\d{4}-\d{2}-\d{2})\b", re.I)
NUMBER = re.compile(r"(?<![\w-])(?:job\s*#?\s*)?(\d{4}-\d{1,5}|\d{6})(?![\w-])", re.I)
MINE = re.compile(r"\b(?:my|mine|assigned to me|i(?:'m)?|am i)\b", re.I)
SCHEDULE = re.compile(r"\b(?:schedul\w*|calendar|stops?|route|itinerary|jobs?|visits?|dispatches|assignments?|booked|heading|headed|working|going|on (?:the )?books)\b", re.I)
DETAIL = re.compile(r"\b(?:address|where|what time|when|who|crew|contact|phone|directions?)\b", re.I)
OTHER = re.compile(r"\b(?:invoice|estimate|quote|proposal|payment|sick|out of office|time off|vacation|parts|stock|weather|holiday|reminders?|text|email|send|reschedule|move|assign|cancel|remove|delete)\b", re.I)


RELATIVE_WEEK = re.compile(r"\b(?:in\s+)?(one|two|three|four|[1-9]\d?)\s+weeks?(?:\s+(?:from now|out|ahead))?\b", re.I)
WEEK_VIEW = re.compile(r"\b(?:(this|next|last) week(?:'s)?|week of|weekly (?:calendar|schedule)|(?:calendar|schedule) for the week)\b", re.I)


def relative_anchor(text):
    match = RELATIVE_WEEK.search(text)
    if match:
        n = {"one":1, "two":2, "three":3, "four":4}.get(match[1].lower())
        return office_today() + timedelta(weeks=n if n else int(match[1]))
    return None


def weekday_phrasing(text):
    return re.sub(r"\b("+"|".join(WEEK)+r") (this|next|last) week\b", r"\2 \1", text, flags=re.I)


def day_from(text):
    text = weekday_phrasing(text)
    days = list(dict.fromkeys(d.casefold() for d in DAY.findall(text)))
    today = office_today()
    explicit = [v for v in days if re.fullmatch(MONTH_DATE,v,re.I) or re.fullmatch(r"\d{4}-\d{2}-\d{2}",v)]
    if len(explicit)==1 and all(v==explicit[0] or v.split()[-1] in WEEK for v in days):
        ref=explicit[0]
        if ref[0].isdigit():
            try: return date.fromisoformat(ref).isoformat()
            except ValueError: return ""
        m = re.fullmatch(r"(\w+)\s+(\d+)(?:st|nd|rd|th)?(?:,?\s+(\d{4}))?",ref)
        years=[int(m[3])] if m[3] else [today.year-1,today.year,today.year+1]
        choices=[]
        for year in years:
            try: choices.append(date(year,MONTHS.index(m[1])+1,int(m[2])))
            except ValueError: continue
        return min(choices,key=lambda x:abs((x-today).days)).isoformat() if choices else ""
    if len(days) != 1:
        return ""
    ref = days[0].lower()
    offsets = {"today": 0, "tonight": 0, "tomorrow": 1, "day after tomorrow": 2, "yesterday": -1}
    if ref in offsets:
        return (today + timedelta(days=offsets[ref])).isoformat()
    if ref.split()[-1] in WEEK:
        weekday = WEEK.index(ref.split()[-1])
        offset = (weekday - today.weekday()) % 7
        if ref.startswith(("last ", "past ", "this past ")):
            offset = offset - 7
        elif ref.startswith("next "):
            offset = 7 - today.weekday() + weekday
        return (today + timedelta(days=offset)).isoformat()
    try:
        return date.fromisoformat(ref).isoformat()
    except ValueError:
        return ""


# A request for the next visit can be paired with dictated field paperwork.
NEXT_VISITS = re.compile(r"\b(?:(?:(?:hey|yo)[, ]+(?:moses[, ]+)?)?(?:where(?: am i| are we| do i go) (?:headed |heading |off to )?next|where to next|(?:what(?:['’]s| is) )?my next stop|what(?:['’]s| is) left on my route)|what(?:['’]s| is) (?:my (?:next (?:job|stop|visit)|(?:remaining )?schedule)(?: look like)?|next (?:on my schedule|for me)|the rest of my (?:day|schedule))|what(?:'s| does) my schedule look like|(?:show|give) me (?:my (?:remaining )?schedule|the rest of my (?:day|schedule)))(?: (?:for )?today)?[?!. ]*$", re.I)


def lookup_intent(text, previous=None):
    if NEXT_VISITS.fullmatch(text.strip()):
        return True
    if OTHER.search(text):
        return False
    if WEEK_VIEW.search(text) or RELATIVE_WEEK.search(text):
        return bool(SCHEDULE.search(text) and not re.match(r"^(?:please )?(?:schedule|book|put|set|change)\s+(?!for|this|next|last)", text, re.I))
    day = DAY.search(text)
    if day:
        return bool(SCHEDULE.search(text) or DETAIL.search(text) or re.search(
            r"\b(?:what(?:'s| do (?:i|we) have| about| have (?:i|we) got)|how (?:about|many)|anything|am i on|do i have)\b", text, re.I)
            or previous and len(text.split()) <= 4)
    if previous and previous.get("options") and re.fullmatch(r"(?:the )?[\w &’'-]{2,85} (?:one|visit|job)[.!?]*",text,re.I):
        return True
    if previous and (DETAIL.search(text) and re.search(r"\b(?:it|that|there|one|job|crew|stop|visit|address|contact|phone|what time|who's (?:on|assigned))\b", text, re.I) or re.fullmatch(
            r"(?:the |option |stop )?(?:first|second|third|fourth|fifth|\d+)(?: one| stop| job)?[.!?]*", text, re.I)):
        return True
    return False


def scope_for(request, text, prior=None):
    user, role = _identity(request)
    people = _people(request)
    explicit = re.search(r"\b([\w-]+(?: [\w-]+)?)'s (?:first |next )?(?:schedule|route|jobs?|stops?|visits?)\b", text, re.I)
    matches = [p for p in people if re.search(r"(?<!\w)" + re.escape(p['name']) + r"(?!\w)", text, re.I)]
    if not matches:
        matches = [p for p in people if re.search(r"(?<!\w)" + re.escape(p['name'].split()[0]) + r"(?!\w)", text, re.I)]
    if matches:
        if role not in {"office","office_admin"} and (len(matches) != 1 or matches[0]["id"] != _current_employee_id(request, user)):
            return None, "I can show your own PDS visits."
        if len(matches) > 1:
            return None, "Which employee? " + ", ".join(p["name"] for p in matches) + "."
        person = matches[0]
        return {"person": person["id"], "label": person["name"]}, ""
    if explicit and not DAY.search(explicit[1]) and explicit[1].lower().split()[-1] not in {"what", "who", "day"}:
        return None, "Which employee’s schedule? Use their name as it appears on the calendar."
    crew = re.search(r"\b(?:we|our|everyone|whole (?:crew|team)|all (?:jobs|stops|visits)|company)\b", text, re.I)
    mine = MINE.search(re.sub(r"\b(?:show|tell|give) me\b", "", text, flags=re.I))
    if role not in {"office","office_admin"} or mine and not crew:
        return {"person": _current_employee_id(request, user), "label": user.get("name") or user.get("username") or "Your schedule"}, ""
    return ({"person": "", "label": "PDS"} if crew or not prior else prior), ""


def visits(request, day, scope, end=None, *, calendar_only=False):
    user, role = _identity(request)
    if role not in {"office", "office_admin"} and scope.get("person") != _current_employee_id(request, user):
        raise HTTPException(403, "Only your assigned visits are available.")
    names = {p['id']: p['name'] for p in _people(request)}
    store = request.app.state.calendar_store
    # Production calendar getters can backfill data. A Moses lookup is read-only.
    path = getattr(store, 'path', None)
    if path is None:
        jobs = store.list_jobs()
    else:
        from app.services.moses_pds_office_613 import _read
        jobs = _read(path, 'jobs')
    if not isinstance(jobs, list):
        raise HTTPException(503, "The PDS schedule is unavailable.")
    selected, sources = [], []
    # Old records can omit the optional secondary-visit collection.
    for job in scheduled_visits(jobs, calendar_only=calendar_only):
        if not day <= str(job.get("date") or "") <= (end or day) or not job.get("id") or str(job.get("source","")).upper().startswith("LEGACY"):
            continue
        if str(job.get("status","")).casefold() in {"canceled","cancelled"}:
            continue
        crew = list(dict.fromkeys(filter(None, [job.get("assigned_lead_id"), *(job.get("assigned_employee_ids") or []), *(job.get("assigned_technician_ids") or [])])))
        if scope.get("person") and scope["person"] not in crew:
            continue
        row = {key: str(job.get(key) or "") for key in ("id","visit_id","job_number","customer","address","date","status","kind","contact","phone")}
        sources.append(job)
        row["description"]=str(job.get("description") or job.get("job_notes") or "")[:300]
        row.update(visit_slot(job), crew=[names[i] for i in crew if i in names],
                   tentative=bool(job.get("assignment_tentative")), assigned=bool(crew))
        if role in {"office","office_admin"}:
            snap = primary_visit(job)
            row["visit_snapshot"] = {k:v for k,v in snap.items() if k != "id"}
        if scope.get("person"):
            row["instructions"] = instruction_lines(job, scope["person"])
        selected.append(row)
    from app.services.pds_job_visibility import visible_jobs
    from app.services.pds_ticket_phones import card_phone_fields
    callbacks = card_phone_fields(request, sources)
    for row in selected:
        row.update(callbacks.get(row["id"], {}))
    return sorted(visible_jobs(request,selected), key=lambda r: (r["date"], r["visit_sort"], r["customer"].casefold(), r["job_number"]))


def mentions_customer(text, row):
    name = re.sub(r"^the\s+", "", row["customer"], flags=re.I)
    def canonical(value):
        value=re.sub(r"\b(?:company|co)\b\.?", "co", value.casefold())
        return " " + " ".join(re.findall(r"\w+", value)) + " "
    return bool(name and canonical(name) in canonical(text))


def notification_site(text):
    # The addressee is in the request, while stop order can be in the message body.
    stop = r"(?=\s+(?:for\s+|on\s+)?(?:" + DAY.pattern + r")|[,;.!?]|\s+(?:that|letting|saying|and let)\b|$)"
    match = re.search(r"\b(?:e-?mail\s+(?:to|for)|(?:contact|customer|client)\s+(?:at|for)|(?:notify|e-?mail|update)\s+(?!the\s+(?:contact|customer|client)\b))\s*(.+?)" + stop, text, re.I)
    if not match:
        return ""
    site = re.sub(r"^the\s+", "", match[1].strip(), flags=re.I)
    if re.search(r"\b(?:job|visit|scheduled|ticket|contact|customer|them|email|me|our|my|notify|tell|this|that)\b", site, re.I):
        return ""
    return site


def site_matches(site, row):
    def words(value):
        return " " + " ".join(re.findall(r"[^\W_]+", value.casefold())) + " "
    return any(words(site) in words(row[key]) for key in ("customer", "address"))


def choose(rows, text):
    site = notification_site(text)
    if site:
        rows = [r for r in rows if site_matches(site, r)]
    number = NUMBER.search(text)
    if number:
        return [r for r in rows if r["job_number"] == number[1]]
    if site:
        return rows
    matched = [r for r in rows if mentions_customer(text,r)]
    # Respect an explicit site even when there is only one other visit that day.
    locations = [
        r"\b(?:job|ticket|visit|stop|estimate|quote|form)\s+(?:at|for)\s+(.+?)(?=\s+(?:today|tomorrow|on|to|and)\b|[?.,!]|$)",
        r"\bwith\s+(.+?)(?=\s+(?:today|tomorrow|on)\b|[?.,!]|$)",
        r"\bfor\s+(?:the\s+)?([\w &’'-]+?)\s+(?:job|ticket|visit)\b",
        r"\b(?:schedule|assign)\s+(?:the\s+)?([\w &’'-]+?)\s+(?:job|ticket|visit)\b",
    ]
    if not matched:
        for pattern in locations:
            location = re.search(pattern, text, re.I)
            if not location:
                continue
            phrase = re.sub(r'^the\s+', '', location[1].strip(" .,'").casefold())
            if not phrase or re.search(r"\b(?:technicians?|techs?|crew|tomorrow|today|yesterday|this|that|my|our|next|first|second|third|for|scheduled)\b", phrase):
                continue
            matched = [r for r in rows if site_matches(phrase, r)]
            if not matched:
                return []
            break
    candidates = matched or rows
    for i, ordinal in enumerate(ORDINALS, 1):
        if re.search(r"\b"+ordinal+r"\b", text, re.I):
            stops = [r for r in candidates if r["visit_order"] == i]
            if stops and not re.search(r"\b(?:one|option|listed)\b", text, re.I):
                return stops
            if not stops and re.search(r"\b(?:first|second|third|fourth|fifth) (?:job|visit|stop)\b", text, re.I):
                return candidates
            return candidates[i-1:i]
    pos = re.fullmatch(r"(?:option |#)?(\d{1,2})[.!?]*", text, re.I)
    if pos:
        index = int(pos[1]) - 1
        return candidates[index:index+1] if index >= 0 else []
    if matched:
        return matched
    # A short site/city reply can disambiguate tickets with the same customer.
    tokens = [w for w in re.findall(r"[\w'-]+", text.casefold()) if w not in
              {"the","one","at","in","for","job","site","please","on","street","address","of","what","is","which","it","was","and","that"}]
    if tokens:
        partial = [r for r in rows if all(w in (r["customer"]+" "+r["address"]).casefold() for w in tokens)]
        if partial:
            return partial
    return candidates


def line(row):
    slot = row["visit_label"] + (" (tentative)" if row["tentative"] else "")
    return " · ".join(x for x in (slot, row["customer"], row["address"], "#"+row["job_number"] if row["job_number"] else "") if x)


def label(day, scope):
    dt = date.fromisoformat(day)
    return f"{scope['label']} · {dt:%A, %B} {dt.day}"


CARD_SIZE = 30


def schedule_card(request, anchor, mode, scope, rows=None, page=0):
    first = anchor - timedelta(days=anchor.weekday()) if mode == "week" else anchor
    last = first + timedelta(days=6) if mode == "week" else first
    when = label(first.isoformat(), scope)
    if mode == "week":
        when += f" – {last:%b} {last.day}"
    if rows is None:
        rows = visits(request, first.isoformat(), scope, last.isoformat(), calendar_only=True)
    page = max(0, min(page, max(0, len(rows)-1) // CARD_SIZE))
    offset = page * CARD_SIZE
    route_note = ""
    if mode == "day" and scope["person"] and rows:
        active = [r for r in rows if r["status"].casefold() not in {"complete","completed","cancelled","canceled","invoiced","done","to be invoiced"}]
        ordered = sorted((r for r in active if r["visit_order"] and not r["tentative"]),key=lambda r:r["visit_order"])
        if not active:
            route_note = "No remaining scheduled work."
        elif ordered and (len(ordered)==1 or ordered[0]["visit_order"]!=ordered[1]["visit_order"]):
            first_stop = ordered[0]
            route_note = f"{first_stop['visit_label']} · {first_stop['customer']} · #{first_stop['job_number']}."
        if any(not r["visit_order"] or r["tentative"] for r in active):
            route_note = (route_note+" Visits without a confirmed stop number have a flexible order.").strip()
    return {"title":when, "day":first.isoformat(), "mode":mode, "person":scope["person"],
            "route_note":route_note, "total":len(rows), "page":page, "size":CARD_SIZE, "visits":rows[offset:offset+CARD_SIZE]}


def lookup(request, text, previous=None):
    previous = previous or {}
    if NEXT_VISITS.fullmatch(text.strip()):
        text = "my schedule today"
        previous = {}
    week = WEEK_VIEW.search(text)
    date_ref = day_from(text)
    anchor = relative_anchor(text)
    if week:
        offset = {"next":1, "last":-1}.get((week[1] or "").lower(), 0)
        if not date_ref and not anchor and re.search(r"\bweek of\b", text, re.I):
            return {"answer":"Which date should I use for that week?", "matches":[]}, previous
        start = date.fromisoformat(date_ref) if date_ref else anchor or office_today() + timedelta(weeks=offset)
        scope, error = scope_for(request, text, previous.get("scope"))
        if error:
            return {"answer":error,"matches":[]}, previous
        card = schedule_card(request, start, "week", scope)
        return {"answer":card["title"]+" · "+str(card["total"])+" visits", "schedule_card":card,
                "matches":[], "schedule_title":card["title"]}, {"day":card["day"], "scope":scope}
    day = anchor.isoformat() if anchor else date_ref if DAY.search(text) else previous.get("day")
    if not day:
        return {"answer":"Which day should I check?", "matches":[]}, previous
    scope, error = scope_for(request, text, previous.get("scope"))
    if error:
        return {"answer":error, "matches":[]}, previous
    rows = visits(request, day, scope, calendar_only=True)
    # An explicitly requested visit starts a new selection within this person's schedule.
    requested = re.search(r"\b(?:show(?: me)?|find|look up|open|where(?: is|'s))\s+(?:the\s+)?([\w &’'-]+?)\s+(?:job|visit|ticket)\b", text, re.I)
    site = requested[1].strip() if requested else ""
    if re.search(r"\b(?:the|this|that|my|our|first|second|third|next|last|all|which|what|what's|details|address|for)\b", site, re.I):
        site = ""
    explicit = bool(NUMBER.search(text) or site)
    all_ids = [[r["id"],r["visit_id"]] for r in rows]
    if not explicit and not DAY.search(text) and previous.get("selected") and scope == previous.get("scope") and DETAIL.search(text) and not re.search(r"\b(?:first|second|third|all)\b",text,re.I):
        rows = [r for r in rows if [r["id"],r["visit_id"]] == previous["selected"]]
    changed = not explicit and not DAY.search(text) and scope == previous.get("scope") and previous.get("choices") is not None and [ [r["id"],r["visit_id"]] for r in rows ] != previous["choices"] and not previous.get("selected")
    if not explicit and not DAY.search(text) and scope == previous.get("scope") and previous.get("options") and not changed:
        rows = [r for r in rows if [r["id"],r["visit_id"]] in previous["options"]]
    named = re.fullmatch(r"(?:the )?([\w &’'-]{2,85}) (?:one|visit|job)[.!?]*",text,re.I) if not DAY.search(text) else None
    if named and re.match(r"^(?:what|where|which|who|how|when|show|tell|is|are)\b",text,re.I):
        named=None
    if named and not changed and not re.search(r"\b(?:first|second|third|fourth|fifth)\b",text,re.I):
        chosen = [r for r in rows if site_matches(named[1],r)]
    else:
        if site:
            rows = [r for r in rows if site_matches(site, r)]
        chosen = rows if changed else choose(rows, text)
    title = label(day, scope)
    memo = {"day":day,"scope":scope,"choices":all_ids}
    memo["options"] = [[r["id"],r["visit_id"]] for r in chosen]
    view = {"schedule_card":schedule_card(request, date.fromisoformat(day), "day", scope, rows=chosen)} if (date_ref or anchor) and len(chosen)==len(all_ids) and not explicit else {}
    if view and len(chosen) > CARD_SIZE:
        card = view["schedule_card"]
        memo["choices"] = memo["options"] = [[r["id"],r["visit_id"]] for r in card["visits"]]
        return {**view, "answer":f"{title} · {len(chosen)} visits.", "schedule_title":title, "matches":[]}, memo
    if not chosen:
        return {**view, "answer":f"{title}\nNo matching visits on the schedule.", "matches":[],
                "schedule_title":title, "visit_lines":[]}, memo
    if len(chosen) == 1:
        row = chosen[0]
        memo["selected"] = [row['id'],row['visit_id']]
        details = [line(row), *row.get("instructions", [])]
        if re.search(r"\b(?:who|crew|assigned)\b",text,re.I):
            details.append(", ".join(row["crew"]) or ("Crew name unavailable" if row["assigned"] else "No crew assigned"))
        if re.search(r"\b(?:phone|contact)\b",text,re.I):
            details.append(" · ".join(filter(None,(row['contact'], row['phone'], "Cell " + row['cell_phone'] if row.get('cell_phone') else ''))) or "No contact listed")
    else:
        details = ["\n".join([f"{i}. {line(row)}", *row.get("instructions", [])]) for i, row in enumerate(chosen, 1)]
    if changed:
        title = "The schedule changed. " + title
    return {**view, "answer":title+"\n"+"\n".join(details), "matches":chosen, "schedule_title":title, "visit_lines":details}, memo


def task_reference(request, task, text, context=None):
    """Return a verified visit or one clarifying question to an active job task."""
    prior = task.get("schedule_ref") or context or {}
    day = day_from(text) if DAY.search(text) else prior.get("day")
    if not day:
        return None, "Which day is the visit?"
    target_text = re.sub(r"\b(?:i need to|i want to|can i|help me|cc me)\b","",text,flags=re.I)
    scope, error = scope_for(request, target_text, prior.get("scope"))
    if error:
        return None, error
    rows = visits(request, day, scope)
    identities = [[r['id'],r['visit_id']] for r in rows]
    named_site = notification_site(text)
    date_only = not re.sub(r"\b(?:try|check|on|for|instead|please|how about|what about)\b|[ ,?.!]", "", DAY.sub("", text), flags=re.I)
    if not named_site and (date_only or text.strip().casefold() in {"yes","ok","okay"}):
        named_site = prior.get("site", "")
    if named_site:
        rows = [r for r in rows if site_matches(named_site,r)]
    memo = {"day":day, "scope":scope,"choices":identities, "site":named_site}
    task["schedule_ref"] = memo
    same = day == prior.get("day") and scope == prior.get("scope")
    if same and "choices" in prior and prior["choices"] != identities and not DAY.search(text):
        return None, f"The schedule changed. Which customer or job should I check on {label(day, scope)}?"
    if not rows and named_site:
        return None, f"{named_site} isn’t listed for {label(day,scope)}. Which date or customer should I check?"
    if not rows:
        return None, f"{label(day, scope)}\nNo matching visits. Which day or customer did you mean?"
    previous_options = prior.get("options")
    if same and previous_options and not DAY.search(text) and not NUMBER.search(text):
        rows = [r for r in rows if [r["id"],r["visit_id"]] in previous_options]
    chosen = choose(rows, text)
    memo["options"] = [[r["id"],r["visit_id"]] for r in chosen]
    if same and not DAY.search(text) and prior.get("selected") and len(chosen) == len(rows) and not NUMBER.search(text):
        chosen = [r for r in chosen if [r["id"],r["visit_id"]] == prior["selected"]]
    if len(chosen) == 1:
        row = chosen[0]
        memo["selected"] = [row["id"],row["visit_id"]]
        memo["visit_details"] = [row["visit_order"], row["visit_time"], row["tentative"], row["customer"]]
        return row, ""
    if not chosen:
        site = notification_site(text) or "That stop"
        return None, f"{site} isn’t listed for {label(day,scope)}. Which date or customer should I check?"
    return None, f"Which visit on {label(day,scope)}?\n" + "\n".join(f"{i}. {line(r)}" for i,r in enumerate(chosen,1))


def current_target(request, task):
    ref = task.get("schedule_ref")
    if not ref or not ref.get('selected'):
        return True
    for row in visits(request, ref['day'], ref['scope']):
        if [row['id'], row['visit_id']] == ref['selected']:
            snapshot = [row["visit_order"], row["visit_time"], row["tentative"], row["customer"]]
            return "visit_details" not in ref or ref["visit_details"] == snapshot
    return False
