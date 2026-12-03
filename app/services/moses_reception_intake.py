"""Office call or email intake into the existing PDS dispatch register."""
import re

from fastapi import HTTPException

from app.services.job_history import editor_fields
from app.services.moses_office_documents import exact_words
from app.services.pds_conversation_tasks import ask, office_today, review

COMMAND = re.compile(r"^(?:(?:okay|hey|moses|please|can you|could you|let['’]s)[, ]+)*(?:open|log|start|take|create|make|enter)\s+(?:up\s+)?(?:a\s+|the\s+|this\s+)?(?:new\s+)?(?:service call|dispatch ticket|service ticket|reception intake|job(?! (?:description|note|status|number)))\b",re.I)
LABELS = {"customer":"customer","company":"customer","jobsite":"address","address":"address","contact":"contact",
          "caller":"contact","callback":"phone","phone":"phone","email":"email","issue":"job_notes","problem":"job_notes",
          "description":"job_notes","request":"job_notes"}
FIELDS = re.compile(r"(?:^|[.;,]\s*|\s+)\b("+"|".join(LABELS)+r")\s*[:=]\s*",re.I)
NEEDED = {"customer":"the customer name", "address":"the jobsite address","job_notes":"what needs service"}


def extract(message):
    matches=list(FIELDS.finditer(message))
    if matches:
        return {LABELS[m[1].lower()]:message[m.end():matches[i+1].start() if i+1<len(matches) else None].strip(" .;,")
                for i,m in enumerate(matches)}
    fields=exact_words(message,"Extract only explicitly supplied fields for a service call: customer (company), address "
                       "(jobsite), job_notes (reported problem), contact (caller), phone (callback number) and email.")
    return {k:v for k,v in fields.items() if k in LABELS.values()}


# A field correction belongs to the service call being taken, even before it has a job number.
EDIT_LABEL = r"(?:jobsite address|job description|customer name|contact name|phone number|"+ "|".join(LABELS) +r")"
EDIT_FIELD = re.compile(r"(?:^|[,;]\s*|\s+and\s+)(?:(?:actually|sorry|correction|no)[, :]+)?"
                        r"(?:(?:change|set|update|correct)\s+)?(?:the |our |their )?("+EDIT_LABEL+r")"
                        r"\s+(?:is(?: now)?|should be|to|will be)\s+", re.I)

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
    if not user.get("id") or request.state.auth_role not in {"office","office_admin"} or request.session.get("active_platform")!="pds":
        raise HTTPException(403,"PDS office access is required for reception intake.")
    fields=task["fields"]
    fields.setdefault("date",office_today().isoformat())
    if confirm:
        editor=editor_fields(request)
        job=request.app.state.calendar_store.create_job({**fields,**editor,"kind":"dispatch",
            "created_by":editor["last_modified_by"],"created_by_name":editor["last_modified_by_name"]},intake_id=task["id"])
        task.update(finished=True,job=job["id"])
        return f"Created dispatch #{job['job_number']} for {job['customer']}. The office can now assign the visit."
    from app.services import moses_schedule_lookup as schedule
    from app.services.pds_conversation_tasks import YES
    if YES.fullmatch(message) and task.get("wait"):
        return task.get("last_question") or "Please give the missing ticket detail."
    day=schedule.day_from(message)
    if day: fields["date"]=day
    new=correction(message) or extract(message)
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
        number=schedule.NUMBER.search(body)
        if number and re.search(r"\bjob number\s*#?\s*"+re.escape(number[1]),body,re.I):
            new["job_number"]=number[1]

    waiting=task.get("wait","")
    if not new and not COMMAND.match(message) and not day and (
            task.get("review") or waiting=="correction") and not re.fullmatch(r"(?:review|repeat|show)(?: it| the ticket)?[.!?]*",message,re.I):
        return ask(task,"correction","Which detail should I change? For example, say “the address is 68 Main Street” or “the contact is Dana.” Say “review the ticket” to see it again.")
    if waiting in NEEDED and not new and not COMMAND.match(message):
        if re.match(r"^(?:actually|correction|change|set|update)\b", message, re.I) and not correction(message):
            question = "What needs service?" if waiting == "job_notes" else "What is "+NEEDED[waiting]+"?"
            return ask(task, waiting, question+" You can also say “the address is” or “the contact is” followed by the correction.")
        new={waiting:message.strip()}
    if not new:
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
                   if j.get("date")==fields["date"] and company_key(j.get("customer"))==company_key(new["customer"]) and j.get("address")}
            if len(sites)==1:new["address"]=sites.pop()
    fields.update({k:v[:1200] for k,v in new.items() if v})
    missing=next((k for k in NEEDED if not fields.get(k)),None)
    if missing:
        return ask(task,missing,"What needs service?" if missing=="job_notes" else "What is "+NEEDED[missing]+" for this service call?")
    values=[f"{fields['customer']} · {fields['address']}",fields["job_notes"]]
    if fields.get("job_number"):
        values.insert(0,"Job #"+fields["job_number"])
    contact=" · ".join(fields[k] for k in ("contact","phone","email") if fields.get(k))
    if contact:
        values.append(contact)
    return review(task,"Create an unassigned dispatch ticket dated "+fields["date"]+"?\n"+"\n".join(values))
