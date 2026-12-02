"""Office call or email intake into the existing PDS dispatch register."""
import re

from fastapi import HTTPException

from app.services.job_history import editor_fields
from app.services.moses_office_documents import exact_words
from app.services.pds_conversation_tasks import ask, office_today, review

COMMAND = re.compile(r"^(?:(?:okay|hey|moses|please|can you|could you|let['’]s)[, ]+)*(?:open|log|start|take|create|make|enter)\s+(?:up\s+)?(?:a\s+|the\s+|this\s+)?(?:new\s+)?(?:service call|dispatch ticket|service ticket|reception intake)\b",re.I)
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
    new=extract(message)
    waiting=task.get("wait","")
    if waiting in NEEDED and not new and not COMMAND.match(message):
        new={waiting:message.strip()}
    if not new:
        # A unique, explicitly named customer can be recognized without model access.
        names=[c["company_name"] for c in request.app.state.crm_store.list_customers()
               if c.get("company_name") and re.search(r"(?<!\w)"+re.escape(c["company_name"])+r"(?!\w)",message,re.I)]
        if len(names)==1:
            new["customer"]=names[0]
    fields.update({k:v[:1200] for k,v in new.items() if v})
    missing=next((k for k in NEEDED if not fields.get(k)),None)
    if missing:
        return ask(task,missing,"What is "+NEEDED[missing]+" for this service call?")
    values=[f"{fields['customer']} · {fields['address']}",fields["job_notes"]]
    contact=" · ".join(fields[k] for k in ("contact","phone","email") if fields.get(k))
    if contact:
        values.append(contact)
    return review(task,"Create an unassigned dispatch ticket dated "+fields["date"]+"?\n"+"\n".join(values))
