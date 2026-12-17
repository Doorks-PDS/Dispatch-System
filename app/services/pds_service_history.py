"""Search current tickets and archived work, keeping reported work and proposals distinct."""
import re
from collections import defaultdict
from datetime import date, timedelta
from uuid import UUID

from fastapi import HTTPException
from app.services import moses_schedule_lookup as schedule
from app.services.file_transaction import file_transaction
from app.services.job_history import editor_fields
from app.services.pds_sick_leave import office_today
from app.services.pds_roles import can_view_prices
from app.services.pds_job_visibility import visible_jobs

ALIASES = dict(street="st", avenue="ave", road="rd", drive="dr", boulevard="blvd",
               court="ct", lane="ln", north="n", south="s", west="w", east="e",
               properties="property", testing="test", tested="test", tests="test",
               doors="door", openings="opening", installed="install", repaired="repair")
STOP = set("a an the and or is are was were has have had it its s their that this these those at in on to for from of by our we i me us you they them do did done perform performed go went can could would will please tell show pull up find look what which when where how many much who about approximately roughly around maybe last latest most recent recently previous previously time times visit visits job jobs ticket tickets history service serviced work worked working customer customers location address site jobsite during there here back year years month months ago before over with records record cost price total quoted quote estimate estimates proposal list give ever been out come actually did again send sent amount propertys all my so like again ago please find happened really information prior remember details check see let lookup".split())
HISTORY = re.compile(r"\b(?:what happened (?:at|with|on|to)|last time|(?:when|where) (?:were we|did we) last|(?:last|recent|previous|latest|past|prior|most recent)\s+(?:\w+\s+){0,2}(?:jobs?|visits?|tickets?|estimate|drop test)|(?:job|service|work|visit) history|(?:when|what|how many|how much)\b.{0,60}\b(?:were we|did we|we (?:were|worked|visited|did|tested|charged|quoted))|(?:year|months?) ago.{0,40}\b(?:job|visit|work))\b",re.I)
CALLBACK = re.compile(r"\b(?:warranty|call[\s-]?back)\b",re.I)
FOLLOW = re.compile(r"\b(?:there|that (?:job|ticket|site|visit|estimate)|that one|those doors|for it)\b",re.I)
FORM_KEYS = ("door_location","door_type","tech_notes","work_performed","recommendations","additional_recommendations","parts_used","parts_required")
JOB_KEYS = ("customer","customer_name","contact","contact_name","address","service_address","job_number","lead_number","estimate_number","estimate_no","invoice_number","invoice_no","po_number","po_no","description","job_notes","notes","work_performed","tech_notes","door_type","parts_used","additional_recommendations")


def tokens(text):
    return {ALIASES.get(w,w) for w in re.findall(r"[a-z0-9]+", str(text or "").casefold())}


def excerpt(text, n=270):
    value=" ".join(str(text or "").split())
    return value[:n-1].rstrip()+"…" if len(value)>n else value


DOOR_COUNT = re.compile(r"\b(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)\s+(?:(?:fire|rolling|steel|roll.up|storefront|automatic)\s+)*(?:doors?|openings?)\b",re.I)


def evidence(text, focus, count=False):
    value=" ".join(str(text or "").split())
    if len(value)<=270:
        return value
    marker=DOOR_COUNT.search(value) if count else None
    if not marker and focus:
        marker=next((w for w in re.finditer(r"\b[\w-]+\b",value) if tokens(w[0]) & focus),None)
    if marker and marker.start()>200:
        return "…"+excerpt(value[max(0,marker.start()-75):])
    return excerpt(value)


def forms(job):
    return [f for key in ("completion_forms","recommendation_forms") for f in job.get(key) or [] if isinstance(f,dict)]


def ticket_text(job):
    return " ".join([str(job.get(k) or "") for k in JOB_KEYS]+[str(f.get(k) or "") for f in forms(job) for k in FORM_KEYS])


def matches(job, query):
    terms=tokens(query)
    return bool(terms) and terms <= tokens(ticket_text(job))


def kind(message):
    if CALLBACK.search(message) and re.search(r"\b(?:book|move|schedule|add|append|bring|put|set)\b",message,re.I) and not re.search(r"\b(?:don't|do not|what if|how do|how would)\b",message,re.I):
        return "warranty_callback"
    if HISTORY.search(message) and not re.search(r"\b(?:how many estimates did|create|generate|draft a new|email|send reminders?|move|reschedule|cancel|assign|append|edit|update|book)\b",message,re.I):
        return "service_history"
    return ""


def as_day(value):
    from app.routers.data import _parse_sort_date
    result=_parse_sort_date(value)
    return result.date() if result.year>1900 else None


def customer(job):
    return str(job.get("customer") or job.get("customer_name") or "")


def number(job):
    return str(job.get("job_number") or job.get("lead_number") or "")


def ticket_ref(job):
    return [job["_origin"],str(job.get("id") or number(job) or ""),str(job.get("address") or "")]


def estimates(request):
    docs=request.app.state.documents_store.list_documents()
    return [d for d in docs if d.get("type")=="estimate" and d.get("workspace") in (None,"","pds") and not d.get("deleted_at")]


def linked(doc, job):
    if doc.get("job_id"):
        return job["_origin"]=="current" and doc["job_id"]==job.get("id")
    ref=job.get("estimate_number") or job.get("estimate_no")
    if ref and str(ref).strip().casefold()==str(doc.get("number") or "").strip().casefold():
        return not doc.get("customer") or tokens(doc["customer"])==tokens(customer(job))
    return bool(number(job) and number(job)==str(doc.get("job_number") or "") and
                customer(job) and tokens(customer(job))==tokens(doc.get("customer")) and
                job.get("address") and tokens(job["address"])==tokens(doc.get("service_address") or doc.get("address")))


def doc_text(d):
    return " ".join([str(d.get("work") or ""),str(d.get("number") or "")]+
                    [str(i.get("description") or "") for i in d.get("items") or [] if isinstance(i,dict)])


def all_visible(request):
    from app.services.pds_conversation_tasks import employee, visible_job
    person = {} if can_view_prices(request) else (employee(request,"",True)[0] or {})
    stores=request.app.state
    problems=[]
    rows=[]
    for origin, name in (("current","calendar_store"),("legacy","legacy_store")):
        try:
            store=getattr(stores,name)
            data=store.all() if hasattr(store,"all") else store.list_jobs()
            for j in data:
                if isinstance(j,dict) and visible_job(request,j,person):
                    rows.append({**j,"_origin":origin})
        except (AttributeError,OSError,ValueError):
            problems.append(origin+" tickets")
    return visible_jobs(request,rows),problems


CLAIM_NUMBER = re.compile(r"\b(?:SL[- ]?)?\d{4}-\d{1,6}\b", re.I)
DETAIL_QUESTIONS = {
    "Technicians on record": r"who (?:was (?:there|on site)|(?:was|were) the tech(?:nician)?s?|worked (?:on (?:it|that)|there))",
    "Time on site": r"(?:what (?:were (?:their|the) (?:times|hours)|time (?:did they (?:arrive|leave|start|finish)|were they there))|how long (?:did (?:it|they) (?:take|stay)|were they (?:there|on site)))",
    "Site contact": r"who (?:was|is) (?:the |our )?(?:site )?contact",
    "Parts used": r"(?:what|which) parts (?:were (?:used|installed)|did (?:we|they) (?:use|install))",
    "Photos on file": r"(?:any (?:photos|pictures|images)|(?:are|were) there (?:any )?(?:photos|pictures|images))",
    "Recommendation": r"(?:any recommendations|what (?:did (?:they|we) recommend|was recommended))",
}
def detail_question(text):
    msg = re.sub(r"^(?:and |okay[, ]+|how about )+", "", text.strip(), flags=re.I)
    if re.fullmatch(r"(?:give me (?:a |the )?|show (?:me )?a |can (?:i get|you give me) a )?quick read(?: (?:on |of |for )?(?:(?:this|that|the) )?(?:ticket|job|work order)?[ #]*(?:SL[- ]?)?\d{4}-\d{1,6}| (?:on |of |for )?(?:this|that) (?:ticket|job|work order))?[?.! ]*", msg, re.I):
        return "all"
    for label, pattern in DETAIL_QUESTIONS.items():
        if re.fullmatch(pattern + r"(?: (?:on|for|at|from) (?:(?:that|the|this) )?(?:job|ticket|work order|visit)(?:[ #]+(?:SL[- ]?)?\d{4}-\d{1,6})?)?[?.! ]*", msg, re.I):
            return label
    return ""


def read_ticket_details(request, message, previous, pointer, label):
    from app.services.pds_quick_read import quick_read, field_details, passages
    rows, _ = all_visible(request)
    number_match = CLAIM_NUMBER.search(message)
    if number_match:
        target = number_match[0].casefold()
        found = [j for j in rows if number(j).casefold()==target]
    elif pointer:
        found = [j for j in rows if j["_origin"]=="current" and j.get("id")==pointer]
    else:
        reference = previous.get("single")
        found = [j for j in rows if reference and ticket_ref(j)==reference]
    if len(found)!=1:
        return {"answer":"Which job number should I use? You can also open the ticket and ask again.","navigation":[]}, {}
    job = found[0]
    if label=="all":
        sections=quick_read(job)
    elif label=="Recommendation":
        sections=[{"label":label,"text":v} for v in passages(job).get(label, [])[:3]]
    else:
        sections=[s for s in field_details(job) if s["label"]==label]
    lines=[f"{customer(job)} · #{number(job)} · {job.get('address') or 'Address unrecorded'}"]
    lines.extend(s["label"] + ": " + s["text"] for s in sections)
    if not sections:
        lines.append("The saved ticket has no " + (label.lower() if label!="all" else "field details") + " recorded.")
    ref=ticket_ref(job)
    nav=({"target":"job","history_ticket":True,"job_id":job["id"]} if ref[0]=="current" else
         {"target":"all_jobs","record_id":ref[1],"query":number(job)})
    return {"answer":"\n".join(lines),"navigation":[dict(nav,label="Open ticket")]}, {"single":ref,"refs":[ref],"terms":[]}


def lookup(request, message, previous, pointer=""):
    from app.services.pds_tax_report import tax_details
    today=office_today()
    query=re.sub(r"\b(?:a|one|two|three|\d+) (?:years?|months?) ago\b"," ",message,flags=re.I)
    week = re.search(r"\b(last|this|previous|past) week\b", query, re.I)
    week_start = None
    if week:
        week_start = today - timedelta(days=today.weekday() + (0 if week[1].lower()=="this" else 7))
        query = query[:week.start()] + query[week.end():]
    terms=tokens(query) - STOP
    year=re.search(r"\b(?:in|during) (20\d\d)\b",message,re.I)
    if year:
        terms.discard(year[1])
    work_words={"door","test","drop","rolling","steel","fire","inspect","inspection"}
    focus=terms & work_words
    want_estimate=bool(re.search(r"\b(?:estimate|quote|quoted|proposal|price|cost|charge[d]?)\b",message,re.I))
    rows,problems=all_visible(request)
    if pointer and re.search(r"\bthis (?:address|customer|site|jobsite)\b",message,re.I):
        opened=next((j for j in rows if j["_origin"]=="current" and j.get("id")==pointer),None)
        if opened:
            terms|=tokens(customer(opened) if "this customer" in message.lower() else opened.get("address"))
    priced = can_view_prices(request)
    docs=[]
    if want_estimate and priced:
        try:
            docs=estimates(request)
        except (AttributeError,OSError,ValueError):
            problems.append("saved estimates")
    reuse=bool(previous and FOLLOW.search(message) and not (terms-work_words))
    if reuse:
        terms |= set(previous.get("terms",[]))
        focus |= terms & work_words
    if not terms and not reuse:
        return {"answer":"Which customer, street address or job number should I look up?","navigation":[]}, {}
    # Index by explicit saved references; avoid comparing every document to every historical ticket.
    by_id,by_no,by_ref=defaultdict(list),defaultdict(list),defaultdict(list)
    for d in docs:
        by_id[d.get("job_id")].append(d)
        by_no[d.get("job_number")].append(d)
        by_ref[d.get("number")].append(d)
    history=[]
    for j in rows:
        if str(j.get("status") or "").strip().lower() in {"cancelled","canceled"}:
            continue
        if reuse and ticket_ref(j) not in previous.get("refs",[]):
            continue
        ref=j.get("estimate_number") or j.get("estimate_no")
        candidates=(by_id.get(j["id"],[]) if j.get("id") else [])+(by_no.get(number(j),[]) if number(j) else [])+(by_ref.get(ref,[]) if ref else [])
        attached={d.get("filename") or d.get("number"):d for d in candidates if linked(d,j) and (as_day(d.get("date")) or today)<=today}
        primary=as_day(j.get("date") or j.get("scheduled_date"))
        fs=[f for f in forms(j) if (as_day(f.get("date")) or primary or date.max)<=today]
        if week_start:
            fs = [f for f in fs if week_start <= (as_day(f.get("date")) or primary or date.min) < week_start + timedelta(days=7)]
        available={**j,"completion_forms":fs,"recommendation_forms":[]}
        if not terms <= tokens(ticket_text(available)+" "+" ".join(doc_text(d) for d in attached.values())):
            continue
        work=[f for f in fs if (f.get("form_kind") or ("recommendation" if j.get("kind")=="sales_lead" else "completion"))=="completion" and
              (f.get("tech_notes") or f.get("work_performed") or f.get("time_in"))]
        relevant=[f for f in work if focus and focus <= tokens(" ".join(str(f.get(k) or "") for k in FORM_KEYS))]
        selected=max(relevant or work,key=lambda f:as_day(f.get("date")) or primary or date.min,default={})
        day=as_day(selected.get("date")) or primary
        if day and week_start and not week_start <= day < week_start + timedelta(days=7):
            continue
        if not day or day>today or year and day.year!=int(year[1]):
            continue
        actual=selected.get("work_performed") or selected.get("tech_notes") or j.get("work_performed") or j.get("tech_notes")
        quotes=sorted(attached.values(),key=lambda d:(bool(focus and focus<=tokens(doc_text(d))),str(d.get("date") or ""),str(d.get("updated_at") or "")),reverse=True)
        history.append((day,j,actual,quotes))
    history.sort(key=lambda row:(row[0],row[1]["_origin"]=="current"),reverse=True)
    seen=set()
    unique=[]
    for row in history:
        j=row[1]
        key=(number(j) or str(j.get("id")),row[0],tuple(sorted(tokens(j.get("address")))),tuple(sorted(tokens(customer(j)))))
        if key not in seen:
            unique.append(row)
            seen.add(key)
    history=unique
    has_work_question=bool(re.search(r"\b(?:when was|what did|last time we|were (?:we|at)|did we)\b",message,re.I))
    if has_work_question and not want_estimate and any(row[2] for row in history):
        history=[row for row in history if row[2]]
    roughly=re.search(r"\b(a|one|two|three|\d+) (year|month)s? ago\b",message,re.I)
    if roughly:
        units={"a":1,"one":1,"two":2,"three":3}
        n=units.get(roughly[1].lower()) or min(100,int(roughly[1]))
        target=today-timedelta(days=n*(365 if roughly[2].lower()=="year" else 30))
        history.sort(key=lambda row:abs((row[0]-target).days))
    selected=history[:4]
    wants_count=bool(re.search(r"\bhow many\b",message,re.I))
    paragraphs=[]
    navigation=[]
    for day,j,actual,quotes in selected:
        origin=j["_origin"]
        label=number(j) or "unnumbered"
        header=f"{day:%b %d, %Y} · {customer(j)} · #{label} · {j.get('address') or 'Address unrecorded'}"
        lines=[header+(" · Legacy" if origin=="legacy" else "")]
        scope=j.get("description") or j.get("job_notes") or j.get("notes")
        if scope:
            lines.append("Callout: "+excerpt(scope))
        lines.append("Field notes: "+evidence(actual,focus,wants_count) if actual else "Ticket date only. Completed work is unverified.")
        if want_estimate and not priced:
            lines.append("Ask the office for estimate pricing.")
        elif want_estimate:
            compatible = [d for d in quotes if not focus or focus <= tokens(doc_text(d))]
            if quotes and not compatible:
                lines.append("This ticket has a linked estimate, but its saved scope does not verify the requested work: "+str(quotes[0].get("number") or "unnumbered")+".")
            elif compatible:
                quotes=compatible
                d=quotes[0]
                detail=tax_details(d,j)
                filename=str(d.get("filename") or "")
                if re.fullmatch(r"[A-Za-z0-9 _.-]+\.pdf",filename,re.I) and not filename.startswith("."):
                    navigation.append({"target":"history_estimate","filename":filename,"label":"View estimate "+str(d.get("number") or "")})
                lines.append("Estimate "+str(d.get("number") or "")+" · "+(f"\u0024{float(detail['gross']):,.2f} total" if detail else "total unavailable")+
                             (" · "+excerpt(d["work"]) if d.get("work") else ""))
            else:
                ref=j.get("estimate_number") or j.get("estimate_no")
                lines.append(("Estimate reference "+str(ref)+". " if ref else "")+"No linked estimate total on file.")
        paragraphs.append("\n".join(lines))
        navigation.append({"target":"job","history_ticket":True,"job_id":j["id"],"label":"Open #"+label} if origin=="current" and j.get("id") else
                          {"target":"all_jobs","query":number(j) or j.get("address"),"record_id":str(j.get("id") or ""),"label":"Open archived #"+label})
    answer="\n\n".join(paragraphs) or "I found no matching dated tickets in your accessible job history."
    if selected and wants_count and not any(DOOR_COUNT.search(str(row[2] or "")) for row in selected):
        answer+="\nThe field notes shown do not establish a door count."
    if problems:
        answer+="\nUnavailable for this search: "+", ".join(problems)+"."
    refs=[ticket_ref(j) for _,j,_,_ in selected]
    return {"answer":answer,"navigation":navigation}, {"refs":refs,"terms":sorted(terms),"single":refs[0] if len(history)==1 else None}


def callback(request, task, msg, confirm, pointer, memo):
    from app.routers.pds_scheduling import _dispatcher
    from app.services.pds_conversation_tasks import ask, review
    _dispatcher(request)
    store=request.app.state.calendar_store
    f=task["fields"]
    match=schedule.NUMBER.search(msg)
    if not confirm:
        f["day"]=schedule.day_from(msg) or f.get("day","")
        note=re.search(r"\b(?:note\s*[:=]\s*|(?:append|add)(?: in(?:to)?| to)?(?: the)? (?:job )?description\s*[:,]?\s*(?:that |to say )?|customer called back\b|(?:the )?door (?:isn't|is not|won't|won’t)\b)(.*)",msg,re.I)
        if note:
            value=note[0] if re.match(r"(?:customer|(?:the )?door)",note[0],re.I) else note[1]
            value=re.split(r"[,.;]?\s+(?:and (?:then )?|then )?(?:move|schedule|bring|put) (?:it|that|this|the job|the visit|the return)\b",value,flags=re.I)[0]
            if value.strip(" ,.:"):
                f["note"]=value.strip(" ,.:")
        elif task.get("wait")=="reason":
            f["note"]=msg.strip()
    if match and not confirm:
        job=store.get_by_job_number(match[1])
        if not job:
            return ask(task,"job","That number has no current ticket. An archived ticket can be reviewed in All Jobs and imported there if needed. Which current job should receive the callback?")
        task["job"]=job["id"]
    if not task.get("job"):
        ref=(memo or {}).get("single")
        if pointer and re.search(r"\b(?:open|this|current) (?:job|ticket)\b",msg,re.I):
            task["job"]=pointer
        else:
            address=re.search(r"\b(?:for|at)\s+(.+?)(?=\s+(?:on |for )?(?:today|tomorrow|next |monday|tuesday|wednesday|thursday|friday)|[.;]|\s+(?:and )?(?:add|append|note)\b|$)",msg,re.I)
            terms=tokens(address[1])-STOP-{"return","warranty","callback","today","tomorrow"} if address else set()
            if terms:
                jobs,_=all_visible(request)
                candidates=[j for j in jobs if j["_origin"]=="current" and terms<=tokens(customer(j)+" "+str(j.get("address") or ""))]
                if len(candidates)==1:
                    task["job"]=candidates[0]["id"]
                else:
                    return ask(task,"job","Which current job number should I use for "+address[1]+"?")
            elif ref and ref[0]=="current":
                task["job"]=ref[1]
            elif pointer and not memo:
                task["job"]=pointer
    job=store.get_job(task["job"]) if task.get("job") else None
    if not job:
        choices=[{"label":"Job #"+number(row)+" · "+customer(row), "text":"job #"+number(row)} for ref in (memo or {}).get("refs",[])
                 if ref[0]=="current" and (row:=store.get_job(ref[1])) and number(row)]
        if choices:
            task["choices"]=choices
        return ask(task,"job","Which current job number should receive the warranty return?")
    if not f.get("day"):
        return ask(task,"date","What date should the warranty return appear on?")
    if not f.get("note"):
        return ask(task,"reason","What did the customer report? I’ll append that to the ticket.")
    label=f"#{number(job)} · {customer(job)} · {job.get('address') or 'Address unrecorded'}"
    line=f"Warranty callback ({f['day']}): {f['note']}"
    def snapshot(row):
        return [row.get(k) for k in ("date","schedule_visits","status","description","job_notes","invoice_number","estimate_number","customer","address")]
    if not confirm:
        f["before"]=snapshot(job)
        exists=any(v.get("date")==f["day"] for v in [job,*(job.get("schedule_visits") or [])])
        instruction="Use the existing visit" if exists else "Add an unassigned return visit"
        return review(task,f"{label}\n{instruction} on {f['day']}. Keep status {job.get('status') or 'as recorded'} and existing billing.\nAppend: {f['note']}")
    with file_transaction(store.path):
        job=store.get_job(task["job"])
        if not job or snapshot(job)!=f["before"]:
            raise HTTPException(409,"The ticket changed after review. Review the warranty return again.")
        extras=job.get("schedule_visits") or []
        changes={}
        if not any(v.get("date")==f["day"] for v in [job,*extras]):
            changes["schedule_visits"]=[*extras,{"id":str(UUID(task["id"])),"date":f["day"],"time":"","order":"","employee_ids":[]}]
        for key in ("description","job_notes"):
            original=job.get(key) or job.get("description") or job.get("job_notes") or ""
            if line not in original.splitlines():
                changes[key]=(original.rstrip()+"\n"+line).strip()
        if changes:
            store.update_job(task["job"],{**changes,**editor_fields(request)})
    task["updated_job"]={"id":job["id"]}
    return f"Warranty return recorded for {f['day']} on {label}. Added the callback note. Status remains {job.get('status') or 'as recorded'}."
