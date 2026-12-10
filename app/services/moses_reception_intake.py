"""Office call or email intake into the existing PDS dispatch register."""
import re

from fastapi import HTTPException

from app.services import moses_intake_directory as directory
from app.services.job_history import editor_fields
from app.services.pds_intake_date import explicit_visit_date
from app.services.moses_office_documents import exact_words
from app.services.pds_conversation_tasks import ask, review

COMMAND = re.compile(r"^(?:(?:okay|hey|moses|please|can you|could you|let['’]s)[, ]+)*(?:(?:open|log|start|take|create|make|enter)\s+(?:up\s+)?(?:a\s+|the\s+|this\s+)?(?:new\s+)?|(?:the |a )?new\s+)(?:service call|dispatch(?: ticket)?|service ticket|reception intake|sales lead|task|intake|job(?! (?:description|note|status|number)))\b",re.I)
LABELS = {"customer":"customer","company":"customer","jobsite":"address","address":"address","contact":"contact",
          "caller":"caller_name","on-site contact":"contact","onsite contact":"contact","callback":"phone","phone":"phone","email":"email","issue":"job_notes","problem":"job_notes",
          "description":"job_notes","request":"job_notes"}
FIELDS = re.compile(r"(?:^|[.;,]\s*|\s+)\b("+"|".join(LABELS)+r")\s*[:=]\s*",re.I)
NEEDED = {"customer":"the customer name", "address":"the jobsite address","job_notes":"what needs service"}


# A dispatcher may relay a call before explicitly asking for a ticket.
CALL_RELAY = re.compile(r"\b(?:(?:i |we )?(?:just )?(?:got|had|took|received) (?:a |another )?(?:phone |service )?call (?:from|about)|(?:just )?got off (?:the )?phone with|(?:just )?(?:called (?:in|us|the office|about|to report)|phoned (?:in|us|about))|(?:a |the )?customer (?:just )?called)\b",re.I)


def is_call_relay(text):
    named_call = re.search(r"\b([A-Z][a-z'-]+(?: [A-Z][a-z'-]+)?) just called(?:[,.! ]|$)",text,re.I)
    reported = bool(CALL_RELAY.search(text) or named_call and named_call[1].casefold().split()[-1] not in {"i","we","they","you"})
    return bool(reported and not re.search(r"\b(?:what if|for example|how (?:would|do)|did (?:we|they)|when did|can you find|look up|call history)\b",text,re.I))


def caller_details(request, message, fields):
    crm=getattr(request.app.state,"crm_store",None)
    if not hasattr(crm,"list_contacts"):
        return []
    caller=fields.get("contact","")
    records=crm.list_contacts()
    if not caller:
        named=[c for c in records if c.get("name") and re.search(r"(?<!\w)"+re.escape(c["name"])+r"(?!\w)",message,re.I)]
        names={directory.key(c["name"]):c["name"] for c in named}
        if len(names)==1:
            caller=next(iter(names.values()))
        else:
            first=re.search(r"\b(?:call from|phone with)\s+([\w'-]+)(?=\s*[,.;]|\s+(?:at|from|who|about|said|says|on)\b)",message,re.I)
            if first: caller=first[1]
    if not caller:
        return []
    fields["contact"]=caller
    matches=[c for c in records if directory.key(c.get("name"))==directory.key(caller)]
    if not matches and len(directory.key(caller).split())==1:
        matches=[c for c in records if directory.key(c.get("name")).split()[:1]==[directory.key(caller)]]
    accounts=crm.list_customers()
    def company(c):
        hits=[a for a in accounts if (a.get("id")==c["customer_id"] if c.get("customer_id") else directory.key(a.get("company_name"))==directory.key(c.get("company_name")))]
        return hits[0].get("company_name","") if len(hits)==1 else ""
    if fields.get("customer"):
        matches=[c for c in matches if directory.key(company(c))==directory.key(fields["customer"])]
    owners=sorted({company(c) for c in matches if company(c)})
    if len(owners)==1 and not fields.get("customer"):
        fields["customer"]=owners[0]
    if len(matches)==1:
        fields["contact"]=matches[0]["name"]
    return owners

def extract(message):
    matches=list(FIELDS.finditer(message))
    if matches:
        return {LABELS[m[1].lower()]:message[m.end():matches[i+1].start() if i+1<len(matches) else None].strip(" .;,")
                for i,m in enumerate(matches)}
    fields=exact_words(message,"Extract only explicitly supplied fields for a service call: customer (company), address "
                       "(jobsite), job_notes (reported problem), caller_name (who called), contact (on-site contact), phone (callback number) and email.")
    return {k:v for k,v in fields.items() if k in LABELS.values()}


# A field correction belongs to the service call being taken, even before it has a job number.
EDIT_LABEL = r"(?:jobsite address|job description|customer name|contact name|phone number|"+ "|".join(LABELS) +r")"
EDIT_FIELD = re.compile(r"(?:^|[,;]\s*|\s+and\s+)(?:(?:actually|sorry|correction|no)[, :]+)?"
                        r"(?:(?:change|set|update|correct)\s+)?(?:the |our |their )?("+EDIT_LABEL+r")"
                        r"\s+(?:is(?: now)?|should be|to|will be)\s+", re.I)

REVISIT_FIELDS = {"address":"address", "jobsite address":"address", "customer name":"customer",
                  "contact":"contact", "contact name":"contact", "phone":"phone", "phone number":"phone",
                  "email":"email", "job description":"job_notes"}
REVISIT = re.compile(
    r"(?:(?:hang on|hold on|wait|actually|sorry|no|please)[, ]+)*"
    r"(?:(?:(?:can|could) (?:we|I|you) )?(?:go back to|revisit|correct|change) (?:the |that |my )?"
    r"|(?:that(?:['’]s| is)|I (?:gave you|entered)) the wrong )"
    r"(" + "|".join(REVISIT_FIELDS) + r")[?.! ]*", re.I)


def correction(message):
    matches = list(EDIT_FIELD.finditer(message))
    if not matches or matches[0].start() or re.search(r"\b(?:job|ticket)\s*#?\s*(?:\d{4}-\d+|\d{6})\b", message, re.I):
        return {}
    alias = dict(LABELS, **{"jobsite address":"address", "job description":"job_notes",
                 "customer name":"customer", "contact name":"contact", "phone number":"phone"})
    return {alias[entry[1].casefold()]:message[entry.end():matches[i+1].start() if i+1<len(matches) else None].strip(" .,;")
            for i,entry in enumerate(matches)}

def advance(request, task, message, confirm):
    user=request.state.auth_user or {}
    if not user.get("id") or request.state.auth_role not in {"office","office_admin","lead","hybrid"} or request.session.get("active_platform")!="pds":
        raise HTTPException(403,"A PDS lead, hybrid or office account is required for dispatch intake.")
    fields=task["fields"]
    from app.services import moses_schedule_lookup as schedule
    command = COMMAND.match(message)
    if not task.get("entry_kind"):
        task["entry_kind"] = ("task" if command and re.search(r"\btask$",command[0],re.I)
            else "sales_lead" if command and re.search(r"sales lead$",command[0],re.I)
            else "choose" if command and re.search(r"new intake$",command[0],re.I) else "dispatch")
    if task["entry_kind"] == "choose":
        selected = {"dispatch":"dispatch","sales lead":"sales_lead","task":"task"}.get(message.casefold())
        if not selected:
            task["choices"]=[{"text":label,"label":label} for label in ("Dispatch","Sales lead","Task")]
            return ask(task,"kind","What came in?")
        task["entry_kind"]=selected
        message=""
    if task["entry_kind"] == "task":
        if request.state.auth_role not in {"office", "office_admin"}:
            raise HTTPException(403,"Office access is required for calendar tasks.")
        return calendar_task(request,task,message,confirm,command)
    if "date" in task.get("edited_intake_fields", []):
        task["explicit_visit_date"] = fields.get("date", "")
    previous_date = fields.get("date", "")
    fields["date"] = task.get("explicit_visit_date", "")
    if confirm and previous_date != fields["date"]:
        return review(task, "The visit date is blank. Save this ticket in Open Work?")
    lead = task["entry_kind"] == "sales_lead"
    if confirm:
        # The operator approves the exact fields in the reviewed draft.
        editor=editor_fields(request)
        from app.services.pds_job_log import directory_links
        fields.pop("job_number", None)
        directory_links(getattr(request.app.state, "crm_store", None), fields)
        job=request.app.state.calendar_store.create_job({**fields,**editor,"pds_register":True,"kind":task["entry_kind"],"intake_calendar_date":fields["date"],
            "created_by":editor["last_modified_by"],"created_by_name":editor["last_modified_by_name"]},intake_id=task["id"])
        task.update(finished=True,job=job["id"])
        return f"Created {'sales lead' if lead else 'dispatch'} #{job['job_number']} for {job['customer']}. The office can now assign the visit."
    from app.services.pds_conversation_tasks import YES
    if YES.fullmatch(message) and task.get("wait"):
        return task.get("last_question") or "Please give the missing ticket detail."
    revisit = REVISIT.fullmatch(message)
    if revisit:
        label = revisit[1].lower()
        return ask(task, REVISIT_FIELDS[label], "What "+label+" should I use?")
    day = explicit_visit_date(message)
    ambiguous_day=False
    if COMMAND.match(message) and not re.search(r'(?im)^\s*(?:from|sent|subject):',message):
        spoken_day=re.search(r'\bput it on\s+(.+)$',message,re.I)
        if spoken_day:
            candidates=list(schedule.DAY.finditer(spoken_day[1]))
            ambiguous_day=len(candidates)>1
            if len(candidates)==1:
                day=explicit_visit_date('Schedule it for '+candidates[0][0])
    if task.get('wait')=='visit_day' and schedule.DAY.fullmatch(message.strip(' .')):
        day=explicit_visit_date('Schedule it for '+message.strip(' .'))
    if day:
        fields["date"] = task["explicit_visit_date"] = day
    elif re.fullmatch(r"(?:please )?(?:(?:leave|keep) (?:it |this job )?)?(?:unscheduled|undated|no date|in open work)(?: for now)?[.! ]*", message, re.I):
        fields["date"] = task["explicit_visit_date"] = ""
    new=correction(message) or (extract(message) if message else {})
    if COMMAND.match(message):
        body=message[COMMAND.match(message).end():]
        # Spoken labels end at the next label, so keep punctuation inside street addresses.
        segments=re.split(r"(?:[.!?]\s+|,\s+(?=and the ))(?=(?:the |and the )?(?:job number|contact|address|job description|description)\b)",body,flags=re.I)
        customer=re.search(r"\bfor\s+(?:the customer\s+)?(.+)",segments[0],re.I)
        if customer:
            value=re.sub(r"^tomorrow[, ]+|^today[, ]+", "",customer[1],flags=re.I)
            value=re.split(r"\s+(?:on|for)\s+(?="+schedule.DAY.pattern+r")|[.!?]",value,maxsplit=1,flags=re.I)[0].strip(" ,.")
            if value and not schedule.DAY.fullmatch(value) and value.lower() not in {"me","the customer"}:
                new.setdefault("customer",value)
        for fragment in segments[1:]:
            match=re.match(r"(?:and )?(?:the )?(job number|contact|address|job description|description)\s*(?:is going to be |will be |is |:)?\s*(.+)",fragment,re.I)
            if match:
                field={"job number":"job_number","job description":"job_notes","description":"job_notes"}.get(match[1].lower(),match[1].lower())
                new[field]=match[2].strip(" .")
        # Dictation may arrive without punctuation, or with a correction in the same breath.
        spoken=re.compile(r"(?:^|[.,; ]+)(?:(?:and|actually|sorry)\s+)*(?:the |our |their )?(customer name|jobsite address|job description|callback number|contact|address|issue|problem|phone|email)\s+(?:is(?: now)?|will be|should be)\s+",re.I)
        labels=list(spoken.finditer(body))
        if labels:
            first=body[:labels[0].start()]
            company=re.search(r"\bfor\s+(.+)",first,re.I)
            if company and not schedule.DAY.search(company[1]) and not re.search(r"[:=]",company[1]):
                new["customer"]=company[1].strip(" ,.")
            for i,match in enumerate(labels):
                value=body[match.end():labels[i+1].start() if i+1<len(labels) else None]
                value=re.split(r"[,.; ]+\b(?:put it on|schedule (?:it|this) (?:on|for))\b",value,flags=re.I)[0]
                value=re.sub(r"[,.; ]+(?:actually|sorry|and|but)$","",value.strip(" ,.;"),flags=re.I)
                key={"customer name":"customer","jobsite address":"address","job description":"job_notes","callback number":"phone"}.get(match[1].lower(),LABELS.get(match[1].lower()))
                if value and key:new[key]=value.strip(" ,.;")
        number=schedule.NUMBER.search(body)
        if number and re.search(r"\bjob number\s*#?\s*"+re.escape(number[1]),body,re.I):
            new["job_number"]=number[1]

    waiting=task.get("wait","")
    if message and not new and not COMMAND.match(message) and not day and (
            task.get("review") or waiting=="correction") and not re.fullmatch(r"(?:review|repeat|show)(?: it| the ticket)?[.!?]*",message,re.I):
        return ask(task,"correction","Which detail should I change? For example, say “the address is 68 Main Street” or “the contact is Dana.” Say “review the ticket” to see it again.")
    if waiting in REVISIT_FIELDS.values() and not new and not COMMAND.match(message):
        if re.match(r"^(?:actually|correction|change|set|update)\b", message, re.I) and not correction(message):
            question = "What needs service?" if waiting == "job_notes" else "What is "+NEEDED.get(waiting, "the "+waiting)+"?"
            return ask(task, waiting, question+" You can also say “the address is” or “the contact is” followed by the correction.")
        new={waiting:message.strip()}
    if not new and message and getattr(request.app.state,"crm_store",None):
        # A unique, explicitly named customer can be recognized without model access.
        names=[c["company_name"] for c in request.app.state.crm_store.list_customers()
               if c.get("company_name") and re.search(r"(?<!\w)"+re.escape(c["company_name"])+r"(?!\w)",message,re.I)]
        if len(names)==1:
            new["customer"]=names[0]
    if re.search(r"\b(?:same location|same address|previous job)\b",message,re.I):
        companies=re.findall(r"\b(?:it['’]s going to be|it is going to be|the customer is)\s+([\w &'-]+?)(?:[.,]|$)",message,re.I)
        named=[name.strip() for name in companies if not re.match(r"(?:at|the address|that|on|for|today|tomorrow)\b",name,re.I)]
        if len(named)==1:
            new["customer"]=named[0]
        contact=re.search(r"\b(?:the )?contact (?:is going to be|will be|is)\s+([^.,]+)",message,re.I)
        if contact:
            new["contact"]=contact[1].strip()
        issue=re.search(r"\bfor them,\s*they(?:['’]re| are)\s+(.+?)(?:,\s*and we(?:['’]ll| will)\s+schedule\b|$)",message,re.I)
        if issue:
            new["job_notes"]=issue[1].strip(" .,")
        explicit=re.search(r"\b(\d+ (?:East |West |North |South )?[^.]+?\b\d{5})\b",message,re.I)
        if explicit:new["address"]=explicit[1].strip()
        if new.get("customer") and not new.get("address"):
            from app.services.pds_estimate_intake import company_key
            sites={j.get("address") for j in request.app.state.calendar_store.list_jobs()
                   if (not fields["date"] or j.get("date")==fields["date"]) and company_key(j.get("customer"))==company_key(new["customer"]) and j.get("address")}
            if len(sites)==1:new["address"]=sites.pop()
    if command:
        # Resolve the natural customer/address/issue boundaries before updating the draft.
        text = message[command.end():].strip()
        site = re.search(r"\b(?:at (?:the (?:jobsite |site )?address )?|(?:the )?(?:jobsite |site )?address (?:is )?)(?=\d)",text,re.I)
        if site:
            customer = re.sub(r"^for (?:the customer )?", "", text[:site.start()].strip(" ,."),flags=re.I).strip(" ,.")
            if customer and not schedule.DAY.search(customer) and ":" not in customer:
                new["customer"] = customer
            pieces = re.split(r"(?:[.;]\s*|,?\s+and\s+)(?=(?:their|the|they|we|our|its|(?:front|back|rear|lobby|side|main|entry|automatic|storefront|garage|office|loading dock) (?:doors?|gate|entrance)\b|door (?:sticks|binds|won.t|doesn.t|is))\b)",text[site.end():],maxsplit=1,flags=re.I)
            if len(pieces) == 2:
                new["address"] = pieces[0].strip(" .,")
                if not re.search(r"\b(?:issue|problem|(?:job )?description)\s*(?:is\b|[:=])", text, re.I):
                    new["job_notes"] = pieces[1].strip(" .,")
            elif not re.search(r"(?:\b(?:phone|contact|email|issue|description|actually|sorry)\b|[:;])",pieces[0],re.I):
                new["address"] = pieces[0].strip(" .,")
    if is_call_relay(message):
        problem=re.search(r"\b(?:says?|said|reported|reports|called (?:us |in )?(?:about|to report)|calling because)\s+(?:that\s+)?(.+)",message,re.I)
        if problem and not new.get("job_notes"):
            new["job_notes"]=problem[1].strip(" .,")
        site=re.search(r"\b(?:at|address is|jobsite is)\s+(\d+\s+.+?)(?=\s*[,.;]\s*(?:(?:he|she|they)\s+(?:said|says?)|the (?:door|gate))\b|[.;]\s+|$)",message,re.I)
        if site and not new.get("address"):
            new["address"]=site[1].strip(" .,")
    onsite = re.search(r"\bon[- ]?site contact(?: is| will be|:|=)\s*([^,;.]+)", message, re.I)
    if onsite:
        new["contact"] = onsite[1].strip()
    named = re.search(r"\b(?:call from|phone with)\s+([\w’'-]+(?: [\w’'-]+){0,2}?)(?=[,.;]| at | from | who | about | said |$)", message, re.I)
    if named:
        new.setdefault("caller_name", named[1].strip())
    new.pop("job_number", None)
    fields.pop("job_number", None)
    owners=[]
    if is_call_relay(message) or new.get("caller_name") or new.get("contact") or (waiting=="customer" and fields.get("contact")):
        probe=dict(fields,**new)
        if new.get("caller_name"):
            probe["contact"] = new["caller_name"]
        owners=caller_details(request,message,probe)
        if probe.get("customer"):
            new["customer"] = probe["customer"]
        if probe.get("contact"):
            if new.get("caller_name") or (is_call_relay(message) and not onsite):
                new["caller_name"] = probe["contact"]
            if not new.get("contact") and not fields.get("contact"):
                new["contact"] = probe["contact"]
    if (new.get("phone") or is_call_relay(message)) and not new.get("customer") and not fields.get("customer"):
        from app.services.reception_evidence import account_matches
        number = re.search(r"(?<!\d)(?:\+?1[ .-]*)?\(?[2-9]\d{2}\)?[ .-]*\d{3}[ .-]*\d{4}(?!\d)", message)
        phone = new.get("phone") or (number[0] if number else "")
        if phone and getattr(request.app.state, "crm_store", None):
            candidates, _ = account_matches(request, {"phone":phone, "contact":new.get("caller_name","")})
            new["phone"] = phone
            if len(candidates) == 1:
                new["customer"] = candidates[0]["company_name"]
    changes = {k:v[:1200] for k,v in new.items() if v}
    directory.clear_links(task, changes)
    fields.update(changes)
    directory.resolve(request, task, set(changes) | set(task.pop("edited_intake_fields", [])))
    if ambiguous_day or (waiting=="visit_day" and not day):
        return ask(task,"visit_day","Which date should I use for this visit?")
    missing=next((k for k in NEEDED if not fields.get(k)),None)
    sites=task.get("directory_choices",{}).get("address",[])
    if missing=="address" and len(sites)>1:
        return ask(task,missing,"Which jobsite address should I use? "+ " · ".join(sites[:5]))
    if missing=="customer" and len(owners)>1:
        return ask(task,missing,"Which company called? "+", ".join(owners)+".")
    if missing:
        return ask(task,missing,"What needs service?" if missing=="job_notes" else "What is "+NEEDED[missing]+" for this service call?")
    values=[f"{fields['customer']} · {fields['address']}",fields["job_notes"]]
    if fields.get("job_number"):
        values.insert(0,"Job #"+fields["job_number"])
    if fields.get("caller_name") and directory.key(fields["caller_name"]) != directory.key(fields.get("contact")):
        values.append("Called in by " + fields["caller_name"])
    contact=" · ".join(fields[k] for k in ("contact","phone","email") if fields.get(k))
    if contact:
        values.append(contact)
    kind = "sales lead" if lead else "unassigned dispatch ticket"
    when = f" for {fields['date']}" if fields["date"] else " in Open Work"
    return review(task, f"Create this {kind}{when}?\n" + "\n".join(values))


def calendar_task(request,task,message,confirm,command):
    from app.routers.pds_calendar_tasks import TaskEdit, save
    from app.services import moses_schedule_lookup as schedule
    from app.services.pds_conversation_tasks import employee
    fields=task["fields"]
    if confirm:
        save(TaskEdit(id=task["id"],date=fields.get("date") or None,title=fields["title"],
                      notes=fields.get("notes",""),employee_id=fields.get("employee_id",""),
                      po_number=fields.get("po_number",""), repeat_months=fields.get("repeat_months",0),
                      repeat_days=fields.get("repeat_days",0)),request)
        task["finished"]=True
        when="for "+fields["date"] if fields.get("date") else "in Open work"
        return f"Created calendar task {fields['title']} {when}."
    day=schedule.day_from(message)
    if day:
        fields["date"]=day
    text=message[command.end():].strip(" .,;:") if command else message
    freq=re.search(r"\b(?:every (day|week|month|year)|(daily|weekly|monthly|yearly))\b",text,re.I)
    if freq:
        unit=(freq[1] or freq[2]).lower()
        fields["repeat_days"]=1 if unit in ("day","daily") else 7 if unit in ("week","weekly") else 0
        fields["repeat_months"]=1 if unit in ("month","monthly") else 12 if unit in ("year","yearly") else 0
        if not fields.get("date"):
            from app.services.pds_sick_leave import office_today
            fields["date"]=office_today().isoformat()
        text=text[:freq.start()]+text[freq.end():]
    po=re.search(r"\bPO-\d+\b",text,re.I)
    if po: fields["po_number"]=po[0].upper()
    open_date=re.search(r"(?:^|[,;. ]+)(?:(?:but |and )?(?:leave|keep) (?:it |that |this )?)?(?:unscheduled|undated|without a date|no date(?: yet)?|in (?:the )?open work)(?: for now)?[. !]*$",text,re.I)
    if open_date:
        fields["date"]=""
        text=text[:open_date.start()].rstrip(" ,;.")
    labels=re.compile(r"(?:^|[.;,]\s*|\s+)(?:the )?(title|notes?|assignee)\s*(?::|is |to )\s*",re.I)
    matches=list(labels.finditer(text))
    for index,match in enumerate(matches):
        key=match[1].casefold()
        fields["notes" if key.startswith("note") else key]=text[match.end():matches[index+1].start() if index+1<len(matches) else None].strip(" .;,")
    if not matches and (command or task.get("wait")=="title"):
        title=schedule.DAY.sub("",text)
        title=re.sub(r"^(?:to |for |called )|(?:\s+on|\s+for)\s*$","",title,flags=re.I).strip(" ,.")
        if title: fields["title"]=title
    if not fields.get("title"):
        return ask(task,"title","What should the calendar task say?")
    if len(fields["title"])>160:
        return ask(task,"title","Shorten the task title to 160 characters.")
    if task.get("wait")=="assignee" and text and not matches:
        fields["assignee"]=text
    fields.pop("employee_id",None)
    if fields.get("assignee"):
        found,_=employee(request,fields["assignee"])
        if not found:
            return ask(task,"assignee","Which employee should receive the task? Use their full name or clear the assignee.")
        fields.update(assignee=found["name"],employee_id=found["id"])
    when=fields.get("date") or "Open work · no date"
    if fields.get("repeat_days") or fields.get("repeat_months"):
        interval=fields.get("repeat_days") or fields["repeat_months"]
        when+=f" · every {interval} "+("day(s)" if fields.get("repeat_days") else "month(s)")
    return review(task,f"Create calendar task · {when} · {fields.get('assignee') or 'Unassigned'}\n"+fields["title"]+("\n"+fields["notes"] if fields.get("notes") else ""))
