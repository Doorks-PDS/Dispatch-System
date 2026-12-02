"""Prepare personal instructions for published visits, then review the actual reminders."""
import re

from fastapi import HTTPException

from app.routers.pds_scheduling import _people
from app.services import moses_schedule_lookup as calendar, pds_crew_reminders as reminders
from app.services.moses_visit_tasks import crew_member
from app.services.pds_conversation_tasks import ask, review
from app.services.pds_visit_slot import primary_visit

VERB = r"(?:meet(?:s)?|pick(?:s)?\s+up|grab(?:s)?|collect(?:s)?|stop(?:s)?|head(?:s)?|go(?:es)?|come(?:s)?|start(?:s)?|bring(?:s)?|arrive(?:s)?|report(?:s)?|be|check(?:s)?\s+in|call(?:s)?|load(?:s)?|take(?:s)?|deliver(?:s)?|drive(?:s)?|wait(?:s)?|park(?:s)?|needs?\s+to|should|will|can|is\s+(?:going|meeting|picking)|you're)"
SCOPE = re.compile(r"\b(?:reminders?|crew (?:notes|instructions)|(?:technician|dispatch|schedule|quick) (?:notes|instructions)|(?:staff|crew|team|tomorrow['’]s) schedules?)\b", re.I)


def matches(text):
    return bool(SCOPE.search(text) and re.search(r"\b(?:" + VERB + r"|prepar(?:e|ing)|getting ready|quick notes|add (?:some |the )?notes)\b", text, re.I)
                and not re.search(r"\b(?:customer|client) reminder\b", text, re.I))


def name_pattern(people):
    names = {"steve", "stephen"}
    for person in people:
        full = person["name"].strip().rstrip(".")
        names.update((full, full.split()[0]))
    aliases = "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))
    return r"(?:" + aliases + r"|(?:tech(?:nician)?\s+(?:one|two|three|four|five|six|seven|eight|\d+)))"


def clauses(text, people):
    name = name_pattern(people)
    subject = name + r"(?:(?:\s*,\s*(?:and\s+)?|\s+and\s+|\s*&\s*)" + name + ")*"
    lead = re.compile(r"(?<![\w'-])(?P<names>" + subject + r")\s*[,]?\s+(?:(?:both|please|each|to)\s+)*(?P<action>" + VERB + r")\b", re.I)
    text = re.sub(r"\b([ap])\.\s*m\.", r"\1m", text, flags=re.I)
    # Each match begins with an explicit subject, so "meet Alfredo at the shop"
    # keeps Alfredo in the instruction to the person who was actually addressed.
    found = list(lead.finditer(text))
    if not found:
        return [], ""
    raw_prefix = text[:found[0].start()].strip(" .,:;")
    # If a name or directive preceding the first recognized subject was missed,
    # do not silently drop it when a later subject can be resolved.
    unknown = re.search(r"(?:^|[.;:]\s*|,\s*)([\w'-]+(?:\s+[\w'-]+)?)\s+(?:" + VERB + r")\b",raw_prefix,re.I)
    if unknown and not re.search(r"\b(?:i|we|moses|let|please|getting)\b",unknown[1],re.I):
        return [], unknown[0].strip(" .,:;")

    prefix = re.split(r"[.!?;:]|,\s*(?:and\s+)?(?=for (?:the )?\w+)", raw_prefix, flags=re.I)[-1].strip()
    target = re.search(r"(?:^|\b(?:notes?|instructions?)\s+)(?:for|on)\s+(?:the\s+)?(.+?)(?:\s+job)?\s*[,]*$", prefix, re.I)
    target = target[1] if target and not calendar.DAY.search(target[1]) else ""
    # Unknown numbered techs are resolved by name. Never infer a technician from roster order.
    if re.search(r"\b(?:" + VERB + r")\b", raw_prefix, re.I) and not SCOPE.search(raw_prefix):
        return [], raw_prefix
    items = []
    for i, hit in enumerate(found):
        end = found[i+1].start() if i+1 < len(found) else len(text)
        note = text[hit.start("action"):end].strip(" .,:;")
        note = re.sub(r"(?:[,;.]\s*)?\b(?:and\s+then|then|and|also)\s*$", "", note, flags=re.I).strip(" .,:;")
        following = re.search(r"[.;]\s*(?:for|on)\s+(?:the\s+)?(.+?)\s*,?$",note,re.I)
        next_target = following[1] if following else ""
        if following:
            note = note[:following.start()].strip()
        # Keep non-directive second sentences with the note, but never fold another
        # person's unrecognized instruction into this technician's reminder.
        ambiguous = re.search(r"(?:[.;]\s*|,\s*(?:and\s+)?|\band\s+)([\w'-]+(?:\s+[\w'-]+)?)\s+(?:" + VERB + r")\b",note,re.I)
        if ambiguous and not re.match(r"^(?:then|please|you|they|we|also)\b",ambiguous[1],re.I):
            return [], ambiguous.group(0).strip(" .,:;")
        for entry in re.split(r"\s*(?:,\s*(?:and\s+)?|\band\b|&)\s*",hit["names"],flags=re.I):
            items.append({"name":entry,"note":note, "target":target})
        if next_target:
            target=next_target
    return items, ""


def spoken_directions(message):
    """Resolve conversational phrasing from the speaker's own words before review."""
    from app.services.pds_conversation_tasks import language_fields
    result = language_fields(
        "Return JSON with directions, one object per explicitly instructed technician and stop. "
        "Each object has name, note, evidence and optional target. Every string must be a contiguous "
        "verbatim quote from the speaker. The evidence clause must include that recipient as the person "
        "being instructed and the complete instruction, including timing and conditions. Include all "
        "directions or return an empty list. Someone to meet is not a recipient unless separately "
        "addressed. Never infer a place, name, job, schedule change, send instruction or approval.",
        message,
    )
    rows = result.get("directions")
    if not isinstance(rows, list) or not 1 <= len(rows) <= 32:
        return []
    directions = []
    for row in rows:
        if not isinstance(row, dict):
            return []
        name, note, evidence, target = (row.get(key, "") for key in ("name", "note", "evidence", "target"))
        if not all(isinstance(value, str) for value in (name, note, evidence, target)):
            return []
        if not (name.strip() and note.strip() and name in evidence and note in evidence
                and evidence in message and target in message):
            return []
        directions.append({"name": name.strip(), "note": note.strip(), "target": target.strip()})
    return directions


def tokens(text):
    return {w for w in re.findall(r"[a-z0-9]+",text.lower()) if w not in {"the","for","at","job","company","inc","and"}}


def find_stops(stops, text, explicit=False):
    text_words=tokens(text)
    numbers=calendar.NUMBER.findall(text)
    if numbers:
        return [s for s in stops if s.number.lstrip("#") in numbers]
    ranked=[(len(tokens(s.customer) & text_words),s) for s in stops]
    best=max((score for score,_ in ranked),default=0)
    named=[s for score,s in ranked if score==best] if best else []
    order=re.search(r"\b(?:first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth) (?:job|stop)\b",text,re.I)
    if order:
        return [s for s in (named or stops) if order[0].split()[0].lower()+" job" in s.slot.lower()]
    return named if named or explicit else stops


def prepare(request, task, message):
    fields=task["fields"]
    people=_people(request)
    roster=reminders.daily_stops(request,fields["day"])
    items=fields["items"]
    pending=next((item for item in items if item.get("waiting")),None)
    if pending:
        wait=pending.pop("waiting")
        if wait=="name":
            pending["name"]=message.strip(" .")
        else:
            options=pending.pop("options")
            number=re.fullmatch(r"(?:option\s+)?(\d+)[.!]?",message.strip(),re.I)
            if number and 1 <= int(number[1]) <= len(options):
                pending["choice"]=options[int(number[1])-1]
            else:
                pending["target"]=message
    plan={}
    lines=[]
    for item in items:
        matched=crew_member(item["name"],people)
        if len(matched)!=1 or matched[0]["id"] not in roster:
            item["waiting"]="name"
            available=[p["name"] for p in people if p["id"] in roster]
            return ask(task,"name",f"Who is assigned to “{item['note']}” on {fields['day']}? On the schedule: "+", ".join(available)+".")
        person=matched[0]
        ident=person["id"]
        stops=roster[ident]
        if item.get("choice"):
            candidates=[s for s in stops if [s.job_id,s.visit_id]==item["choice"]]
        else:
            candidates=find_stops(stops,item["target"] or item["note"],bool(item["target"]))
            if not item["target"]:
                all_stops={ (s.job_id,s.visit_id):s for routes in roster.values() for s in routes }
                named=find_stops(list(all_stops.values()),item["note"],True)
                if named:
                    keys={(s.job_id,s.visit_id) for s in named}
                    candidates=[s for s in candidates if (s.job_id,s.visit_id) in keys]
        if len(candidates)!=1:
            item["waiting"]="visit"
            item["options"]=[[s.job_id,s.visit_id] for s in stops]
            listing="\n".join(f"{i}. {s.slot} · {s.customer} · {s.number}" for i,s in enumerate(stops,1))
            task["choices"]=[{"label":f"{s.customer} {s.number}", "text":str(i)} for i,s in enumerate(stops,1)]
            item.pop("choice",None)
            return ask(task,"visit",f"Which stop is {person['name']}'s instruction for?\n{item['note']}\n{listing}")
        stop=candidates[0]
        item["choice"]=[stop.job_id,stop.visit_id]
        key=(stop.job_id,stop.visit_id)
        if key not in plan:
            job=request.app.state.calendar_store.get_job(stop.job_id)
            if not job:
                raise HTTPException(409,"The job changed. Review the schedule again.")
            existing=next((v for v in [primary_visit(job),*job.get("schedule_visits",[])] if v["id"]==stop.visit_id),None)
            if not existing or existing["date"]!=fields["day"]:
                raise HTTPException(409,"The visit moved. Review the schedule again.")
            plan[key]={"job":stop.job_id,"customer":stop.customer,"visit":stop.visit_id,"expected":existing,
                       "notes":dict(existing.get("technician_notes",{}))}
        row=plan[key]
        old=row["notes"].get(ident,"")
        note=item["note"]
        if note not in old.splitlines():
            row["notes"][ident]="\n".join(filter(None,(old,note)))
        if len(row["notes"][ident])>600:
            raise ValueError(f"Shorten the instructions for {person['name']} to 600 characters for this stop.")
        lines.append(f"{person['name']} · {stop.customer} {stop.number} · {note}")
    fields["plan"]=list(plan.values())
    fields["phase"]="save"
    return review(task,"Save these visit notes for "+fields["day"]+"?\n"+"\n".join(lines))


def advance(request, task, message, confirm):
    reminders.guard(request)
    fields=task["fields"]
    if confirm and fields.get("phase")=="save":
        actor=request.state.auth_user
        request.app.state.calendar_store.save_reminder_notes(fields["plan"], {
            "last_modified_by":actor["id"],"last_modified_by_name":actor.get("name","")})
        fields.update(phase="send",items=[])
        task["notes_saved"]=True
        return "Visit notes saved. "+reminders.conversation(request,task,"",False)
    if confirm and fields.get("phase")=="send":
        result=reminders.conversation(request,task,message,True)
        task["finished"]=True
        return result
    if re.search(r"\b(?:send|email|text|remind)\b[^.;]{0,65}\b(?:only|except|excluding)\b|\bonly (?:email|text|send|remind)\b",message,re.I):
        fields["audience_pending"]=message
        return ask(task,"audience","This chat prepares the whole scheduled team's reminders. Say “whole team” to continue, or choose specific recipients in Weekly Dispatch.")
    if fields.get("audience_pending"):
        if not re.search(r"\b(?:whole team|everyone|all scheduled)\b",message,re.I):
            return ask(task,"audience","Send to the whole scheduled team, or cancel?")
        message=fields.pop("audience_pending")
    if task.get("wait") in {"visit","name"} and fields.get("items"):
        return prepare(request,task,message)
    words=message
    if calendar.DAY.search(message):
        day=calendar.day_from(message)
        if not day:
            return ask(task,"day","Which single dispatch date are these reminders for?")
        fields["day"]=day
    if re.search(r"\b(?:both channels|emails?\s*(?:and|plus|&|\+)\s*(?:texts?|sms)|(?:texts?|sms)\s*(?:and|plus|&|\+)\s*emails?)\b",message,re.I):
        fields["channels"]=["email","sms"]
    elif re.search(r"\b(?:texts?|sms)\b",message,re.I):
        fields["channels"]=["sms"]
    elif re.search(r"\be-?mails?\b",message,re.I):
        fields["channels"]=["email"]
    if not fields.get("day"):
        fields["undated"]=message
        return ask(task,"day","Which day are the technicians scheduled?")
    if fields.get("undated"):
        words=fields.pop("undated")+"; "+message
    people=_people(request)
    items, unclear=clauses(words,people)
    if unclear:
        return ask(task,"instructions","I couldn’t assign every instruction. Please give the instructions again with the scheduled names. I got stuck at “"+unclear+"”.")
    if not items and fields.get("phase") != "send" and (not fields.get("items") or task.get("wait") == "instructions"):
        items=spoken_directions(words)
    if items:
        if fields.get("phase")=="save" and fields.get("items"):
            # A new direction for the same recipient/stop supersedes the unapproved draft.
            keys={(i["name"].casefold(),i["target"].casefold()) for i in items}
            fields["items"]=[i for i in fields["items"] if (i["name"].casefold(),i["target"].casefold()) not in keys]+items
        else:
            fields["items"]=items
        return prepare(request,task,"")
    if fields.get("phase")=="send" or re.search(r"\b(?:preview|review|show (?:me )?(?:the )?messages)\b",message,re.I) and not fields.get("items"):
        fields["phase"]="send"
        return reminders.conversation(request,task,"",False)
    if fields.get("items") and re.fullmatch(r"(?:review|preview)(?: the notes)?[.! ]*",message,re.I):
        return prepare(request,task,"")
    return ask(task,"instructions","Give me the technician names and what each should do. Include the customer or stop when someone has several jobs.")
