"""Build a reviewed dispatch day from office dictation using the weekly scheduler's visit fields."""
import re
from collections import defaultdict

from fastapi import HTTPException
from app.routers import pds_scheduling as scheduling
from app.services import moses_dispatch_request as dispatch
from app.services import moses_reminder_notes as notes
from app.services import moses_schedule_lookup as dates
from app.services import pds_crew_reminders as reminders
from app.services.job_history import editor_fields
from app.services.moses_visit_tasks import crew_member
from app.services.pds_conversation_tasks import ask, language_fields, review
from app.services.pds_visit_slot import ORDINALS, open_work_bucket, primary_visit

CARDINALS = "one two three four five six seven eight nine ten".split()
RANKS = {**dispatch.STOP_NUMBERS, **dict(zip(CARDINALS, range(1,11)))}
RANK = "(?:"+"|".join(RANKS)+r"|[1-9]\d?)"
SLOT = rf"(?:{RANK}\s+(?:job|stop)|(?:job|stop)\s+(?:number\s+|#\s*)?{RANK})"
SLOT_RE = re.compile(r"\b"+SLOT+r"\b",re.I)
DATE = dates.DAY.pattern
DAY_WORD = r"(?:today|tomorrow|next \w+|this \w+|monday|tuesday|wednesday|thursday|friday|saturday|sunday|\d{4}-\d{2}-\d{2})"
BOARD = re.compile(r"\b(?:set(?:ting)?(?: up)?|build(?:ing)?|plan(?:ning)?|lay(?:ing)? out|put(?:ting)? together|work(?:ing)? (?:up|on)|organize|arrange|map(?:ping)? out|sort(?:ing)? out|work(?:ing)? through|walk(?:ing)? through|go(?:ing)? over)\s+(?:(?:the|our|my|a)\s+)?(?:(?:"+DAY_WORD+r")['’]s?\s+)?(?:crew |dispatch |weekly |techs?['’]? )?(?:schedule|board|routes?)\b",re.I)
SEND = re.compile(r"\b(?:send(?: out)?|prepare|preview|draft|get ready|email|text)\s+(?:(?:all|the|their|our|crew|staff|team|techs?|technician|schedule|tomorrow['’]s)\s+)*(?:reminders?|emails?(?: and texts?)?|texts?(?: and emails?)?|schedules?|itineraries)\b",re.I)
TIME = re.compile(r"\b(?:at|by|@)\s*(1[0-2]|0?[1-9])(?::([0-5]\d))?\s*([ap])\.?m\.?\b",re.I)
FINISHED={"done","invoiced","cancelled","canceled","complete","complete/quote","to be invoiced"}
REVIEW = re.compile(r"(?:please )?(?:review|preview|show|check|refresh)(?: (?:me |the |my )?(?:board|schedule|plan|changes))?[.! ]*",re.I)
NEGATED = re.compile(r"\b(?:what if|how (?:do|would|can) (?:i|we)|unless|only if|instead of|if we|if they|if the)\b",re.I)


# Spoken planning turns can name a crew before the dispatcher names their stop.
PAIR = re.compile(r"(?:pair(?: up)?|put|group|team up)\s+(.+?)\s+(?:together|as a crew)|(.+?)\s+(?:are |will be |should be |can |are going to )?(?:working|work|ride|riding|team up|paired|teamed up)\s+together", re.I)
SHARED_NOTE = re.compile(r"(?:their (?:crew )?note(?: to send them)?(?: is)?|(?:the )?note for (?:them|both)(?: is)?|(?:please )?(?:tell|remind) (?:them|both)(?: to)?|crew note)\s*[:,]?\s+(.+)", re.I)
COVERAGE = re.compile(r"\b(?:who(?:['’]s| is| else| have we)? (?:still |left |is )?(?:open|free|available|missing|unassigned|unbooked|left|out)|who (?:haven.t|didn.t) we (?:schedule|book)|what(?:['’]s| is)? (?:still |already )?(?:scheduled|open|left|booked|missing)|what (?:else )?(?:needs|still needs) (?:to be )?schedul|(?:check|show|review) (?:me )?(?:the |our )?(?:coverage|gaps))",re.I)
NEXT_ROW = re.compile(r"(?:ok(?:ay)?[, ]*)?(?:(?:that(?:['’]s| is)|this (?:one|crew) is) (?:ready|good|set|done)[,. ]*)?(?:let['’]s )?(?:move on(?: down the line)?|(?:go )?on to the next(?: one| crew| job)?|next (?:crew|job|one)|that(?:['’]s| is) ready)[.! ]*",re.I)


def coverage(request, day, people, plan=(), task=None, *, counts=None):
    from app.services.pds_roles import FIELD_ROLES
    from app.services.pds_visit_slot import awaits_crew
    jobs=request.app.state.calendar_store.list_jobs()
    touched={(row["job"],row["visit"]) for row in plan}
    booked=set()
    schedule=[]
    open_jobs=[]
    names={p["id"]:p["name"] for p in people}
    for job,visit in occurrences(jobs):
        if (job["id"],visit["id"]) in touched:
            continue
        ref=f"#{job.get('job_number') or job['id']} {job.get('customer','')}"
        if visit["id"]=="primary" and open_work_bucket(job):
            open_jobs.append(ref)
            continue
        if visit["date"]==day:
            ids=visit.get("employee_ids") or []
            if ids and not (visit["id"]=="primary" and job.get("assignment_tentative")):
                booked.update(ids)
                schedule.append(ref+" ("+", ".join(names.get(i,i) for i in ids)+")")
            elif awaits_crew(job) or visit["id"]!="primary" or visit.get("order") or visit.get("time") or job.get("assignment_tentative") or str(job.get("status","")).casefold()=="scheduled":
                open_jobs.append(ref)
        elif visit["id"]=="primary" and awaits_crew(job):
            open_jobs.append(ref)
    for row in plan:
        booked.update(row["fields"]["employee_ids"])
    off={}
    for record in request.app.state.timeoff_store.list_items(calendar_range=(day,day)):
        if record.get("status") not in {"approved","pending"} or not record.get("start_date","")<=day<=(record.get("end_date") or record.get("start_date","")):
            continue
        reason=record.get("reason") or "time off"
        if record.get("status")=="pending":
            reason+=" pending"
        off[(record.get("employee_id") or "",record.get("employee_name","").casefold())]=reason
    available=[]; away=[]
    for person in people:
        if person.get("role") not in FIELD_ROLES:
            continue
        reasons={reason for (ident,name),reason in off.items() if (ident==person["id"] if ident else name==person["name"].casefold())}
        if reasons:
            away.append(person["name"]+" ("+", ".join(sorted(reasons))+")")
        elif person["id"] not in booked:
            available.append(person["name"])
    if counts is not None:
        tentative = {person for job,visit in occurrences(jobs) if visit.get("date")==day
                     and visit.get("id")=="primary" and job.get("assignment_tentative")
                     for person in visit.get("employee_ids", [])}
        counts["unassigned"] = sum(name not in {names.get(p) for p in tentative} for name in set(available))
        counts["unplaced_visits"] = sum(1 for job,visit in occurrences(jobs) if visit.get("date")==day
                                       and not visit.get("employee_ids") and (visit.get("id")!="primary" or not open_work_bucket(job)))
        counts["field_staff"] = sum(p.get("role") in FIELD_ROLES for p in people)
    def listing(title,entries):
        shown=entries[:20]
        return title+": "+(", ".join(shown) if shown else "none")+(f" (+{len(entries)-20} more)" if len(entries)>20 else "")
    full = "\n".join([listing("Already scheduled",schedule),listing("Needs scheduling",open_jobs),
                      listing("Field staff without a stop or recorded leave",available),listing("Recorded leave",away)])
    if task is not None:
        groups = (("Scheduled",schedule), ("Needs scheduling",open_jobs),
                  ("Available field staff",available), ("Recorded leave",away))
        task["board_groups"] = [{"title":title, "items":items} for title,items in groups if items]
        task["board_summary"] = [full, f"{day} · {len(schedule)} scheduled · {len(open_jobs)} need scheduling · {len(available)} available staff."]
    return full


def matches(message):
    message=spoken_words(message)
    if NEGATED.search(message) or re.match(r"^(?:who|when|is|show|what(?:'s| is)|how many)\b",message,re.I):
        return False
    board=BOARD.search(message)
    outreach=re.search(r"\b(?:update|notify|tell|email|text|inform|message) (?:the |our |this |that )?(?:customer|client|contact)\b",message,re.I)
    if outreach and (not board or outreach.start()<board.start()):
        return False
    if board:
        return True
    if not SLOT_RE.search(message):
        return False
    assigned = re.search(SLOT+r"\s+(?:for|is|at|with)\b|\b(?:assign|put(?! together)|book|schedule)\b[^.;]{1,100}\b(?:to|on|for)\b",message,re.I)
    return bool(assigned and (SEND.search(message) or len(SLOT_RE.findall(message))>1 or
                              re.search(r"\bschedule for\b|\b(?:tomorrow|today)['’]s schedule\b",message,re.I)))


def clock(text):
    found=TIME.search(text)
    if not found:
        return "",text
    hour=int(found[1])%12+(12 if found[3].lower()=="p" else 0)
    return f"{hour:02}:{int(found[2] or 0):02}", (text[:found.start()]+" "+text[found.end():]).strip(" ,.")


def rank(slot):
    token=next(t for t in re.findall(r"[a-z0-9]+",slot.lower()) if t not in {"job","stop","number"})
    return str(RANKS[token] if token in RANKS else int(token))


def people_words(text):
    text=re.sub(r"^(?:the crew of|both|the technicians|technicians)\s+","",text,flags=re.I)
    who=re.fullmatch(r"tech(?:nician)?s?\s+([a-z]|[1-9]\d?|"+'|'.join(notes.NUMBER_WORDS)+r")\s+(?:and|&)\s+(?:tech(?:nician)?\s+)?([a-z]|[1-9]\d?|"+'|'.join(notes.NUMBER_WORDS)+r")",text,re.I)
    if who:
        return ["Tech "+who[1],"Tech "+who[2]]
    return [w.strip(" .,:") for w in re.split(r"\s*(?:,\s*(?:and\s+)?|\band\b|&|/)\s*",text) if w.strip(" .,:")]


def assignment(line):
    # Extract the visit time only from the assignment. Times in personal notes are instructions.
    if len(list(TIME.finditer(line)))>1 or len(SLOT_RE.findall(line))>1:
        return None
    when,words=clock(line)
    if re.search(r"\b(?:at|by|around)\s+\d+(?::\d{2})?\b",words,re.I):
        return None
    source_match=re.search(r"\b(?:currently\s+(?:scheduled\s+)?(?:on|for)|from|that's on|that is on)\s+("+DATE+r")",words,re.I)
    source=dates.day_from(source_match[1]) if source_match else ""
    if source_match:
        words=(words[:source_match.start()]+words[source_match.end():]).strip(" ,.")
    words=re.sub(r"^(?:(?:and )?then|and|also|please)\s+","",words,flags=re.I)
    slot=r"(?P<slot>"+SLOT+r")"
    crew=r"(?P<crew>.+?)"
    site=r"(?P<site>.+?)"
    patterns=[
        r"(?:for\s+)?"+crew+r"\s*[,;:]?\s+(?:start(?:s)? (?:out |off )?at|start(?:s)? with|head(?:s)? to)\s+"+site+r"\s+(?:as|for) (?:their |the )?"+slot,
        crew+r"\s+(?:are|will be|are going to be) on\s+"+site+r"\s+(?:as|for) (?:their |the )?"+slot,
        site+r"\s+(?:is|will be)\s+(?:their|the|our)\s+"+slot,
        r"(?:they(?:['’]ll| will)?|both of them)\s+(?:go to|head to|start at)\s+"+site+r"\s+(?:for |as )?(?:their |the )?"+slot,
        slot+r"\s+for\s+"+crew+r"\s*(?:[,;:]|\s+(?:is|will be|at))\s*"+site,
        slot+r"\s*(?:is|at|:)\s+"+site+r"\s+(?:with|for)\s+"+crew,
        r"(?:for\s+)?"+crew+r"(?:['’]s)?\s*,?\s+(?:(?:their|his|her|have|take|do|start with)\s+)?"+slot+r"\s*(?:is|will be|at|:|,)\s*"+site,
        site+r"\s+(?:is|as)\s+(?:the |their )?"+slot+r"\s+(?:for|with)\s+"+crew,
        r"(?:assign|send|schedule|put|book)\s+"+crew+r"\s+(?:at|to|on|for)\s+"+site+r"\s*,?\s+(?:(?:as|for)\s+)?(?:(?:the|their)\s+)?"+slot,
        r"(?:assign|schedule|put|book)\s+"+site+r"\s+(?:with|to)\s+"+crew+r"\s*,?\s+(?:(?:as|for)\s+)?(?:(?:the|their)\s+)?"+slot,
        r"(?:(?:their|his|her)\s+)?"+slot+r"\s+(?:is|at|will be)\s+"+site,
    ]
    for pattern in patterns:
        m=re.fullmatch(pattern,words.strip(" ,."),re.I)
        if m:
            raw=m.groupdict().get("crew") or "same crew"
            if re.search(r"\b(?:not|don't|except|unless|maybe|might|actually|instead|possibly)\b",words,re.I):
                return None
            return {"type":"visit","site":m["site"].strip(" ,."),"crew":people_words(raw),
                    "order":rank(m["slot"]),"time":when,"source_day":source}
    return None


def semantic_line(line):
    # The interpreter can identify fields. Names, ticket selectors, times, notes and stops must
    # point back to the actual utterance and are resolved against server records before review.
    result=language_fields("Extract exactly ONE dispatch assignment from this line. Return JSON with site, crew (array of names), "
        "slot (stop order), clock (exact time expression including at/by if present), source (original visit day if specified). "
        "All nonempty values must be verbatim excerpts. Do not omit conditions, instructions, other assignments or recipients. "
        "Return {} if it contains additional actions, unsupported conditions, no crew or no job. Never infer a person, date or approval.",line)
    if not isinstance(result,dict) or not isinstance(result.get("crew"),list):
        return None
    site=result.get("site"); crew=result["crew"]; slot=result.get("slot","")
    timing=result.get("clock","");source=result.get("source","")
    if not (1<=len(crew)<=30 and site and slot and all(isinstance(v,str) and v in line for v in [site,*crew,slot,timing,source]) and
            all(v.strip() for v in crew) and SLOT_RE.fullmatch(slot)):
        return None
    tm=clock(timing)[0] if timing else ""
    source_day=dates.day_from(source) if source else ""
    if timing and not tm or source and not source_day:
        return None
    if len(SLOT_RE.findall(line))!=1 or re.search(r"\b(?:note|meet|pick up|shop|unless|except|instead|actually|maybe|might|only if|do not|don't)\b",line,re.I):
        return None
    return dict(type="visit",site=site,crew=crew,order=rank(slot),time=tm,source_day=source_day)


def split_lines(message):
    text=re.sub(r"\b([ap])\.\s*m\.",r"\1m",message,flags=re.I)
    text=re.sub(r"\b(Co|Inc|Jr)\.(?=\s*(?:,|and|at|with|for|$))",r"\1",text,flags=re.I)
    # A stop followed by 'for' starts a new row even when speech recognition omits punctuation.
    text=re.sub(r"(?:[,;:]\s*|\s+(?:and (?:then )?|then ))(?=(?:"+SLOT+r")\s+for\b)",". ",text,flags=re.I)
    return [s.strip(" ,:.") for s in re.split(r"[;!?]+|\.(?:\s+|$)",text) if s.strip(" ,:.")]


def interpret(line, people):
    if NEGATED.search(line) or re.search(r"\b(?:maybe|might|actually|or else|hold (?:on|off))\b",line,re.I):
        return None
    row=assignment(line)
    if row:
        return [row]
    shared=re.fullmatch(r"(?:whole crew|crew note|both techs|everyone on (?:this|that) (?:job|stop))\s*[:,]\s*(.+)",line,re.I)
    if shared:
        return [dict(type="note",name="",note=shared[1],target="")]
    # Parsing notes independently of the live roster allows directions for today's unassigned tickets.
    rows,unclear=notes.clauses(line,people)
    if rows and not unclear:
        for item in rows:
            referred=re.search(r"\b(?:his|her|their|your)\s+("+SLOT+r")\b",item["note"],re.I)
            if referred and not item["target"]:
                item["target"]=referred[1]
        return [dict(type="note",**item) for item in rows]
    row=semantic_line(line)
    return [row] if row else None


def job_signature(job):
    return [job.get(k) for k in ("customer","address","job_number","kind","status","source","assignment_tentative",
                                  "planned_employee_ids","planned_employee_id","scheduled_date","scheduled_time","stop_order")]


def occurrences(jobs):
    for j in jobs:
        if str(j.get("source","")).upper().startswith("LEGACY") or str(j.get("status","")).casefold() in FINISHED:
            continue
        for visit in [primary_visit(j),*j.get("schedule_visits",[])]:
            yield j,visit


def conflicts(jobs,day,plan):
    """Fingerprint competing stops and exact-time overlaps against the proposed assignments."""
    touched={(r["job"],r["visit"]) for r in plan}
    occupied=defaultdict(list)
    for j,v in occurrences(jobs):
        if v["id"]=="primary" and open_work_bucket(j):
            continue
        if (j["id"],v["id"]) not in touched and v["date"]==day and not (v["id"]=="primary" and j.get("assignment_tentative")):
            for person in v["employee_ids"]:
                occupied[person].append((v.get("order"),v.get("time"),j.get("job_number") or j["id"]))
    result=set()
    for row in plan:
        f=row["fields"]
        for person in f["employee_ids"]:
            for order,time,other in occupied[person]:
                if (f["order"] and f["order"]==order) or (f["time"] and f["time"]==time):
                    result.add((person, *sorted([str(other),row["number"]])))
            occupied[person].append((f["order"],f["time"],row["number"]))
    return [list(entry) for entry in sorted(result)]


def candidates(jobs,row,day):
    options=list(occurrences(jobs))
    if row.get("choice"):
        return [(j,v) for j,v in options if [j["id"],v["id"]] == row["choice"]]
    num=dates.NUMBER.search(row["site"])
    if num:
        # A ticket number accompanied by another condition or a second number needs clarification.
        if len(list(dates.NUMBER.finditer(row["site"])))!=1 or re.search(r"\b(?:unless|except|maybe|might|actually|instead|only if|but|then|meet|pick up|shop|don't|do not)\b",row["site"],re.I):
            return []
        options=[(j,v) for j,v in options if str(j.get("job_number"))==num[1]]
        qualifier=(row["site"][:num.start()]+" "+row["site"][num.end():]).strip(" #,().:-")
        qualifier=re.sub(r"\b(?:job|ticket|number|no)\b"," ",qualifier,flags=re.I).strip(" #,().:-")
        if qualifier:
            filtered=dispatch.site_candidates([dict(id=j["id"],customer=j.get("customer",""),address=j.get("address","")) for j,v in options],qualifier)
            allowed={j["id"] for j in filtered}
            options=[(j,v) for j,v in options if j["id"] in allowed]
    else:
        pool=[dict(customer=j.get("customer",""),address=j.get("address",""),id=j["id"]) for j,v in options]
        ids={j["id"] for j in dispatch.site_candidates(pool,re.sub(r"\s+(?:job|ticket|visit)$","",row["site"],flags=re.I))}
        options=[(j,v) for j,v in options if j["id"] in ids]
    if row.get("source_day"):
        return [(j,v) for j,v in options if v["date"]==row["source_day"]]
    same=[pair for pair in options if pair[1]["date"]==day]
    return same or options


def absence_warnings(request,day,names,plan):
    staff={p for row in plan for p in row["fields"]["employee_ids"]}
    records=request.app.state.timeoff_store.list_items(status="approved",limit=5000)
    off={r["employee_name"].casefold() for r in records if r.get("start_date","")<=day<=str(r.get("end_date") or r.get("start_date",""))}
    return sorted(names[p] for p in staff if names[p].casefold() in off)


def review_board(request,task):
    f=task["fields"]; day=f["day"]
    jobs=request.app.state.calendar_store.list_jobs()
    people=scheduling._people(request); names={p["id"]:p["name"] for p in people}
    from app.services.moses_ticket_cards import job_card, present
    ticket_cards=[]
    plan=[]; summaries=[]; note_ops=[]
    visited=set()
    for n,op in enumerate(f["ops"]):
        if op["type"]=="note":
            note_ops.append((op,len(plan)-1,n))
            continue
        if not op.get("order") and not op.get("optional_order"):
            f["pending"]={"field":"stop_order","op":n}
            return ask(task,"board_field","Which stop should "+op["site"]+" be for "+", ".join(op["crew"])+"?")
        if op.get("order") and not 1<=int(op["order"])<=99:
            raise ValueError("Choose a stop between 1 and 99.")
        workers=op["crew"]
        if [w.casefold() for w in workers] in (["same crew"],["their"],["his"],["her"],["them"],["both of them"],["they"]):
            workers=plan[-1]["fields"]["employee_ids"] if plan else []
            ids=list(workers)
        else:
            ids=[]
            for raw in workers:
                who=f.setdefault("aliases",{}).get(raw.casefold(),raw)
                matches=crew_member(who,people)
                if len(matches)!=1:
                    f["pending"]={"field":"person","key":raw}
                    return ask(task,"board_field",f"Who is “{raw}” on the roster for {op['site']}? I kept the rest of your board.")
                ids.append(matches[0]["id"])
        if not ids:
            f["pending"]={"field":"crew","op":n}
            return ask(task,"board_field","Who should work "+op["site"]+"?")
        options=candidates(jobs,op,day)
        if len(options)!=1:
            f["pending"]={"field":"site","op":n,"options":[[j["id"],v["id"]] for j,v in options]}
            task["choices"]=[dict(text=str(i),label=f"#{j['job_number']} · {v['date']} · {j['customer']}") for i,(j,v) in enumerate(options[:12],1)]
            labels="\n".join(f"{i}. #{j['job_number']} · {j['customer']} · {j.get('address','')} · {v['date']}" for i,(j,v) in enumerate(options[:12],1))
            return ask(task,"board_field",(f"Which visit for {op['site']}?\n{labels}" if options else f"I couldn’t find an open visit for {op['site']}. What is its job number or customer?"))
        j,v=options[0]
        key=j["id"]
        if key in visited:
            f["pending"]={"field":"duplicate","op":n}
            return ask(task,"board_field",f"#{j['job_number']} appears twice for {day}. Say “skip this row” to drop the second assignment and its following notes.")
        siblings=[primary_visit(j),*j.get("schedule_visits",[])]
        if any(other["id"]!=v["id"] and other["date"]==day for other in siblings):
            f["pending"]={"field":"site","op":n,"options":[]}
            return ask(task,"board_field",f"#{j['job_number']} already has a different visit on {day}. Which job or existing visit should I use?")
        visited.add(key)
        ids=list(dict.fromkeys(ids))
        desired=dict(date=day,employee_ids=ids,order=op["order"],time=op.get("time") or v["time"],
                     technician_notes={k:n for k,n in v.get("technician_notes",{}).items() if k in ids and v["date"]==day},
                     crew_note=v.get("crew_note","") if v["date"]==day else "")
        unplaced = v["id"] == "primary" and bool(open_work_bucket(j))
        plan.append(dict(from_open_work=unplaced,job=j["id"],visit=v["id"],number=str(j["job_number"]),signature=job_signature(j),expected=v,fields=desired,op=n))
        previous=", ".join(names.get(i,i) for i in v["employee_ids"])
        crew=", ".join(names[i] for i in ids)
        text=f"#{j['job_number']} · {j['customer']} · {j.get('address') or 'address unrecorded'}\n"
        position = int(op.get("order") or 0)
        slot = ORDINALS[position-1]+" job" if 1<=position<=10 else f"Stop {position}" if position else "Open stop order"
        text+=f"{slot} · {crew}"
        if desired["time"]:
            text+=" · "+desired["time"]
        if unplaced and op.get("ticket_lookup"):
            text+=" · From Open Work to "+day
        elif v["date"]!=day:
            text+=" · Move from "+(v["date"] or "undated")+" to "+day
        if previous and set(v["employee_ids"])!=set(ids):
            text+=" · Previous crew: "+previous
        ticket=job_card(j,v,names)
        ticket.update(source="Proposed visit",date=day,crew=[names[i] for i in ids],visit_label=" · ".join(filter(None,[slot,desired["time"]])),
                      previous_date=v["date"] if not unplaced and v["date"]!=day else "",origin="Open Work" if unplaced else "")
        ticket_cards.append(ticket)
        summaries.append([text])
    if not plan:
        crew=f.get("current_crew") or []
        question="Which job is first for "+", ".join(crew)+"?" if crew else "Which job is first, and who should be on it?"
        return ask(task,"board_more",coverage(request,day,people,task=task)+"\n"+question)
    for op,preceding,n in note_ops:
        who=op.get("name","")
        matches=crew_member(f.get("aliases",{}).get(who.casefold(),who),people) if who else []
        if who and len(matches)!=1:
            f["pending"]={"field":"person","key":who}
            return ask(task,"board_field",f"Who should receive “{op['note']}”?")
        ident=matches[0]["id"] if who else ""
        choices=[i for i,row in enumerate(plan) if not ident or ident in row["fields"]["employee_ids"]]
        if op.get("target"):
            lookup=op["target"]
            slot=SLOT_RE.search(lookup)
            if slot:
                choices=[i for i in choices if plan[i]["fields"]["order"]==rank(slot[0])]
            else:
                hits={j["id"] for j,v in candidates(jobs,{"site":lookup},day)}
                choices=[i for i in choices if plan[i]["job"] in hits]
        if "row_job" in op:
            choices=[i for i in choices if plan[i]["job"]==op["row_job"]]
        elif preceding in choices and not op.get("target"):
            choices=[preceding]
        if len(choices)!=1:
            f["pending"]={"field":"note_stop","op":n,"rows":[plan[i]["job"] for i in choices]}
            listing="\n".join(f"{k}. #{plan[i]['number']} · {plan[i]['signature'][0]}" for k,i in enumerate(choices,1))
            if choices:
                task["choices"]=[dict(label="Job #"+plan[i]["number"],text=str(k)) for k,i in enumerate(choices,1)]
            return ask(task,"board_field",f"Which proposed stop should get “{op['note']}”?\n"+(listing or "That person has no matching assignment. Give the corrected instruction or say “skip this note”."))
        i=choices[0]; target=plan[i]["fields"]
        old=target["technician_notes"].get(ident,"") if ident else target["crew_note"]
        note=op["note"].strip()
        combined=old if note in old.splitlines() else "\n".join(filter(None,[old,note]))
        if len(combined)>600:
            f["pending"]={"field":"note_stop","op":n,"rows":[]}
            return ask(task,"board_field","The note exceeds 600 characters. Give a shorter instruction or skip this note.")
        if ident:
            target["technician_notes"][ident]=combined
        else:
            target["crew_note"]=combined
        summaries[i].append((names[ident] if ident else "Whole crew")+": "+note)
    warnings=conflicts(jobs,day,plan)
    off=absence_warnings(request,day,names,plan)
    f.update(plan=plan,conflicts=warnings,off=off,phase="save")
    summary=(f"{len(plan)} visits · {len({p for row in plan for p in row['fields']['employee_ids']})} technicians\n" if len(plan)>=4 else "")
    summary+="\n".join(f"{i}. "+"\n".join(lines) for i,lines in enumerate(summaries,1))
    for ident,a,b in warnings:
        summary+=f"\nCheck overlap: {names.get(ident,ident)} on #{a} and #{b}."
    for name in off:
        summary+=f"\nApproved time off: {name}."
    if f.get("remind") and not f.get("limited_audience"):
        summary+="\nAfter saving, review individual "+("email and text" if len(f["channels"])==2 else "text" if f["channels"]==["sms"] else "email")+" reminders."
    if f.get("limited_audience"):
        summary+="\nSelect the individual recipients in Weekly Dispatch after saving."
    for ticket,row in zip(ticket_cards,plan):
        details=row["fields"]
        ticket["instructions"]=[line for line in [details.get("crew_note",""), *[names.get(k,k)+": "+v for k,v in details.get("technician_notes",{}).items()]] if line]
    banner=["Save the schedule for "+day+"?", *[s for s in summary.splitlines() if s.startswith(("Check overlap:","Approved time off:","After saving,","Select the individual"))]]
    present(task,"\n".join(banner),ticket_cards)
    task["ticket_view"]["coverage"]=coverage(request,day,people,plan)
    return review(task,"Save the schedule for "+day+"?\n"+summary+"\n"+coverage(request,day,people,plan))


def spoken_words(text):
    """Clean speech hesitations for interpretation, keeping names, job numbers and negatives."""
    def clean_fragment(fragment):
        fragment=re.sub(r"\b(?:um+|uh+|erm+|you know)\b\s*,?\s*", " ", fragment, flags=re.I)
        fragment=re.sub(r"\b(?:fuckin[g']?|freaking|damn)\s+(?=(?:set|build|schedule|first|second|third|shop|job|reminders?)\b)", "", fragment, flags=re.I)
        fragment=re.sub(r"\b(i|we|the|to|for|at|and|let's|job|schedule|first|second|third)(?:[ ,–—-]+\1\b)+",r"\1",fragment,flags=re.I)
        # Correct only two alternatives of the same kind. "Don't" and "maybe" remain meaningful.
        for unit in (SLOT,DATE,TIME.pattern):
            fragment=re.sub(r"(?:"+unit+r")\s*[,—–-]*\s*(?:no[, ]+|sorry[, ]+|actually[, ]+|i mean[, ]+)(?:(?:actually|make (?:it|that))[, ]+)*(?P<new>"+unit+r")",lambda m:m["new"],fragment,flags=re.I)
        return " ".join(fragment.split())
    chunks=re.split(r'("[^"]*"|“[^”]*”)',text)
    return " ".join(part if i%2 else clean_fragment(part) for i,part in enumerate(chunks)).strip()


def add_instructions(fields, message, people):
    message=spoken_words(message)
    message=dates.weekday_phrasing(message)
    # Break at a new addressed instruction, even with dictation's run-on punctuation.
    shorthand=re.findall(r"\btech [a-z]\b",message,re.I)
    speakers=[*people,*({"name":name} for name in shorthand)]
    name=notes.name_pattern(speakers)
    # A crew change in a continuous dictation must start a new group before its stops and notes.
    separator = r"(?:\s*[,;]\s*|\s+)(?:(?:and\s+)?then\s+|and\s+)?"
    crew = name + r"(?:\s*(?:&|/|\band\b)\s*" + name + r")*"
    pair = name + r"(?:\s*(?:&|/|\band\b)\s*" + name + r")+"
    header = (r"(?P<header>(?:pair(?: up)?|group|team up|put)\s+" + crew + r"\s+(?:together|as a crew)|" +
              pair + r"\s+(?:(?:are|will be|are going to be)\s+)?(?:working|riding|paired|teamed up)\s+together)"
              r"(?=\s|[.,;]|$)")
    if not re.search(r"\b(?:if|unless|don['’]t|do not|maybe|might)\b", message, re.I):
        message = re.sub(separator + r"(?:(?:next crew|next team|next up|after that)\s*[:,]?\s*)?" + header,
                         lambda m: ". " + m["header"], message, flags=re.I)
        message = re.sub(separator + r"(?=(?:their|his|her)\s+(?:" + SLOT + r"\s+(?:is|at|will be)|(?:crew )?note (?:is|to send them is))\b)", ". ", message, flags=re.I)
    message=re.sub(r"(?:,\s*(?:and (?:then )?)?|\s+and then\s+)(?="+name+r"\s*,?\s+(?:"+notes.VERB+r")\b)",". ",message,flags=re.I)
    message=re.sub(r"\s+(?:and (?:then )?|then )(?=(?:their |his |her )?"+SLOT+r"\s+(?:is|at|for|will be)\b)",". ",message,flags=re.I)
    message=re.sub(r"(?:[,;:]\s*|\s+and (?:then )?)(?=(?:send(?: out)?|preview|prepare|draft)\s+(?:(?:the|their|crew)\s+)*(?:reminders?|schedule emails?)\b)",". ",message,flags=re.I)
    message=re.sub(r"[,;]\s*(?:and\s+)?(?=(?:their (?:crew )?note|(?:please )?(?:tell|remind) them|(?:their |the )?(?:first|second|third|next) (?:job|stop))\b)",". ",message,flags=re.I)
    for line in split_lines(message):
        line=re.sub(r"^(?:(?:alright|all right|okay|ok|hey|moses|so|like|please)\b[, ]*)+","",line,flags=re.I)
        if not line:
            continue
        leading_day=re.match(r"^("+DATE+r")\s*[,;:]\s*(.+)",line,re.I)
        if leading_day:
            fields["day"]=dates.day_from(leading_day[1])
            line=leading_day[2]
        if re.fullmatch(r"(?:no reminders(?: today)?|(?:do not|don't) send (?:the |any )?(?:emails?|reminders?|texts?)(?: yet)?)",line,re.I):
            fields.update(no_send=True,remind=False)
            continue
        header=BOARD.search(line) or re.search(r"\b(?:the )?schedule for\s+"+DATE+r"|"+DATE+r"['’]s schedule\b",line,re.I)
        if header and (SLOT_RE.search(line[:header.start()]) or dates.NUMBER.search(line[:header.start()])):
            header=None
        if header and not re.search(r"\b(?:don't|do not|maybe|might|if|unless)\b",line[:header.end()],re.I):
            rest=line[header.end():].strip(" :,.")
            prefix=re.match(r"(?:(?:for|on)\s+)?(?:"+DATE+r")(?:'s date)?\b",rest,re.I)
            day=dates.day_from(line[:header.end()]+" "+(prefix[0] if prefix else ""))
            if day:
                if fields.get("day") and fields["day"]!=day:
                    fields["day"]=""
                else:
                    fields["day"]=day
            if prefix:
                rest=rest[prefix.end():].strip(" :,.")
            line=re.sub(r"^(?:(?:is|will be|looks like|and then|and)\b[,: ]*)","",rest,flags=re.I)
            line=re.sub(r"^[,: -]+","",line).strip()
            if not line:
                continue
        if re.match(r"^(?:do not|don't|never)\s+(?:send|email|text)\b",line,re.I):
            fields.update(no_send=True,remind=False)
            if not re.fullmatch(r"(?:do not|don't|never)\s+(?:send|email|text)(?: (?:the|a|any|those|out|crew|emails?|reminders?|texts?|it|yet|them|messages?))*",line,re.I):
                fields["ops"].append({"type":"unparsed","text":line})
            continue
        send=SEND.match(line)
        if send or re.fullmatch(r"(?:send (?:it|them|those) (?:out|afterward)|send (?:it|them))",line,re.I):
            if re.search(r"\b(?:only|except|excluding|besides|just to|to (?!everyone\b|the (?:team|crew)\b|all\b))\b",line,re.I):
                fields["limited_audience"]=True
            tail=line[send.end():] if send else ""
            # A send request may carry another instruction after a comma.
            trailing=re.search(r"[,;:]\s*(.+)",tail)
            if not fields.get("no_send"):
                fields["remind"]=True
            email=bool(re.search(r"\be-?mails?\b",line,re.I))
            sms=bool(re.search(r"\b(?:texts?|sms)\b",line,re.I))
            fields["channels"]=(["email","sms"] if (email and sms or re.search(r"\bboth channels\b",line,re.I)) else ["sms"] if sms else fields.get("channels",["email"]))
            if not trailing:
                if not fields.get("limited_audience") and tail.strip(" ,.") and not re.fullmatch(r"(?:(?:emails?|texts?|messages?|and|both|via|by|out|afterwards?|afterward|after|we|save|them|tomorrow|today|please|to|everyone|all|the|crew|team|scheduled|technicians?)\s*)+[.!]?",tail.strip(),re.I):
                    fields["ops"].append({"type":"unparsed","text":line})
                continue
            line=trailing[1]
        pair=PAIR.fullmatch(line)
        if pair:
            crew=people_words(pair[1] or pair[2])
            if fields.get("crew_notes"):
                fields["ops"].append({"type":"unparsed","text":line})
                continue
            fields["current_crew"]=crew
            fields["awaiting_stop"]=True
            continue
        note=SHARED_NOTE.fullmatch(line)
        if note and fields.get("awaiting_stop"):
            fields.setdefault("crew_notes",[]).append(note[1])
            continue
        result=[dict(type="note",name="",target="",note=note[1])] if note else interpret(line,speakers)
        if not result and fields.get("current_crew"):
            site=re.fullmatch(r"(?:send (?:them|both) to|(?:they|they['’]ll) (?:start at|go to|head to)|start (?:them |off )?at|(?:the |their )?(?:next (?:stop|job)) (?:is|at)) (.+)",line,re.I)
            if site and not NEGATED.search(line):
                result=[dict(type="visit",site=site[1],crew=fields["current_crew"],order="",time="",source_day="")]
        for op in result or [{"type":"unparsed","text":line}]:
            if op["type"]=="visit":
                if [w.casefold() for w in op["crew"]] in (["same crew"],["their"],["his"],["her"],["them"],["both of them"],["they"]) and fields.get("current_crew"):
                    op["crew"]=fields["current_crew"]
                else:
                    fields["current_crew"]=op["crew"]
                fields["awaiting_stop"]=False
            fields["ops"].append(op)
            if op["type"]=="visit":
                fields["ops"].extend(dict(type="note",name="",target="",note=value) for value in fields.pop("crew_notes",[]))


def clarify(fields, pending, answer, people):
    kind=pending["field"]
    ops=fields["ops"]
    if kind=="rank":
        rows=[r for r in ops if r["type"]=="visit"]
        if answer.isdigit() and 1<=int(answer)<=len(rows):
            rows[int(answer)-1]["order"]=pending["order"]
        else:
            fields["pending"]=pending
        return
    if kind=="person":
        pairs=list(re.finditer(r"\b(tech(?:nician)?\s+(?:[a-z]|\d+|"+'|'.join(notes.NUMBER_WORDS)+r"))\s+(?:is|means|=)\s+(.+?)(?=\s*(?:,|\band\b)\s*(?:and )?tech(?:nician)?\b|$)",answer,re.I))
        mapping={m[1].casefold():m[2].strip(" .,") for m in pairs} if pairs else {pending["key"].casefold():answer}
        resolved={k:crew_member(v,people) for k,v in mapping.items()}
        for k,hits in resolved.items():
            if len(hits)==1:
                fields.setdefault("aliases",{})[k]=hits[0]["name"]
        return
    index=pending["op"]
    row=ops[index]
    if kind=="stop_order":
        slot=SLOT_RE.search(answer)
        token=answer.strip(" .,").lower()
        if slot: row["order"]=rank(slot[0])
        elif token in RANKS: row["order"]=str(RANKS[token])
        elif token.isdigit() and 1<=int(token)<=99: row["order"]=token
    elif kind=="site":
        if answer.isdigit() and 1<=int(answer)<=len(pending["options"]):
            row["choice"]=pending["options"][int(answer)-1]
        else:
            row.pop("choice",None)
            row["site"]=answer
    elif kind=="crew":
        row["crew"]=people_words(answer)
    elif re.fullmatch(r"skip (?:this |that |the )?(?:note|instruction|row)",answer,re.I):
        # A skipped visit must never pass its following notes on to the preceding job.
        end=index+1
        if row["type"]=="visit":
            while end<len(ops) and ops[end]["type"]=="note":
                end+=1
        del ops[index:end]
    elif kind=="duplicate":
        return
    elif kind=="note_stop" and answer.isdigit() and 1<=int(answer)<=len(pending["rows"]):
        row["row_job"]=pending["rows"][int(answer)-1]
    else:
        replacement={"ops":[]}
        add_instructions(replacement,answer,people)
        if replacement["ops"]:
            ops[index:index+1]=replacement["ops"]


def advance(request,task,message,confirm):
    scheduling._dispatcher(request)
    f=task["fields"]
    f.setdefault("ops",[])
    f.setdefault("channels",["email"])
    people=scheduling._people(request)
    from app.services import moses_ticket_selection as tickets
    if not confirm and f.get("phase") != "send":
        fresh=tickets.query(message)
        reviewed=f.get("reviewed_ticket")
        if reviewed and fresh is None and tickets.correction(message):
            index=reviewed["index"]
            if index<len(f["ops"]) and f["ops"][index].get("choice")==reviewed["state"]["selected"]:
                f["ops"].pop(index)
                f["ticket_search"]=reviewed["state"]
                f.pop("reviewed_ticket",None)
        if fresh is not None or f.get("ticket_search") is not None:
            f.pop("phase",None)
            return tickets.advance(request,task,message,people,fresh)
    if f.get("phase")=="send":
        if not confirm and not REVIEW.fullmatch(message) and not re.fullmatch(r"(?:please )?(?:preview|refresh|review) (?:the |my )?(?:individual |crew )?reminders[.! ]*",message,re.I):
            return ask(task,"board_preview","Your schedule is saved. Say “preview” to check the current reminders, or cancel.")
        answer=reminders.conversation(request,task,"",bool(confirm))
        if confirm:
            task["finished"]=True
        return answer
    if f.get("day") and (COVERAGE.search(message) or NEXT_ROW.fullmatch(message.strip())) and not f.get("pending"):
        summary=coverage(request,f["day"],people,f.get("plan",[]),task)
        if f.get("plan") and f.get("phase")=="save":
            return review(task,summary+"\nWhich crew or stop is next? You can also confirm the proposed schedule.")
        return ask(task,"board_more",summary+"\nWhich crew or stop is next?")
    if confirm and f.get("phase")=="save":
        names={p["id"]:p["name"] for p in people}
        if (any(ident not in names for row in f["plan"] for ident in row["fields"]["employee_ids"])
                or absence_warnings(request,f["day"],names,f["plan"])!=f["off"]):
            return ask(task,"board_more","The crew roster or time off changed. Say “review the board” to refresh.")
        request.app.state.calendar_store.save_dispatch_board(f["plan"],f["day"],f["conflicts"],task["id"],editor_fields(request))
        task["board_saved"]=True
        saved=f"Saved {len(f['plan'])} scheduled visit(s) for {f['day']}."
        if not f.get("remind") or f.get("limited_audience"):
            task["finished"]=True
            return saved+(" Use Customize in Weekly Dispatch to select the reminder recipients you named." if f.get("limited_audience") else "")
        f["phase"]="send"
        try:
            return saved+"\n"+reminders.conversation(request,task,"",False)
        except (HTTPException,ValueError):
            return ask(task,"board_preview",saved+" Say “preview” to retry loading the staff reminders.")
    if not confirm and re.fullmatch(r"(?:yes|yeah|yep|confirm)[!. ]*",message,re.I):
        return task.get("last_question") or ask(task,"board_more","Which jobs should I schedule?")
    f.pop("phase",None)
    pending=f.pop("pending",None)
    if pending:
        clarify(f,pending,spoken_words(message).strip(" ."),people)
    elif task.get("wait")=="board_day" and dates.day_from(message):
        f["day"]=dates.day_from(message)
        # Keep the rest of a date reply when the dispatcher starts naming the crew.
        tail=dates.DAY.sub("",dates.weekday_phrasing(spoken_words(message)),count=1).strip(" .,:;-")
        tail=re.sub(r"^(?:please|let['’]s (?:do|use)|make (?:it|that)|we['’]re (?:doing|setting up))\b[, ]*","",tail,flags=re.I).strip(" .,:;-")
        if tail and not re.fullmatch(r"(?:please|for|on|yes|yeah|that(?: is|[’']s)? (?:right|good)|morning|afternoon)[.! ]*",tail,re.I):
            add_instructions(f,tail,people)
    elif not REVIEW.fullmatch(message):
        clean=spoken_words(message)
        change=re.fullmatch(r"(?:actually[, ]+|sorry[, ]+|i mean[, ]+|make (?:that|it)\s+)(?:make (?:it|that)\s+)?(?:the |their )?("+SLOT+r")[.! ]*",clean,re.I)
        visits=[row for row in f["ops"] if row["type"]=="visit"]
        if change and len(visits)==1:
            visits[0]["order"]=rank(change[1])
        elif change and len(visits)>1:
            task["choices"]=[dict(text=str(i),label=row["site"]) for i,row in enumerate(visits,1)]
            f["pending"]={"field":"rank","order":rank(change[1])}
            return ask(task,"board_field","Which job should change stop order? Choose its row.")
        else:
            add_instructions(f,clean,people)
    if f.get("pending",{}).get("field")=="rank":
        return ask(task,"board_field","Which numbered schedule row should change?")
    if not f.get("day"):
        return ask(task,"board_day","Which day should I build? I kept your assignments.")
    for i,op in enumerate(f["ops"]):
        if op["type"]=="unparsed":
            f["pending"]={"field":"unparsed","op":i}
            return ask(task,"board_field",f"I kept the rest of the board. Could you rephrase “{op['text']}”, or say “skip this instruction”?")
    if f.get("awaiting_stop") and any(op["type"]=="visit" for op in f["ops"]):
        return ask(task,"board_more","Which job is next for "+", ".join(f["current_crew"])+"?")
    return review_board(request,task)
