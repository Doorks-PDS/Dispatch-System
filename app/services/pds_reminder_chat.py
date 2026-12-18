"""Moses personal-reminder turns. Recipient and document lookups stay in PDS."""
import hashlib
import json
import re
from datetime import date, time, timedelta
from uuid import NAMESPACE_URL, uuid4, uuid5

from fastapi import HTTPException

from app.routers import pds_staff_reminders as reminders
from app.routers.pds_scheduling import _identity, _people
from app.services.file_transaction import atomic_write_text, file_transaction

START = re.compile(r"^(?:(?:hey[ ,]+)?moses[, ]+)?(?:actually[, ]+)?(?:(?:please|can you|could you|would you|please can you)\s+)*(?:remind\s+(.+?)\s+to\s+|set (?:me )?a reminder\s+to\s+)(.+)$", re.I)
DAYS = "monday tuesday wednesday thursday friday saturday sunday".split()
DAY = re.compile(r"\b(?:day after tomorrow|tomorrow|today|\d{4}-\d{2}-\d{2}|(?:(?:next|on|this|every)\s+)?(?:"+"|".join(DAYS)+r"))\b", re.I)
CLOCK = re.compile(r"\b(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*([ap]\.?\s*m\.?)(?!\w)|\bat\s+(\d{1,2}):(\d{2})(?!\w)", re.I)
REPEAT = re.compile(r"\b(every weekday|weekdays|every day|daily|every week|weekly|monthly|every month)\b",re.I)
LOGIN = re.compile(r"\b(?:next (?:sign[ -]?in|log[ -]?in)|(?:when|next time) (?:I|they|he|she) (?:log[s]?|sign[s]?) (?:on|in)|right now|now)\b", re.I)
VAGUE = re.compile(r"\b(?:those|these|the|my) invoices\b", re.I)


RELATIVE = re.compile(r"\bin (an?|one|\d{1,3}) (minutes?|hours?|days?|weeks?)\b",re.I)
SPECIAL = re.compile(r"\b(?:at )?(noon|midnight)\b",re.I)
BARE = re.compile(r"\bat\s+\d{1,2}\b",re.I)
EITHER_CLOCK = re.compile(
    r"\bat +\d{1,2}(?::\d{2})?(?: *[ap]\.?m\.?)? +or +(?:at +)?"
    r"\d{1,2}(?::\d{2})? *[ap]\.?m\.?[?!.]*$",re.I)
UNRESOLVED = re.compile(
    r"\b(?:yesterday|after lunch|tonight|this evening|next (?:week|month|year|weekend)|this weekend|later|before noon|by lunch|tonite|"
    r"(?:eastern|mountain|central)(?= +time|[.,!?]*$)|[emc][sd]?t|utc|gmt|"
    r"in +(?:\d+|an?|one|two|three|four|five|ten|twenty|thirty) +(?:mins?|hrs?|seconds?|months?|years?)|"
    r"in (?:two|three|four|five|six|seven|eight|nine|ten|half|a few) (?:hour|minute|day|week)s?)\b"
    r"|\b\d{1,2}/\d{1,2}(?:/\d{2,4})?\b"
    r"|\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.? +\d{1,2}\b",re.I)


def timing(text, fields, current):
    # Parse into a temporary copy. Two times, dates or delivery modes must never
    # silently overwrite one another or trigger an immediate reminder.
    if UNRESOLVED.search(text):
        raise ValueError
    text = SPECIAL.sub(lambda m: "12 PM" if m[1].lower()=="noon" else "12 AM",text)
    days, clocks = DAY.findall(text), CLOCK.findall(text)
    relatives, repeats = RELATIVE.findall(text), REPEAT.findall(text)
    login = LOGIN.search(text)
    if (len(days)>1 or len(clocks)>1 or len(relatives)>1 or len(repeats)>1 or
            login and (days or clocks or relatives or repeats) or
            relatives and (days or clocks and not relatives[0][1].lower().startswith(("day","week"))) or
            repeats and days and days[0].lower().startswith("every ") or
            BARE.search(CLOCK.sub("",text)) and clocks):
        raise ValueError
    parsed = dict(fields)
    if days or clocks or relatives:
        parsed.pop("login",None)
    title=_parse_timing(text,parsed,current)
    fields.update(parsed)
    for key in ("day","clock","login"):
        if key not in parsed:
            fields.pop(key,None)
    return title


def _parse_timing(text, fields, current):
    local = current.astimezone(reminders.PACIFIC)
    relative = RELATIVE.search(text)
    if relative:
        count = int(relative[1]) if relative[1].isdigit() else 1
        unit = relative[2].lower().rstrip("s")+"s"
        if unit in ("hours","minutes"):
            relative_due = (current+timedelta(**{unit:count})).astimezone(reminders.PACIFIC)
        else:
            relative_due = local+timedelta(**{unit:count})
        fields.update(day=str(relative_due.date()),clock=relative_due.strftime("%H:%M"))
        text = text[:relative.start()] + text[relative.end():]
    def repeat(m):
        name = m[0].lower()
        fields["frequency"] = "weekdays" if "weekday" in name else "weekly" if "week" in name else "monthly" if "month" in name else "daily"
        return ""
    text = REPEAT.sub(repeat, text)
    def day(m):
        value = m[0].lower()
        if value.startswith("every "):
            fields["frequency"] = "weekly"
        if value[-3:] == "day" and value.split()[-1] in DAYS:
            n = (DAYS.index(value.split()[-1]) - local.weekday()) % 7
            result = local.date() + timedelta(days=n or (7 if value.startswith("next ") else 0))
        elif value in ("today", "tomorrow", "day after tomorrow"):
            result = local.date() + timedelta(days={"today":0,"tomorrow":1,"day after tomorrow":2}[value])
        else:
            result = date.fromisoformat(value)
        fields["day"] = str(result)
        return ""
    text = DAY.sub(day, text)
    def clock(m):
        hour = int(m[1] or m[4])
        minute = int(m[2] or m[5] or 0)
        if m[3]:
            if not 1 <= hour <= 12:
                raise ValueError
            hour = hour % 12 + (12 if m[3].lower().startswith("p") else 0)
        fields["clock"] = time(hour, minute).isoformat(timespec="minutes")
        return ""
    text = CLOCK.sub(clock,text)
    if LOGIN.search(text):
        fields.pop("day",None)
        fields.pop("clock",None)
        fields["login"] = True
        text = LOGIN.sub("",text)
    return " ".join(text.strip(" .,!?").split())


def invoice_matches(request, hint):
    from app.services.pds_moses_batch import rows
    candidates = [r for r in rows(request,saved=True) if r["kind"] == "invoice" and r["number"]
                  and r["bucket"] == "Saved document"]
    hint = hint.casefold()
    numbers = set(re.findall(r"\bjs\d+\b", hint))
    if numbers:
        hits = [r for r in candidates if r["number"].casefold() in numbers]
        if {r["number"].casefold() for r in hits} != numbers:
            return [], "One or more of those invoice numbers has no outstanding saved invoice. Which should I use?"
    else:
        term = re.split(r"\b(?:that|which|i haven't|i haven’t|not yet|still need)\b",hint)[0]
        term = re.split(r"\b(?:for|from)\b", term)[-1].strip(" .?")
        hits = [r for r in candidates if term and term in str(r["customer"] or "").casefold()]
        names = sorted({r["customer"] for r in hits})
        exact = [n for n in names if n.casefold() == term]
        if len(names)>1 and not exact:
            return [], "Which customer? " + ", ".join(names[:8]) + "."
        if exact:
            hits = [r for r in hits if r["customer"] == exact[0]]
    if not hits:
        return [], "I couldn't find an outstanding saved invoice for that reference. Give me a customer or invoice number, or say cancel."
    return [r["number"] for r in hits], ""


def handle(request, payload):
    text = payload.message.strip()
    start = START.match(text)
    thread = payload.saved_thread or getattr(payload.task_context, "thread", "") or "current"
    user = getattr(request.state,"auth_user",None)
    if not isinstance(user,dict) or not user.get("id"):
        return None
    uid = str(user["id"])
    base = reminders.path_for(request).parent / "pds_reminder_turns"
    key = hashlib.sha256((uid+"/"+thread).encode()).hexdigest()
    path = base/(key+".json")
    if not start and not path.is_file():
        return None
    user, role = _identity(request)
    turn = payload.saved_turn or getattr(payload.task_context,"turn","")
    def answer(s):
        return {"workspace":"pds","answer":s,"matches":[],"navigation":[]}
    with file_transaction(path):
        state = reminders.tasks.read(path)
        if turn and state.get("last_turn") == turn:
            return answer(state["last_answer"])
        moment = reminders.now()
        old = state.get("pending",{}) if state.get("expires",0) > moment.timestamp() else {}
        if not start and not old:
            return None
        def finish(msg, pending=None):
            atomic_write_text(path,json.dumps({"pending":pending or {},"expires":moment.timestamp()+1800,
                                              "last_turn":turn,"last_answer":msg}))
            return answer(msg)
        if not start and re.fullmatch(r"(?:never mind|nevermind|cancel|stop)[.!]?",text,re.I):
            return finish("Reminder canceled.")
        if not start and re.match(r"^(?:show|find|create|draft|open|what(?:'s| is)|how do)\b",text,re.I):
            return None
        if start:
            if len(start[2])>700:
                return finish("Please give me a shorter reminder, up to 700 characters.")
            recipient = (start[1] or "me").strip()
            recipient_fields = {}
            try:
                recipient = timing(recipient, recipient_fields, moment)
            except ValueError:
                return finish("Which employee and time should I use? For example, remind Steve to call tomorrow at 8 AM.")
            if recipient.casefold() != "me" and role not in reminders.OFFICE:
                return finish("You can set reminders for yourself. Office staff can assign them to other employees.")
            source = start[2]
            fields = {"name":recipient,"id":str(uuid5(NAMESPACE_URL,key+"/"+turn)) if turn else str(uuid4()),"frequency":"once",**recipient_fields}
            # Preserve the assignee, task and date when only the clock is undecided.
            if EITHER_CLOCK.search(source):
                source = EITHER_CLOCK.sub("",source).strip()
                if not (recipient_fields.get("clock") or LOGIN.search(source) or CLOCK.search(source)
                        or RELATIVE.search(source) or SPECIAL.search(source)):
                    fields["clarify_clock"] = True
                else:
                    return finish("Please repeat the reminder with a single Pacific time.")
            try:
                timing((start[1] or "me")+' '+source,{},moment)
            except ValueError:
                return finish("I need one clear date and time. Please repeat the reminder with one Pacific time, such as tomorrow at 8 AM.")
        else:
            fields, source = old, text
        wait = fields.pop("wait", "")
        def ask(kind, msg):
            fields["wait"] = kind
            return finish(msg, fields)
        try:
            content = timing(source, fields, moment)
        except ValueError:
            if start:
                fields["title"] = DAY.sub("",CLOCK.sub("",source)).strip()
            return ask("time", "What date and time should I use? For example, tomorrow at 8 AM Pacific.")
        if start:
            fields["title"] = content
        if wait == "recipient":
            fields["name"] = content
        if fields["name"].casefold()!="me" and role not in reminders.OFFICE:
            return finish("You can set reminders only for yourself. The assignment was canceled.")
        if fields["name"].casefold() != "me":
            name = fields["name"].casefold()
            people = _people(request)
            hits = [p for p in people if p["name"].casefold() == name]
            if not hits:
                alias = {"steve":{"steve","steven","stephen"}, "nick":{"nick","nicholas"}}.get(name,{name})
                hits = [p for p in people if p["name"].casefold().split()[0] in alias]
            if len(hits) != 1:
                return ask("recipient","Which employee? "+(", ".join(p["name"] for p in hits)+"." if hits else "Give me their full name."))
            fields["employee"] = hits[0]["id"]
            fields["name"] = hits[0]["name"]
        if wait == "contact":
            if not content:
                return ask("contact", "Who should the reminder name?")
            fields["title"] = re.sub(r"\b(?:this|that) (?:person|contact|customer)\b",lambda _:content,fields["title"],flags=re.I)
        if re.search(r"\b(?:this|that) (?:person|contact|customer)\b",fields["title"],re.I):
            from app.services.pds_conversation_tasks import visible_job
            jid = getattr(payload.job_context,"job_id","") or getattr(payload.task_context,"job_id","")
            job = request.app.state.calendar_store.get_job(jid) if jid else None
            name = (job.get("contact") or job.get("customer")) if job and visible_job(request,job) else ""
            if not isinstance(name,str) or not name:
                return ask("contact","Who should the reminder name?")
            fields["title"] = re.sub(r"\b(?:this|that) (?:person|contact|customer)\b",lambda _:name,fields["title"],flags=re.I)
        if VAGUE.search(fields["title"]) and not fields.get("references") and role in reminders.OFFICE:
            hint = content if wait == "invoices" else fields["title"]
            if wait != "invoices" and not re.search(r"\b(?:for|from|JS\d+)\b", hint,re.I):
                return ask("invoices","Which invoices? Give me the customer or invoice numbers.")
            refs, prompt = invoice_matches(request, hint)
            if prompt:
                return ask("invoices",prompt)
            fields["references"] = refs
        if not fields.get("title"):
            if wait == "title" and content: fields["title"] = content
            else: return ask("title","What should the reminder say?")
        if fields.pop("clarify_clock",False):
            return ask("time","Which time should I use? Give me one Pacific time with AM or PM.")
        if BARE.search(fields["title"]) and not fields.get("clock"):
            fields["title"] = BARE.sub("",fields["title"]).strip()
            return ask("time","What time, including AM or PM?")
        if (fields.get("day") or fields["frequency"] != "once" or wait == "time" or
                re.search(r"\b(?:tonight|this evening|next week|later|afternoon|morning)\b",fields["title"],re.I)) and not (fields.get("clock") or fields.get("login")):
            return ask("time","What time should the reminder appear? Use Pacific time.")
        if fields.get("clock") and not fields.get("day"):
            local = moment.astimezone(reminders.PACIFIC)
            fields["day"] = str(local.date() + timedelta(days=fields["clock"] <= local.strftime("%H:%M")))
        if fields.get("day") and fields.get("clock"):
            local=moment.astimezone(reminders.PACIFIC)
            day=date.fromisoformat(fields["day"])
            if (day,fields["clock"])<(local.date(),local.strftime("%H:%M")):
                if fields["frequency"]=="weekly" and day==local.date():
                    fields["day"]=str(day+timedelta(days=7))
                else:
                    fields.pop("day",None)
                    fields.pop("clock",None)
                    return ask("time","That time has passed. When should the reminder appear? Give me a future Pacific date and time.")
        if len(fields["title"])>700:
            return finish("Please give me a shorter reminder, up to 700 characters.")
        try:
            row = reminders.make(request, reminders.NewReminder(id=fields["id"], title=fields["title"], recipient=fields.get("employee",""),
                      day=fields.get("day"),clock=fields.get("clock"),frequency=fields["frequency"]),fields.get("references",[]))
        except HTTPException as e:
            if e.status_code == 422:
                return ask("time",str(e.detail))
            raise
        display = reminders.datetime.fromisoformat(row["due"]).astimezone(reminders.PACIFIC)
        when = display.strftime("%a, %b %d at %I:%M %p Pacific") if fields.get("day") else "on the next active PDS screen"
        repeat = " · "+row["frequency"] if row["frequency"] != "once" else ""
        refs = " · "+", ".join(row["references"]) if row["references"] else ""
        return finish(f"Reminder set for {row['assignee']} · {when}{repeat}. {row['title']}{refs}")
