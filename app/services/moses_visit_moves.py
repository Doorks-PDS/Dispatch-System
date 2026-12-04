"""Resolve a move against the source day's visits, then change only the selected date."""
import calendar
import re
from datetime import date

from fastapi import HTTPException

from app.routers import pds_scheduling as scheduler
from app.services import moses_schedule_lookup as schedule
from app.services.moses_dispatch_request import site_candidates
from app.services.pds_visit_slot import primary_visit

COMMAND = re.compile(r"^(?:hey[, ]+)?(?:moses[, ]+)?(?:please )?(?:(?:can|could|would) (?:you|we) "
                     r"|(?:i need (?:you )?to|let's) )?(?:please )?(?:move(?:d(?= (?:to |the |this |that )))?|reschedule|push back|push)\s+", re.I)
MONTHS = {name.lower(): i for i in range(1, 13) for name in (calendar.month_name[i], calendar.month_abbr[i])}
NAMED_DATE = re.compile(r"\b(" + "|".join(MONTHS) + r")\.?\s+(\d{1,2})(?:st|nd|rd|th)?"
                        r"(?:,?\s+(\d{4})\b)?\b", re.I)
DESTINATION = re.compile(r"\s+(?:to|onto|for)\s+(?=(?:" + schedule.DAY.pattern + "|" + NAMED_DATE.pattern + "))", re.I)
WEEKDAY_ORDINAL = re.compile(r"\b(" + "|".join(schedule.WEEK) + r")\s+(?:the\s+)?(\d{1,2})(?:st|nd|rd|th)\b", re.I)
OFFICE = {"person": "", "label": "PDS"}


def normalize_move_text(text):
    text = re.sub(r"(?<=\d)[–—‑−](?=\d)", "-", text)
    text = re.sub(r"\b(?:mozza|moses|mosesson|nosy)\s+send message[.! ]*$", "", text, flags=re.I)
    text = re.sub(r"\btoday['’]s date\b", "today", text, flags=re.I)
    def calendar_date(match):
        month, day, year = map(int, match.groups())
        try:
            return date(year + 2000 if year < 100 else year, month, day).isoformat()
        except ValueError:
            return match.group()
    return re.sub(r"\b(\d{1,2})/(\d{1,2})/(\d{4}|\d{2})\b", calendar_date, text).strip()


def is_move(text):
    match = COMMAND.match(text)
    if not match or re.search(r"\b(?:if|unless|instead of|don't|do not|email|remind|invoice|estimate|stock|parts)\b", text, re.I):
        return False
    return bool(re.search(r"\b(?:job|dispatch|visit|ticket|appointment|stop)\b", text, re.I)
                or schedule.NUMBER.search(text) or DESTINATION.search(text))


def parse_day(text, reference):
    """Weekday and calendar date may both describe the same day. Require agreement."""
    relative = [m.group().casefold() for m in schedule.DAY.finditer(text)]
    named = list(NAMED_DATE.finditer(text))
    # "Tuesday, December 8" names a calendar date; a bare weekday verifies the label.
    weekdays = [v for v in relative if named and v in schedule.WEEK]
    dates = {schedule.day_from(v) for v in relative if v not in weekdays}
    today = schedule.office_today()
    weekday_day = WEEKDAY_ORDINAL.search(text)
    if weekday_day and relative == [weekday_day[1].lower()] and not named:
        # A weekday paired with a day number can refer beyond the upcoming week.
        matches = []
        for offset in (-1, 0, 1):
            year, month = divmod(today.year * 12 + today.month - 1 + offset, 12)
            try:
                candidate = date(year, month + 1, int(weekday_day[2]))
            except ValueError:
                continue
            if schedule.WEEK[candidate.weekday()] == relative[0] and abs((candidate - today).days) <= 31:
                matches.append(candidate)
        return matches[0].isoformat() if len(matches) == 1 else ""
    for match in named:
        month = MONTHS[match[1].lower()]
        year = int(match[3]) if match[3] else today.year
        if not match[3] and len(dates) == 1 and all(dates):
            year = date.fromisoformat(next(iter(dates))).year
        elif not match[3] and reference == "destination" and month < today.month and today.month == 12:
            year += 1
        try:
            parsed = date(year, month, int(match[2]))
            if any(schedule.WEEK[parsed.weekday()] != weekday for weekday in weekdays):
                return ""
            dates.add(parsed.isoformat())
        except ValueError:
            return ""
    ordinal = re.search(r"\bthe (\d{1,2})(?:st|nd|rd|th)\b",text,re.I)
    if len(dates) != 1 or not all(dates):
        return ""
    result = dates.pop()
    return "" if ordinal and date.fromisoformat(result).day != int(ordinal[1]) else result


def site_name(text):
    text = re.sub(r"\bto (?:a |the )?new date\b|\bjob (?:tickets?|tents)\b|\bthe \d{1,2}(?:st|nd|rd|th)\b"," ",text,flags=re.I)
    text = NAMED_DATE.sub(" ", schedule.DAY.sub(" ", WEEKDAY_ORDINAL.sub(" ", text)))
    text = re.sub(r"\b(?:sales lead|job|visit|dispatch|ticket|appointment|stop)\b(?:\s+that(?:['’]s| is))?", " ", text, flags=re.I)
    text = re.sub(r"['’]s(?:\s+date)?\b", " ", text, flags=re.I)
    text = re.sub(r"^(?:\s*(?:the|that|this|on|from|for|at|to)\b)+|(?:\s+(?:is|that's|scheduled|currently|on|from|for|at))+(?:\s*)$", "", text.strip(" ,!.?"), flags=re.I)
    return " ".join(text.strip(" ,!.?").split())


def dates_only(text):
    text = re.sub(r"^(?:(?:actually|sorry|no)[, ]+)*(?:(?:I (?:meant|mean)|make (?:it|that)|change (?:it|that) to)\s+)?", "", text, flags=re.I)
    rest = NAMED_DATE.sub(" ", schedule.DAY.sub(" ", WEEKDAY_ORDINAL.sub(" ", text)))
    return not re.sub(r"\b(?:actually|instead|on|please|schedule|move|reschedule|it|for|to|the|new|date|is)\b|['’]s|[\s,.?!]", "", rest, flags=re.I)


def advance(request, task, message, commit, open_job="", open_visit=""):
    from app.services.pds_conversation_tasks import YES, ask, review

    scheduler._dispatcher(request)
    d = task["fields"]
    if commit:
        matches = schedule.visits(request, d["source"], OFFICE)
        if not any(r["id"] == task["job"] and r["visit_id"] == d["visit_id"] and
                   (r["customer"], r["job_number"]) == (d["customer"], d["number"]) for r in matches):
            raise HTTPException(409, "That visit changed. Start the move again with its current date.")
        scheduler.save_visit(task["job"], d["visit_id"],
                             scheduler.VisitChange(date=d["destination"], expected=d["expected"]), request)
        task["schedule_changed"] = True
        task["finished"] = True
        return f"Moved {d['customer']} · #{d['number']} from {d['source']} to {d['destination']}."

    message = normalize_move_text(message)
    wait = task.get("wait")
    if wait and YES.fullmatch(message):
        choices = d.get("choices", [])
        if wait == "visit" and len(choices) == 1:
            message = "1"
        else:
            return task["last_question"]
    if is_move(message):
        command = COMMAND.sub("", message, count=1)
        split = DESTINATION.search(command)
        source = command[:split.start()] if split else command
        target = command[split.end():] if split else ""
        # Dictation often omits "to" before the destination.
        if not split:
            trailing = re.search(r"\s+(today|tomorrow)[.! ]*$", source, re.I)
            if trailing and not re.search(r"\b(?:on|from)\s*$", source[:trailing.start()], re.I):
                source, target = source[:trailing.start()], trailing[1]
        d["source"] = parse_day(source, "source")
        d["destination"] = parse_day(target, "destination") if dates_only(target) else ""
        number = schedule.NUMBER.search(source)
        d["lead_only"] = bool(re.search(r"\bsales lead\b", source, re.I))
        d["filter_number"] = number[1] if number else ""
        d["site"] = site_name(schedule.NUMBER.sub("", source).replace("#", ""))
        if number:
            d["site"] = ""
            if not d["source"] and not schedule.DAY.search(source) and not re.search(r"\b(?:on|from)\s+\d", source, re.I):
                job = request.app.state.calendar_store.get_by_job_number(number[1])
                if job:
                    days = {v["date"] for v in [primary_visit(job), *(job.get("schedule_visits") or [])] if v.get("date")}
                    if len(days) == 1:
                        d["source"] = next(iter(days))
        d.pop("selected", None)
        d.pop("context_job", None)
        referring_to_ticket = re.match(r"^(?:this|that|the open|the current) (?:job|visit|ticket|dispatch|appointment|stop)\b|^it\b", source, re.I)
        if referring_to_ticket and d["site"].lower() not in {"", "it", "open", "current"}:
            referring_to_ticket = False
        if referring_to_ticket and not open_job and not d["filter_number"] and not d["source"]:
            return ask(task, "target", "Which job should I move? Give me the customer or job number and its current day.")
        if referring_to_ticket and open_job and not d["filter_number"]:
            job = request.app.state.calendar_store.get_job(open_job)
            if not job:
                return ask(task, "visit", "The open ticket is unavailable. Which job should I move?")
            d["context_job"] = open_job
            d["site"] = ""
            visits = [v for v in [primary_visit(job), *(job.get("schedule_visits") or [])] if v.get("date")]
            if d["source"]:
                visits = [v for v in visits if v["date"] == d["source"]]
            elif open_visit:
                visits = [v for v in visits if v["id"] == open_visit]
            if len(visits)==1:
                d["source"] = visits[0]["date"]
                d["selected"] = [open_job, visits[0]["id"]]
    elif wait == "target":
        number = schedule.NUMBER.search(message)
        d["filter_number"] = number[1] if number else ""
        d["site"] = site_name(schedule.NUMBER.sub("", message).replace("#", ""))
        d["source"] = parse_day(message, "source")
    elif wait in {"source","visit"} and (split := DESTINATION.search(message)) and parse_day(message[:split.start()], "source") and dates_only(message[split.end():]):
        d["source"] = parse_day(message[:split.start()], "source")
        d["destination"] = parse_day(message[split.end():], "destination")
        d.pop("selected", None)
    elif wait == "source":
        d["source"] = parse_day(message, "source")
    elif wait == "destination" or (task.get("review") and dates_only(message)):
        d["destination"] = parse_day(message, "destination") if dates_only(message) else ""
    elif wait == "visit":
        choices = d.get("choices", [])
        position = re.fullmatch(r"(?:option |number |#)?(\d{1,2})[.!]?", message, re.I)
        if position:
            index = int(position[1]) - 1
            if not 0 <= index < len(choices):
                return ask(task, "visit", task["last_question"])
            d["selected"] = choices[index]
        else:
            number = schedule.NUMBER.search(message)
            new_site = "" if dates_only(message) else site_name(message)
            if number or new_site:
                d["filter_number"] = number[1] if number else ""
                d["site"] = "" if number else new_site
            d.pop("selected", None)
        day = parse_day(message, "source")
        if day:
            d["source"] = day
    else:
        return ask(task, "destination", "Which new date should I move the visit to?")

    if not d.get("source"):
        return ask(task, "source", "What day is the visit currently on?")
    rows = schedule.visits(request, d["source"], OFFICE)
    if d.get("lead_only"):
        rows = [r for r in rows if r.get("kind") == "sales_lead" or r["status"] == "Sales Lead"]
    alternatives = rows
    if d.get("context_job"):
        rows = [r for r in rows if r["id"] == d["context_job"]]
    if d.get("selected"):
        rows = [r for r in rows if [r["id"], r["visit_id"]] == d["selected"]]
    else:
        if d.get("filter_number"):
            rows = [r for r in rows if r["job_number"] == d["filter_number"]]
        if d.get("site"):
            rows = site_candidates(rows, d["site"])
        if not d.get("site") and not d.get("filter_number") and not rows:
            return ask(task, "source", "There are no visits on that day. What day is the visit currently on?")
    if not rows:
        label = d.get("site") or d.get("filter_number") or "that visit"
        tokens = {w for w in re.findall(r"[a-z]+", label.casefold()) if len(w) >= 4}
        candidates = [r for r in alternatives if tokens.intersection(re.findall(r"[a-z]+",r["customer"].casefold()))] if not d.get("filter_number") else []
        d["choices"] = [[r["id"],r["visit_id"]] for r in candidates[:8]]
        if len(candidates) == 1:
            return ask(task,"visit","Did you mean " + schedule.line(candidates[0]) + "?")
        if candidates:
            return ask(task,"visit","Which visit did you mean?\n"+"\n".join(f"{i}. {schedule.line(r)}" for i,r in enumerate(candidates[:8],1)))
        return ask(task, "visit", f"I couldn’t find {label} on {d['source']}. Give me the customer or job number and its current day.")
    if len(rows) > 1 or not any(d.get(key) for key in ("selected", "site", "filter_number", "context_job")):
        d["choices"] = [[r["id"], r["visit_id"]] for r in rows]
        return ask(task, "visit", f"Which visit on {d['source']}?\n" +
                   "\n".join(f"{n}. {schedule.line(r)}" for n, r in enumerate(rows, 1)))
    row = rows[0]
    d["selected"] = [row["id"], row["visit_id"]]
    task["job"] = row["id"]
    job = request.app.state.calendar_store.get_job(row["id"])
    visits = [primary_visit(job), *job.get("schedule_visits", [])] if job else []
    visit = next((v for v in visits if v["id"] == row["visit_id"] and v["date"] == d["source"]), None)
    if not visit:
        return ask(task, "source", "That visit changed. What day is it currently on?")
    dest = d.get("destination")
    if not dest:
        return ask(task, "destination", f"What new date should I move {row['customer']} to?")
    if any(v["date"] == dest for v in visits):
        return ask(task, "destination", f"This ticket already has a visit on {dest}. Which new date should I use?")
    d.update(visit_id=row["visit_id"], customer=row["customer"], number=row["job_number"],
             expected={k: visit[k] for k in ("date", "employee_ids", "order", "time")})
    return review(task, f"Move {row['customer']} · #{row['job_number']}\n{d['source']} → {dest}\n" +
                  (" and ".join(row["crew"]) or "No crew assigned") + " · " + row["visit_label"])
