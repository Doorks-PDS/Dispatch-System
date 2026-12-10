"""Chat intake for PDS directories, documents and technician recommendations."""
from app.services.pds_roles import FIELD_ROLES
import re
from collections import Counter
from fastapi import HTTPException

from app.routers import pds_purchase_orders as po, pds_scheduling as sched
from app.services import moses_chat_files as files, moses_schedule_lookup as schedule, pds_trade_terms as terms
from app.services.file_transaction import file_transaction
from app.services.pds_conversation_tasks import ask, find_job, review

CREATE = re.compile(r"\b(?:add|save|create|enter|set up|put in)\s+(?:me\s+)?(?:a |an |the )?(?:new )?(customer|contact|supplier|(?:service )?vendor)\b(?:\s+(?:named|called))?[ :,-]*(.*)", re.I)
DELIVERY = re.compile(r"\b(?:received|receive|got|arrived|came in|delivered|checked in)\b.*\b(?:shipment|package|packing slip|delivery|box|parts for (?:po|purchase order))\b|\b(?:package|shipment|delivery|parts order|box)\b.*\b(?:arrived|came in|was delivered|showed up)\b|\b(?:read|record|scan|check in) (?:this |a |the )?packing slip\b", re.I)
SKILL = re.compile(r"\b(?:who|which tech(?:nician)?s?|suggest|recommend|best (?:tech|crew)|crew suggestion)\b.*\b(?:handle|good (?:at|with)|skilled|skill|rated|crew|best|send|assign|put on|pick|knows?|qualified|techs?|can (?:do|take|work))\b",re.I)
SAFE = re.compile(r"\b(?:don't|do not|not yet|hypothetical|what if|if someone|how do i)\b",re.I)
PO = re.compile(r"\bPO\s*[-#:]?\s*(\d{1,12})\b",re.I)
REF = re.compile(r"\b(?:slip|reference|tracking)(?:\s+(?:number|no\.?|is))?[\s:#-]+([\w-]*\d[\w-]*)\b", re.I)
QTY = re.compile(r"\b(?:qty|quantity|received|counted|got|shipped)(?:\s+(?:is|of))?\s*[:=]?\s*(\d+(?:\.\d+)?)\b|\b(\d+(?:\.\d+)?)\s+(?:units?|pieces?|items?)\b", re.I)


RANK_PLAN = re.compile(r"\b(?:dispatch rankings?|ranked (?:techs?|technicians?|crew|dispatch(?:es)?)|technician preferences|ranked scheduling plan)\b",re.I)

def detect(text):
    if RANK_PLAN.search(text):return "skills"
    if terms.glossary_question(text):
        return "terminology"
    if not re.search(r"\b(?:already|who is scheduled|who is assigned|who did|who went)\b",text,re.I) and SKILL.search(text) and (terms.families(text) or re.search(r"\b(?:job|ticket|door|skills?)\b",text,re.I)):
        return "skills"
    if re.search(r"\b(?:review|show|list|open) (?:the |pending )?(?:deliveries|delivery inbox|delivery [a-f0-9]{8,32})\b",text,re.I):
        return "deliveries"
    if SAFE.search(text):
        return ""
    if re.match(r"^(?:plan|schedule) (?:a |the )?return visit (?:for )?(?:job )?#",text,re.I):
        return "return_visit"
    if CREATE.search(text):
        return "directory"
    if DELIVERY.search(text) and not re.match(r"^(?:did|have we|was|has|when|why|where|is|what)\b",text,re.I):
        return "delivery"
    if re.search(r"\b(?:upload|attach|file|save)\b.*\b(?:document|image|photo|pdf|attachment|file|picture)\b",text,re.I):
        return "attachment"
    return ""


EMAIL = re.compile(r"[\w.+-]+@[\w.-]+\.[a-z]{2,}",re.I)
PHONE = re.compile(r"(?<!\d)(?:\+?1[ .-]?)?\(?\d{3}\)?[ .-]?\d{3}[ .-]?\d{4}(?!\d)")
LABEL = re.compile(r"(?:^|[,;]\s*|\s+)(?:with\s+)?(payment terms|terms|email(?: address)?|phone(?: number)?|address|company|name)(?:\s+is|\s+at|\s+to)?[ :]+",re.I)


def directory(request,t,message,commit):
    sched._dispatcher(request)
    d=t["fields"]
    match=CREATE.search(message)
    if not commit:
        if match:
            d.clear()
            d["type"]=match[1].lower().replace("service ","")
        text=match[2] if match else message
        namepart=LABEL.split(text,maxsplit=1)[0]
        email, phone = EMAIL.search(text), PHONE.search(text)
        matches=list(LABEL.finditer(text))
        for i, mark in enumerate(matches):
            key=mark[1].lower().split()[0]
            value=text[mark.end():matches[i+1].start() if i+1<len(matches) else len(text)].strip(" ,;.")
            d[{"payment":"terms"}.get(key,key)]=value[:250]
        if email:
            d["email"]=email[0]
            namepart=namepart.split(email[0])[0]
        if phone:
            d["phone"]=phone[0]
            namepart=namepart.split(phone[0])[0]
        if text.lower().strip(" .")=="skip email":
            d.pop("email",None)
        if t.get("wait")=="email" and email:
            d["email"]=email[0]
        if "email" in d and not EMAIL.fullmatch(d["email"]):
            return ask(t,"email","What email address should I use? You can also say “skip email”.")
        if (not d.get("name") or match) and namepart.strip(" ,:."):
            name=namepart.strip(" ,:.")
            if d["type"]=="contact":
                pieces=re.split(r"\s+(?:at|for|with)\s+",name,maxsplit=1,flags=re.I)
                name=pieces[0]
                if len(pieces)>1:
                    d["company"]=pieces[1]
            d["name"]=name
        if not d.get("name"):
            return ask(t,"name","What name should I save? Include any email or phone you have.")
    kind=d["type"]
    name=d["name"]
    fields={"name":name,"email":d.get("email","")}
    crm=request.app.state.crm_store
    if kind=="contact" and d.get("company"):
        customers=[c for c in crm.list_customers() if c.get("company_name","").casefold()==d["company"].casefold()]
        if len(customers)>1:
            raise HTTPException(409,"Multiple customers share that name. Link the contact in the customer directory.")
        fields.update(company_name=d["company"],customer_id=customers[0]["id"] if customers else "")
    labels={"customer":"Customer","contact":"Contact","supplier":"Parts supplier","vendor":"Service vendor"}
    if not commit:
        shown=[f"{labels[kind]} · {name}"]+[f"{k.title()} · {v}" for k,v in d.items() if k not in {"name","type"} and v]
        return review(t,"\n".join(shown))
    if kind in ("customer","contact"):
        path=crm.customers_path if kind=="customer" else crm.contacts_path
        with file_transaction(path):
            existing=crm.list_customers() if kind=="customer" else crm.list_contacts()
            key="company_name" if kind=="customer" else "name"
            if any(str(x.get(key,"")).casefold()==name.casefold() and (kind=="customer" or
                   str(x.get("company_name") or "").casefold()==str(fields.get("company_name") or "").casefold()) for x in existing):
                return f"{name} is already in the {kind} directory."
            fields["phone_number"]=d.get("phone","")
            if kind=="customer":
                crm.create_customer(dict(fields,company_name=name,address=d.get("address",""),payment_terms=d.get("terms","")))
            else:
                crm.create_contact(fields)
    else:
        fields.update(phone=d.get("phone",""),address=d.get("address",""),payment_terms=d.get("terms",""))
        fn=po.create_supplier if kind=="supplier" else po.add_service_vendor
        fn(po.POInput(data=fields),request)
    return f"Saved {name} in the {labels[kind].lower()} directory."


def skills(request,t,m,pointer):
    sched._dispatcher(request)
    d=t["fields"]
    if RANK_PLAN.search(m) or d.get("rank_plan"):
        sched._dispatcher(request)
        d["rank_plan"]=True
        from app.services.pds_dispatch_ranks import suggest
        day=schedule.day_from(m)
        if not day:return ask(t,"day","Which date should I check for ranked dispatch recommendations?")
        rows=suggest(request,day)
        t["finished"]=True
        if not rows:return f"No open dispatches on {day}."
        return f"Dispatch suggestions for {day} (review only)\n"+"\n".join(
            f"#{r['number']} · {r['customer']} · "+(r['choice']['label'] if r['choice'] else "No available match")+
            (f" · Crew of {r['crew_size']}" if r['crew_size']>1 else "")+
            (" · Additional staff: "+", ".join(r['choice']['helpers']) if r['choice'] and r['choice']['helpers'] else "")+
            (f" · Still need {r['choice']['shortfall']}" if r['choice'] and r['choice']['shortfall'] else "") for r in rows)
    d["day"]=schedule.day_from(m) or d.get("day","")
    families=terms.families(m)
    if not families and not d.get("family") and (pointer or schedule.NUMBER.search(m)):
        job,question=find_job(request,t,m,pointer)
        if not job:
            return question
        families=terms.families(job.get("door_type")) or ([job["door_type"]] if job.get("door_type") in sched.DOOR_TYPES else [])
    if len(families)>1:
        return ask(t,"family","Which door type should I use for the crew suggestion?")
    if families:
        d["family"]=families[0]
    if not d.get("family"):
        return ask(t,"family","Which door type or job number should I use?")
    day=d["day"]
    ranked,loads=ranked_crew(request,d["family"],day)
    t["finished"]=True
    if not ranked:
        return f"I found no active technician with a saved {d['family']} rating"+(f" available to consider on {day}." if day else ".")
    return "Suggested for "+d["family"]+(f" on {day}" if day else "")+"\n"+"\n".join(p["name"]+(f" · {loads[p['name']]} scheduled stops" if day else "") for p in ranked[:3])


def attachment(request,t,m,pointer,commit):
    if not t.get("file"):
        return ask(t,"file","Attach the photo or PDF here. Include the job number if the ticket is closed.")
    meta,dest=files.read(request,t["file"],t["thread"])
    job,prompt=find_job(request,t,m,pointer)
    if not job:
        return prompt
    label=f"{job.get('customer') or 'Job'} · #{job.get('job_number')}"
    if not commit:
        return review(t,f"Attach {meta['name']} to {label}?")
    files.attach_job(request,job,meta,dest)
    return f"Attached {meta['name']} to {label}."


def return_visit(request,t,m,commit):
    from uuid import UUID
    from app.services import moses_dispatch_request as dispatch
    from app.services.moses_visit_tasks import crew_member
    from app.services.pds_visit_slot import primary_visit
    sched._dispatcher(request)
    store=request.app.state.calendar_store
    d=t["fields"]
    number=schedule.NUMBER.search(m) if not t.get("job") else None
    job=store.get_by_job_number(number[1]) if number else store.get_job(t.get("job",""))
    if not job or job.get("status")!="Dispatch":
        raise HTTPException(409,"Open the current dispatch ticket to select its visit.")
    t["job"]=job["id"]
    if not commit:
        d["day"]=schedule.day_from(m) or d.get("day","")
        if not d["day"]:
            return ask(t,"date","What day? You can include the crew and stop in the same reply.")
        stop=dispatch.STOP.search(m)
        if stop:
            d["order"]=dispatch.STOP_NUMBERS[stop[1].casefold()]
        crew=re.search(r"\b(?:with|crew is|assign(?:ed)? to) (.+?)(?=\s+(?:as |for )?(?:first|second|third|fourth|fifth) (?:job|stop)|[,;.]|$)",m,re.I)
        people=sched._people(request)
        if crew:
            ids=[]
            for name in re.split(r"\s+(?:and|&)\s+",crew[1],flags=re.I):
                matched=crew_member(name.strip(),people)
                if len(matched)!=1:
                    return ask(t,"names",f"Which technician did you mean by {name.strip()}? Say “with” and the crew names.")
                ids.append(matched[0]["id"])
            d["ids"]=list(dict.fromkeys(ids))
        if not d.get("ids"):
            fam=terms.families(job.get("door_type")) or ([job["door_type"]] if job.get("door_type") in sched.DOOR_TYPES else [])
            suggestions=ranked_crew(request,fam[0],d["day"])[0] if len(fam)==1 else []
            if suggestions:
                d["ids"]=[suggestions[0]["id"]]
            else:
                return ask(t,"names","Which crew should go? Say “with” and their names.")
        current=[primary_visit(job),*job.get("schedule_visits",[])]
        same=next((v for v in current if v.get("date")==d["day"]),None)
        d["visit"]=same["id"] if same else str(UUID(t["id"]))
        d["expected"]=same
        names=[next((p["name"] for p in people if p["id"]==i),i) for i in d["ids"]]
        if day_conflict(request,d,job["id"],names):
            return ask(t,"crew","That crew has approved leave or a conflicting stop. Choose another crew, day or stop.")
        suffix=f" · stop {d['order']}" if d.get("order") else " · "+(str((same or {}).get("time") or "time open"))
        return review(t,f"{job.get('customer','')} · #{job.get('job_number','')}\n{d['day']} · {', '.join(names)}{suffix}")
    with file_transaction(store.path):
        job=store.get_job(t["job"])
        if not job or job.get("status")!="Dispatch":
            raise HTTPException(409,"The job status changed. Open its current ticket.")
        roster={p["id"]:p["name"] for p in sched._people(request)}
        if not set(d["ids"])<=roster.keys() or day_conflict(request,d,job["id"],[roster[i] for i in d["ids"]]):
            raise HTTPException(409,"The crew’s availability changed. Review the plan again.")
        kwargs={"date":d["day"],"employee_ids":d["ids"],"expected":d["expected"]}
        if d.get("order"):
            kwargs.update(order=d["order"],time="")
        sched.save_visit(job["id"],d["visit"],sched.VisitChange(**kwargs),request)
    return f"Scheduled job #{job['job_number']} for {d['day']}."


def day_conflict(request,d,job_id,names):
    day=d["day"]
    off=request.app.state.timeoff_store.list_items(status="Approved",limit=100000)
    if any(r.get("employee_name","").casefold() in {n.casefold() for n in names} and
           r.get("start_date","")<=day<=(r.get("end_date") or r.get("start_date","")) for r in off):
        return True
    return bool(d.get("order") and any(str(v.get("visit_order") or "")==str(d["order"]) and
        v["id"]!=job_id and set(names).intersection(v["crew"]) for v in schedule.visits(request,day,{"person":"","label":"PDS"})))


def ranked_crew(request,family,day):
    ratings={p["id"]:(p.get("scheduling_profile") or {}).get("ratings",{}).get(family) for p in request.app.state.employees_store.list()}
    loads=Counter()
    away=set()
    if day:
        for visit in schedule.visits(request,day,{"person":"","label":"PDS"}):
            loads.update(visit["crew"])
        off=request.app.state.timeoff_store.list_items(status="Approved",limit=100000)
        away={row["employee_name"].casefold() for row in off if row.get("start_date","")<=day<=(row.get("end_date") or row.get("start_date",""))}
    ranked=[p for p in sched._people(request) if p["role"] in FIELD_ROLES and ratings.get(p["id"]) and p["name"].casefold() not in away]
    ranked.sort(key=lambda p:(-ratings[p["id"]],loads[p["name"]],p["name"]))
    return ranked,loads
