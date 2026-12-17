"""Reviewed updates to the dispatch ticket's customer reference and contact snapshot."""
import re

from fastapi import HTTPException
from app.services import moses_schedule_lookup as schedule
from app.services.file_transaction import file_transaction
from app.services.job_history import editor_fields
from app.services.calendar_store import STATUSES
from app.services import pds_document_activity as records
from app.services.moses_pds_intake import EMAIL, PHONE
from app.services.pds_conversation_tasks import YES, ask, review
from app.services.pds_estimate_intake import company_key

PO = r"(?:customer\s+)?(?:p\.?o\.?|purchase order)(?:\s+(?:number|reference|no\.?))?"
REF = r"(?=[A-Za-z0-9./_-]*\d)[A-Za-z0-9][A-Za-z0-9./_-]{0,70}"
FIELD = r"\b(?:job|ticket|visit|dispatch|invoice|customer)\b"
CONTACT = r"\b(?:site |job |customer )?contact(?: person| name)?\b"
CHANGE = r"\b(?:change|update|set|put|enter|add|replace|switch|use|save|correct)\b"


# These names correspond to editable fields on the dispatch, independent of issued documents.
DETAILS = {
    "status": ("Job status", r"(?:job |ticket |dispatch )?status"),
    "job_notes": ("Job description", r"(?:job|ticket|dispatch|work) (?:description|notes?)|description"),
    "office_notes": ("Office notes", r"office notes?"),
    "estimate_number": ("Estimate number", r"(?:estimate|quote) (?:number|reference|no\.?)|estimate\s*#"),
    "invoice_number": ("Invoice number", r"invoice (?:number|reference|no\.?)|invoice\s*#"),
    "address": ("Jobsite address", r"(?:jobsite|job site|job|service|ticket) address"),
}
STATUS_NAMES = {s.casefold(): s for s in STATUSES if s not in {"Additional Work","Complete/Additional Work"}}
STATUS_NAMES.update({"completed":"Complete", "to be quoted":"Quote", "needs quote":"Quote",
                     "parts ordered":"Parts on Order", "ready to dispatch":"Dispatch",
                     "complete and quote":"Complete/Quote", "complete quote":"Complete/Quote",
                     "complete with quote":"Complete/Quote", "complete slash quote":"Complete/Quote"})
STATUS_WORDS = "|".join(map(re.escape, sorted(STATUS_NAMES, key=len, reverse=True)))


def detail_field(text):
    # Match the first field being edited, before the value can mention another field.
    found = []
    for key, (_, pattern) in DETAILS.items():
        match = re.search(r"\b(?:" + pattern + r")(?=\W|$)",text,re.I)
        if match:
            found.append((match.start(), key, match))
    if found:
        _, key, match = min(found,key=lambda x:x[0])
        return key, match
    mark = re.search(r"\b(?:mark|move|set)\b.*?\b(?:job|dispatch|ticket|it)\b.*?\b(" + STATUS_WORDS + r")\b[.!? ]*$",text,re.I)
    return ("status",mark) if mark else ("",None)


def detail_input(text, key, match):
    tail=text[match.end():]
    if key in {"job_notes","office_notes"} and re.search(r"\b(?:append|add|include)\b",text[:match.start()],re.I):
        before=re.search(r"\b(?:append|add|include)\s+(.+?)\s+(?:in(?:to)?|to)\s+(?:the\s+)?$",text[:match.start()],re.I)
        if before and before[1].strip().casefold() not in {"it","this","that","a note"}:
            return before[1].strip(' ,"'),text[:before.start()]+tail
        value=re.sub(r"^[\s,:;=–—-]*(?:(?:that|also|saying|to (?:say|read))\b[,: ]*|[:=]\s*)*", "",tail,flags=re.I)
        if value.strip():
            return value.strip(),text[:match.start()]
    if key == "status":
        before=re.search(r"\bto\s+("+STATUS_WORDS+r")\s+(?:job\s+)?status\b",text,re.I)
        if before: return before[1],text[:before.start()]
        status=re.search(r"\b(" + STATUS_WORDS + r")\b[.!? ]*$",text,re.I)
        if status:
            return status[1],text[:status.start()]
    delimiter=re.search(r"(?:\b(?:to|is|reads?|says?)\s+|[:=]\s*)",tail,re.I)
    if not delimiter:
        return "",text
    start=match.end()+delimiter.end()
    proposed=text[start:].strip()
    if key in {"estimate_number","invoice_number"}:
        value=re.match(r"[# ]*([\w./-]+)",proposed)
        if value:
            return value[1].rstrip("."),text[:start]+proposed[value.end():]
    return proposed.strip(' "'),text[:start]


LINK_ACCOUNT=re.compile(r"\b(?:connect|link|match)\s+(?:it|this job|the job|the ticket)\s+(?:to|with)\s+(?:the )?(?:saved )?(?:customer|contact|account)\s+(.+?)[.!? ]*$",re.I)


def intent(text):
    if re.search(r"\b(?:what if|don't|do not|how (?:do|can)|who is|what is|did we|has anyone)\b",text,re.I):
        return ""
    if re.search(r"\b(?:completion|recommendation) (?:form|report)\b",text,re.I):
        return ""
    if LINK_ACCOUNT.search(text) and re.search(FIELD,text,re.I):
        return "ticket_account"
    field, marker=detail_field(text)
    if field=="job_notes" and marker[0].lower()=="description":
        # An unqualified description can also belong to a catalog item or document.
        tail=text[marker.end():].strip()
        if re.match(r"(?:of|for)\b",tail,re.I) and not re.match(
                r"(?:of|for) (?:the |this |our |that )?(?:job|ticket|dispatch)\b",tail,re.I):
            return ""
    if (field and (re.search(CHANGE,text,re.I) or re.search(r"\b(?:mark|move|edit|revise|append)\b",text,re.I) or
                   re.search(r"\b(?:number|reference) (?:for|on) .*\bis\b",text,re.I))
            and not re.search(r"\b(?:catalog|line item|estimate description|invoice description|part description|supplier status|(?<!on )order status)\b",text[:marker.end()],re.I)):
        return "ticket_detail"
    if re.search(CONTACT,text,re.I) and re.search(CHANGE,text,re.I) and not re.search(
            r"\b(?:notify|send|tell|let .* know|email (?:the|our)|scheduled for|arriv\w*|eta|remind)\b",text,re.I):
        if re.search(r"\bcontact(?: person| name)?\b.*\bto\b|\bas (?:the |our )?(?:new )?contact\b",text,re.I) or (
                re.search(FIELD,text,re.I) and re.search(r"\b(?:change|switch|replace|set)\b",text,re.I)):
            return "ticket_contact"
    if re.search(r"\b"+PO+r"\b",text,re.I) and not re.search(r"\b(?:supplier|vendor|draft|generate|put together|build|create|order parts)\b",text,re.I):
        if re.search(CHANGE,text,re.I) or (re.search(FIELD,text,re.I) and re.search(r"\bis\s+#?"+REF,text,re.I)):
            return "ticket_po"
    return ""


def value_from(text, contact):
    if contact:
        hit = re.search(CONTACT+r".*?\bto\s+(.+)",text,re.I) or re.search(
            r"\buse\s+(.+?)\s+as (?:the |our )?(?:new )?contact",text,re.I)
        if hit:
            return re.split(r"\s+(?:for|on|at)\s+(?:the |this |that |today|tomorrow|job|ticket)|[,;!?]|\s+(?:email|phone)\b",hit[1],maxsplit=1,flags=re.I)[0].strip(" .,")
        return ""
    hit = re.search(r"\b"+PO+r"\s*(?:is|to|=|:|#)\s*#?("+REF+r")",text,re.I) or re.search(
        r"\b"+PO+r"\b.*?\b(?:is|to)\s+#?("+REF+r")",text,re.I) or re.search(
        r"\b"+PO+r"\s+#?("+REF+r")",text,re.I)
    return hit[1].rstrip(".") if hit else ""


def select_job(request,task,selector,pointer):
    data=task["fields"]
    store=request.app.state.calendar_store
    saved=records._records(store.path,"Dispatch tickets","jobs")
    if task.get("job"):
        job=next((j for j in saved if j.get("id")==task["job"]),None)
        if not job:
            raise ValueError("This job is no longer available.")
        return job,""
    day=schedule.day_from(selector)
    if day:
        data["day"]=day
    if schedule.DAY.search(selector) and not day:
        return None,ask(task,"job","Which single visit date should I use?")
    if data.get("day"):
        rows=schedule.visits(request,data["day"],{"person":"","label":"PDS"})
    else:
        rows=saved
    by_id={j["id"]:j for j in rows if j.get("id") and not str(j.get("source","")).upper().startswith("LEGACY")}
    reference=schedule.DAY.sub(" ",selector)
    reference=re.sub(r"^\s*(?:hey[, ]+)?(?:moses[, ]+)?(?:(?:could|would|can) you[, ]+)?", "", reference, flags=re.I)
    number=schedule.NUMBER.search(reference)
    names=[j for j in by_id.values() if schedule.mentions_customer(reference,j)]
    if number:
        hits=[j for j in by_id.values() if j.get("job_number")==number[1]]
    elif names:
        hits=names
    else:
        # Remove only linking language. A different named customer must never
        # silently resolve to the foreground ticket or the only visit that day.
        site=re.sub(r"\b(?:please|the|this|that|open|current|job|dispatch|ticket|visit|invoice|today|date|on|of|for|at|in|my|is|s|and|can|you|to|a|it|new|with|from|customer|number|reference|site|contact|person)\b|"+PO+r"|"+CHANGE," ",reference,flags=re.I)
        site=" ".join(re.findall(r"[\w]+",site))
        index=re.fullmatch(r"(?:option )?(\d+)",site)
        if index and task.get("options"):
            options=task["options"]
            i=int(index[1])-1
            hits=[by_id[options[i]]] if 0<=i<len(options) and options[i] in by_id else []
        elif site:
            hits=[j for j in by_id.values() if schedule.site_matches(site,j)]
        elif pointer:
            hits=[by_id[pointer]] if pointer in by_id else []
        elif data.get("day"):
            hits=list(by_id.values())
        else:
            hits=[]
    if len(hits)==1:
        task["job"]=hits[0]["id"]
        return next(j for j in saved if j["id"]==task["job"]),""
    options=hits[:10]
    task["options"]=[j["id"] for j in options]
    prompt="Which dispatch ticket? Give me the customer and date or the job number."
    if options:
        prompt+="\n"+"\n".join(f"{i}. {j['customer']} · #{j.get('job_number','')}" for i,j in enumerate(options,1))
    elif data.get("day"):
        prompt="No matching dispatch on "+data["day"]+". Which job number or date should I check?"
    return None,ask(task,"job",prompt)


def directory_rows(path):
    payload=records._read(path,"Customer directory",None)
    rows=payload.get("items") if isinstance(payload,dict) else payload
    if not isinstance(rows,list) or any(not isinstance(row,dict) for row in rows):
        raise ValueError("Customer directory unavailable. Check the saved customer records.")
    return rows


def account_contacts(request,job):
    crm=request.app.state.crm_store
    key=company_key(job.get("customer"))
    accounts=[c for c in directory_rows(crm.customers_path) if key and company_key(c["company_name"])==key]
    if len(accounts)!=1:
        raise ValueError("This ticket needs one matching saved customer. Check its customer in the job editor.")
    account=accounts[0]
    return account,[p for p in directory_rows(crm.contacts_path) if
                    p.get("customer_id")==account["id"] or (not p.get("customer_id") and
                    company_key(p.get("company_name"))==key)]


def contact_values(contact):
    return dict(contact=contact["name"],email=contact.get("email") or "",
                phone=contact.get("phone_number") or "", cell_phone=contact.get("cell_phone") or "")


def advance(request,task,text,commit,pointer):
    if request.state.auth_role not in {"office","office_admin"}:
        raise HTTPException(403,"Office access is required to change dispatch details.")
    d=task["fields"]
    contact=task["kind"]=="ticket_contact"
    detail=task["kind"]=="ticket_detail"
    store=request.app.state.calendar_store
    if commit:
        with file_transaction(store.path):
            job=store.get_job(task["job"])
            if not job or (job.get("customer"),job.get("job_number")) != (d["customer"],d["number"]):
                raise ValueError("This ticket changed. Review it again.")
            if d.get("day") and not any(j["id"]==job["id"] for j in schedule.visits(request,d["day"],{"person":"","label":"PDS"})):
                raise ValueError("This visit moved. Review its date again.")
            if any((job.get(k) or "")!=v for k,v in d["before"].items()):
                raise ValueError("The ticket was edited after your review. Check its current details.")
            changes=d["changes"]
            if task["kind"]=="ticket_account":
                crm=request.app.state.crm_store
                with file_transaction(crm.customers_path):
                    account=next((r for r in directory_rows(crm.customers_path) if r.get("id")==changes["customer_id"]),None)
                    if not account or account["company_name"]!=changes["customer"] or (
                        "address" in changes and (account.get("address") or "").strip()!=changes["address"]):
                        raise ValueError("The saved customer changed. Review the link again.")
                    store.update_job(job["id"],{**changes,**editor_fields(request)})
                task["updated_job"]=dict(id=job["id"],**changes)
                return "Linked job #"+d["number"]+" to "+changes["customer"]+"."
            if contact:
                crm=request.app.state.crm_store
                with file_transaction(crm.contacts_path):
                    account,people=account_contacts(request,job)
                    if account["id"]!=d["account"]:
                        raise ValueError("The customer changed. Review the contact again.")
                    if d.get("contact_id"):
                        person=next((p for p in people if p["id"]==d["contact_id"]),None)
                        if not person or contact_values(person)!=changes:
                            raise ValueError("The saved contact changed. Review the contact again.")
                    else:
                        matches=[p for p in people if p["name"].casefold()==changes["contact"].casefold()]
                        if matches and (len(matches)!=1 or contact_values(matches[0])!=changes):
                            raise ValueError("A contact with that name already exists. Review the saved contact.")
                        if not matches:
                            crm.create_contact(dict(name=changes["contact"],email=changes["email"],phone_number=changes["phone"],
                                                    customer_id=account["id"],company_name=account["company_name"]))
                    store.update_job(job["id"],{**changes,**editor_fields(request)})
            else:
                if "po_number" in changes:
                    changes={**changes,"customer_po_confirmed":changes["po_number"]}
                store.update_job(job["id"],{**changes,**editor_fields(request)})
        task["updated_job"]=dict(id=job["id"],**changes)
        if detail:
            key=d["field"]
            return f"Updated {d['customer']} · #{d['number']}. {DETAILS[key][0]}: {changes[d['field_key']]}"
        return f"Updated {d['customer']} · #{d['number']}. "+("Job contact: "+changes["contact"] if contact else "Customer PO: "+changes["po_number"])
    wait=task.get("wait")
    selector=text
    if task["kind"]=="ticket_account":
        target=LINK_ACCOUNT.search(text)
        if target:
            d["account_name"]=target[1].strip()
            d["use_address"]=bool(re.search(r"\baddress\b",text[:target.start()],re.I))
            selector=text[:target.start()]
        elif task.get("wait")=="account":
            d["account_name"]=text.strip(" .")
        job,prompt=select_job(request,task,selector,pointer)
        if not job:return prompt
        accounts=[r for r in directory_rows(request.app.state.crm_store.customers_path)
                  if company_key(r.get("company_name"))==company_key(d.get("account_name"))]
        if len(accounts)!=1:
            return ask(task,"account","Which saved customer account? Enter its full company name.")
        account=accounts[0]
        changes=dict(customer_id=account["id"],customer=account["company_name"])
        if d.get("use_address") and (account.get("address") or "").strip():
            changes["address"]=account["address"].strip()
        d.update(customer=job["customer"],number=job["job_number"],changes=changes,before={k:job.get(k) or "" for k in changes})
        summary="Link "+job["customer"]+" · #"+job["job_number"]+" to "+account["company_name"]+"?"
        if "address" in changes:summary+="\nJobsite: "+(job.get("address") or "(empty)")+" → "+changes["address"]
        return review(task,summary)
    if detail:
        field,marker=detail_field(text)
        instruction=text[:marker.start()] if marker else text
        if wait not in {"value","job"} or field:
            if re.search(r"\b(?:append|add|include)\b",instruction,re.I):
                d["append"]=True
            elif re.search(r"\b(?:replace|overwrite|set|change)\b",instruction,re.I):
                d["append"]=False
        if field and (field == d.get("field") or not d.get("field") or intent(text)=="ticket_detail"):
            d["field"]=field
            value,selector=detail_input(text,field,marker)
            # Leave the named job before or after the field available for matching.
            selector=re.sub(r"\b(?:"+DETAILS[field][1]+r")(?=\W|$)"," ",selector,flags=re.I)
            selector=re.sub(r"\b(?:as|mark|edit|revise|append|move|reads?|says?)\b"," ",selector,flags=re.I)

        else:
            value=""
        if value:
            d["value"]=value
    else:
        value=value_from(text,contact)
    if value and not detail:
        # Exclude the proposed value before interpreting six-digit job numbers.
        at=text.lower().rfind(value.lower())
        selector=text[:at]+text[at+len(value):]
        d["value"]=value
        for k in ("contact_id","new_person"):
            d.pop(k,None)
    if wait=="value" and not value:
        d["value"]=text.strip(" .")
    if YES.fullmatch(text) and wait not in {"create"}:
        return task.get("last_question","Which ticket should I use?")
    job,prompt=select_job(request,task,selector,pointer)
    if not job:return prompt
    if str(job.get("source","")).upper().startswith("LEGACY"):
        raise ValueError("Select a current dispatch ticket.")
    d.update(customer=job.get("customer") or "",number=job.get("job_number") or "")
    title=f"{d['customer']} · #{d['number']}"
    value=d.get("value","")
    if detail:
        key=d.get("field")
        if key not in DETAILS:
            return ask(task,"field","Which job field should I change? You can say job status, description, office notes, jobsite address, estimate number or invoice number.")
        label=DETAILS[key][0]
        if not value or (key in {"job_notes","office_notes","address"} and len(value)>1500):
            return ask(task,"value",f"{title} · What should the {label.lower()} say?")
        if key == "status":
            value=STATUS_NAMES.get(value.casefold().strip(" ."),"")
            if not value or (value=="Sales Lead" and job.get("kind")!="sales_lead"):
                return ask(task,"value","Which status? Choose "+", ".join(s for s in STATUSES if s in STATUS_NAMES.values() and s!="Sales Lead")+".")
            if value=="Quote Sent":
                return ask(task,"value","Quote Sent is recorded when you issue the estimate. Choose another status or say “send the estimate” to review delivery.")
        if key in {"invoice_number","estimate_number"} and not re.fullmatch(REF,value):
            return ask(task,"value",f"What is the exact {label.lower()}?")
        if key=="estimate_number" and job.get("kind")=="sales_lead":
            return ask(task,"value","Estimate numbers are assigned on dispatch tickets. Use the sales lead’s estimate workflow for this ticket.")
        # Imported tickets may have both an original description and separate job notes.
        if key=="job_notes" and job.get("description"):
            db_key="description"
        else:
            db_key=key
        previous=job.get(db_key) or ""
        if d.get("append") and key in {"job_notes","office_notes"}:
            if value.strip() in [line.strip() for line in previous.splitlines()]:
                raise ValueError("That note is already on the ticket.")
            value=previous+("\n" if previous and not previous.endswith("\n") else "")+value
        changes={db_key:value}
        description=f"{label}: {previous or 'blank'} → {value}"
        if key in {"job_notes","office_notes"} and d.get("append"):
            description=f"{label} after adding the note:\n{value}"
        if key=="status" and previous=="Quote Sent" and value in {"Dispatch","Parts on Order","Complete/Quote","Complete","Done"}:
            description+="\nThis status change also records estimate approval on the ticket."
        d["field_key"]=db_key
    elif not contact:
        if not re.fullmatch(REF,value) or len(value)>70:
            return ask(task,"value",title+" · What is the exact customer PO reference?")
        changes={"po_number":value}
        description=f"Customer PO: {job.get('po_number') or 'blank'} → {value}"
    else:
        account,people=account_contacts(request,job)
        d["account"]=account["id"]
        if wait=="person" and not value_from(text,True):
            value=d["value"]=text.strip(" .")
        if not value or len(value)>100 or re.search(r"[<>\x00-\x1f]",value):
            return ask(task,"value",title+" · What is the contact’s name?")
        key=value.casefold()
        exact=[p for p in people if p["name"].casefold()==key or (p.get("email") or "").casefold()==key]
        matches=exact or [p for p in people if key in p["name"].casefold().split()]
        if len(matches)>1:
            names=", ".join(p["name"]+(" ("+p["email"]+")" if p.get("email") else "") for p in matches[:8])
            return ask(task,"person","Which saved contact? "+names+". Give me the full name or email.")
        if matches:
            person=matches[0]
            d["contact_id"]=person["id"]
            changes=contact_values(person)
            label="Change job contact"
        else:
            if not d.get("new_person") and wait!="create":
                task["choices"]=[{"text":"yes","label":"Create contact"}]
                return ask(task,"create",f"{value} isn’t listed under {account['company_name']}. Create this contact? Say yes or give me another name.")
            if wait=="create" and not YES.fullmatch(text):
                d["value"]=text.strip(" .");task["wait"]="value"
                return advance(request,task,text,False,pointer)
            d["new_person"]=True
            if wait=="create":
                return ask(task,"details","Give me the new contact’s email or phone, or say “name only”.")
            email,phone=EMAIL.search(text),PHONE.search(text)
            if not email and not phone and text.lower().strip(" .") not in {"name only","skip","skip details"}:
                return ask(task,"details","What email or phone should I save? You can say “name only”.")
            changes=dict(contact=value,email=email[0] if email else "",phone=phone[0] if phone else "",cell_phone="")
            label="Create customer contact and update dispatch"
        description=f"{label}: {job.get('contact') or 'blank'} → {changes['contact']}\nEmail: {changes['email'] or 'blank'} · Phone: {changes['phone'] or 'blank'}"
        if changes.get("cell_phone"):
            description += " · Cell: " + changes["cell_phone"]
    d["changes"]=changes
    d["before"]={k:job.get(k) or "" for k in changes}
    return review(task,title+"\n"+description)
