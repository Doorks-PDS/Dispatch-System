"""Find an Open Work ticket or a booked visit before building a schedule change."""
import re

from app.services import moses_schedule_lookup as dates, moses_ticket_cards as cards
from app.services.pds_conversation_tasks import ask
from app.services.pds_visit_slot import ORDINALS, open_work_bucket, primary_on_calendar

FETCH = re.compile(r"^(?:(?:hey[, ]+moses|moses|hey|okay|ok|please|can you|could you|would you|let['’]s|you know|go ahead and)[, ]+)*(?:grab|find|fetch|get|pull up|look up)\s+(?:me\s+)?(.+)", re.I)
TICKET = re.compile(r"\b(?:job|ticket|dispatch|sales lead|visit)\b", re.I)
OTHER = re.compile(r"\b(?:email|invoice|estimate|quote|payment|attachments?|history|pdf|reminder|price|number for|ready to|how to|if|unless)\b", re.I)
REJECT = re.compile(r"(?:\b(?:another (?:one|match|job|ticket)|other (?:one|match|job|ticket)|wrong (?:one|job|ticket)|isn['’]t it|not (?:it|that one|the one)|next match)\b)", re.I)
MORE = re.compile(r"(?:show (?:me )?)?(?:more(?: matches)?|next (?:page|matches))[.! ]*", re.I)
INDEX = re.compile(r"\b(?:(?:option|number|ticket)\s+#?(\d+)|("+"|".join(ORDINALS)+r")(?:\s+(?:one|ticket|option|match))?)\b", re.I)
SKIP = set("get grab find me the a an at for of on by from in that this one job jobs ticket visit dispatch sales lead open work bin please there is another try instead".split())
STREET = {"drive":"dr","avenue":"ave","street":"st","boulevard":"blvd","road":"rd","lane":"ln","court":"ct","place":"pl"}


def query(text):
    from app.services import moses_visit_moves as moves
    if moves.is_move(text):
        command = moves.COMMAND.sub("",moves.normalize_move_text(text),count=1)
        split = moves.DESTINATION.search(command)
        if split:
            site = command[:split.start()].strip()
            target = command[split.end():]
            crew = re.search(r"\s+(?:and (?:schedule|assign|send|put)|with)\s+(.+)",target,re.I)
            if (crew and dates.DAY.fullmatch(target[:crew.start()].strip())
                    and tokens(site) and not dates.DAY.search(site)
                    and not re.search(r"\b(?:this|that|it|from|if|unless|instead)\b",site,re.I)):
                return site+" on "+target[:crew.start()]+" with "+crew[1]
    match = FETCH.match(text)
    if not match or not TICKET.search(match[1]) or OTHER.search(match[1]):
        return None
    return match[1]


def tokens(text):
    text = re.sub(r"\b(\d{1,2})[-–](\d{2})\b", r"\1\2", text.casefold())
    return {STREET.get(w,w) for w in re.findall(r"[a-z0-9]+", text) if w not in SKIP}


def find(rows, text):
    number = dates.NUMBER.search(text)
    text=re.sub(r"\b(?:you know|over (?:there )?at|like|um|uh)\b"," ",text,flags=re.I)
    lead=bool(re.search(r"\bsales lead\b",text,re.I))
    bin_only=bool(re.search(r"\bopen work\b",text,re.I))
    terms = tokens(text)
    if not terms and not number:
        return []
    result = []
    for job, visit in rows:
        if lead and job.get("kind")!="sales_lead":
            continue
        if bin_only and (visit["id"]!="primary" or not open_work_bucket(job)):
            continue
        if visit["id"]=="primary" and not (open_work_bucket(job) or primary_on_calendar(job)):
            continue
        if number and number[1] != str(job.get("job_number")):
            continue
        hay = " ".join(str(job.get(k) or "") for k in ("customer","address","job_number","lead_number","contact"))
        if terms <= tokens(hay):
            result.append((job,visit))
    return sorted(result,key=lambda pair: (not (pair[1]["id"]=="primary" and open_work_bucket(pair[0])),
                  pair[0].get("job_number",""),pair[1]["date"],pair[1]["id"],pair[0]["id"]))


def identity(pair):
    job, visit = pair
    return [job["id"],visit["id"]]


def remember(pair, names):
    return {"key":identity(pair),"card":cards.job_card(*pair,names),"visit":pair[1]}


def title(record):
    row=record["card"]
    return f"#{row['job_number']} · {row['customer']}"


def show(task, state, heading=""):
    records=state["shown"]=state["remaining"][:6]
    if not records:
        state.pop("selected",None)
        return ask(task,"pick_ticket",(heading+" " if heading else "")+"I couldn’t find another matching ticket. What customer, street address or job number should I try?")
    if len(state["remaining"])==1:
        state["selected"]=records[0]["key"]
    choices=[{**record["card"],"position":i,"select_text":"option "+str(i)} for i,record in enumerate(records,1)]
    task["choices"]=[dict(text=row["select_text"],label=f"{row['position']}. {title(record)}",ticket_option=True)
                     for row,record in zip(choices,records)]
    if len(state["remaining"])>6:
        task["choices"].append(dict(text="more matches",label="More matches"))
    lines=[f"{row['position']}. {title(record)} · "+" · ".join(filter(None,[row["source"],row["status"],row["address"],row["description"],row.get("last_completion")]))
           for row,record in zip(choices,records)]
    prompt="Which day should I schedule or move it to?" if state.get("selected") else "Which ticket do you mean?"
    if state.get("limited"):
        heading=(heading+" More tickets match. Use a street or job number to narrow the list.").strip()
    prompt=" ".join(filter(None,[heading,prompt]))
    cards.present(task,prompt,choices)
    return ask(task,"pick_ticket","\n".join([*lines,prompt]))



def selection(text, records):
    idx=INDEX.search(text)
    if idx:
        n=int(idx[1]) if idx[1] else 1+[o.casefold() for o in ORDINALS].index(idx[2].casefold())
    elif text.strip(" .?!").isdigit():
        n=int(text.strip(" .?!"))
    else:
        return None
    return records[n-1] if 1<=n<=len(records) else None


def correction(text):
    from app.services.moses_dispatch_board import SLOT_RE
    return (REJECT.search(text) or selection(SLOT_RE.sub(" ",text),[True]*6)
            or re.match(r"^(?:(?:actually|instead)[, ]+)?(?:move|reschedule|put) (?:it|that|this)(?: visit| job)?\b",text,re.I))


def details(state,text,people,waiting):
    """Collect a destination, optional order/time and an explicit crew phrase."""
    from app.services.moses_dispatch_board import SLOT_RE, clock, people_words, rank
    day=dates.day_from(text)
    if day:
        state["day"]=day
    slot=SLOT_RE.search(text)
    if slot:
        state["order"]=rank(slot[0])
    time,tail=clock(text)
    if time:
        state["time"]=time
    tail=SLOT_RE.sub(" ",dates.DAY.sub(" ",tail))
    named=re.search(r"\bwith\s+(.+)",tail,re.I) or re.search(r"\b(?:assign(?: it)? to|crew (?:is|of)|send|use|give (?:it|that) to|put)\s+(.+)",tail,re.I)
    crew=named[1] if named else tail if waiting=="ticket_crew" else ""
    if not crew:
        tail=tail.strip(" .!,")
        if any(re.match(r"^"+re.escape(p["name"].split()[0])+r"\b",tail,re.I) for p in people if p.get("name")):
            crew=tail
    crew=re.sub(r"\b(?:on (?:it|that)|as (?:the|their)|on|for|at|please|together|working together)\s*[.! ,]*$","",crew,flags=re.I).strip(" .!,")
    if crew and not re.match(r"^(?:it|that|this|them|the job)\b",crew,re.I) and not re.search(r"\b(?:same|current|existing) crew\b",crew,re.I):
        state["crew"]=people_words(crew)


def advance(request, task, message, people, fresh=None):
    from app.services import moses_dispatch_board as board
    f=task["fields"]
    names={p["id"]:p["name"] for p in people}
    state=f.setdefault("ticket_search",{})
    jobs=request.app.state.calendar_store.list_jobs()
    pairs=list(board.occurrences(jobs))
    if fresh is not None or not state.get("remaining") and not state.get("selected"):
        phrase=fresh if fresh is not None else message
        # Split the lookup from spoken scheduling instructions.
        split=re.search(r"\b(?:and (?:then )?(?:schedule|move|put|assign)|with|for (?="+dates.DAY.pattern+r")|on (?="+dates.DAY.pattern+r"))\b",phrase,re.I)
        site=phrase[:split.start()] if split else phrase
        # A narrower lookup after no matches still belongs to the same schedule request.
        pending={k:state[k] for k in ("day","crew","order","time") if fresh is None and k in state}
        old_day=f.get("day")
        state.clear()
        state.update(pending)
        if old_day and "day" not in state:
            state["day"]=old_day
        if split:
            details(state,phrase[split.start():],people,"")
        matches=find(pairs,site)
        state["limited"]=len(matches)>60
        state["remaining"]=[remember(pair,names) for pair in matches[:60]]
        prompt=show(task,state)
        if not state.get("selected") or not state.get("day"):
            return prompt
    elif MORE.fullmatch(message.strip()):
        state["remaining"]=state["remaining"][len(state["shown"]):]
        state.pop("selected",None)
        return show(task,state)
    elif REJECT.search(message) and (not selection(message,state["shown"]) or not state.get("selected")):
        rejected=state.pop("selected",None)
        if rejected:
            state["remaining"]=[r for r in state["remaining"] if r["key"]!=rejected]
        return show(task,state,"Here are the other matches." if rejected and state["remaining"] else "")
    else:
        # Do not interpret "second stop" as a change of ticket.
        pick_text=board.SLOT_RE.sub(" ",message)
        pick=selection(pick_text,state["shown"])
        if pick:
            state["selected"]=pick["key"]
        elif not state.get("selected"):
            matches=find(pairs,message)
            keys=[identity(pair) for pair in matches]
            matching=[r for r in state["remaining"] if r["key"] in keys]
            if len(matching)==1:
                state["selected"]=matching[0]["key"]
            else:
                return show(task,state)
        details(state,INDEX.sub(" ",message,count=1) if pick else message,people,task.get("wait"))
    selected=state.get("selected")
    pair=next((p for p in pairs if identity(p)==selected),None)
    record=next((r for r in state["remaining"] if r["key"]==selected),None)
    if not pair or remember(pair,names)!=record:
        state.clear()
        return ask(task,"pick_ticket","That ticket changed since I showed it. Which customer, address or job number should I look up again?")
    job,visit=pair
    task["job"]=job["id"]
    ref=title(record)
    cards.present(task,"Which day should I schedule or move it to?",[record["card"]])
    if not state.get("day"):
        return ask(task,"ticket_day",ref+" selected. Which day should I schedule or move it to?")
    bucket=open_work_bucket(job) if visit["id"]=="primary" else ""
    crew=state.get("crew") or ([] if bucket else [names.get(i,i) for i in visit["employee_ids"]]) or f.get("current_crew")
    if not crew:
        cards.present(task,f"Who should work this visit on {state['day']}?",[record["card"]])
        return ask(task,"ticket_crew",f"{ref} · {state['day']}. Who should work this visit?")
    if f["ops"] and f.get("day") and f["day"]!=state["day"]:
        return ask(task,"ticket_day",f"Your current board is for {f['day']}. Use that date, or finish that board before building a different day.")
    f["day"]=state["day"]
    f["ops"].append(dict(type="visit",site="#"+str(job.get("job_number") or job.get("lead_number") or job["id"]),choice=selected,
                         crew=crew,order=state.get("order", "" if bucket else visit["order"]),
                         time=state.get("time","" if bucket else visit["time"]),optional_order=True,ticket_lookup=True))
    f["awaiting_stop"]=False
    f["reviewed_ticket"]={"index":len(f["ops"])-1,"state":state}
    del f["ticket_search"]
    task.pop("choices",None)
    return board.review_board(request,task)
