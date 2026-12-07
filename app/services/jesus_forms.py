"""Within-chat SDC forms. Answers live with the owning conversation."""
import json
import re
from fastapi import HTTPException
from app.services.file_transaction import atomic_write_text,file_transaction
from app.services.jesus_studio import require_studio
from app.services.jesus_threads import history,root

from app.services.jesus_reels import PLANNER, PUBLISH

EXPERIMENT = ["Question or observed problem", "Current behavior", "Proposed improvement", "How to test it", "Result and source"]
from app.services.jesus_series import FIELDS as SERIES_FIELDS

TEMPLATES={
    "Weekly posting schedule":SERIES_FIELDS,
    "Research notebook":EXPERIMENT,
    "Reel planner":PLANNER, "Reel publishing":PUBLISH,
    "Client software brief":["Client and workflow","Who uses it?","What should happen?","Example of a successful result"],
    "Service intake":["Customer","Service address and opening","Caller and callback","Reported issue"],
    "Marketing brief":["Brand","Audience","Message","Channel and deliverable"],
}


def schema(title,fields):
    labels=list(dict.fromkeys(label.strip() for label in fields))
    if not title.strip() or len(title)>100 or not 1<=len(labels)<=8 or any(not label or len(label)>80 for label in labels):
        raise ValueError("Use one to eight short field labels and a title.")
    return {"title":title.strip(),"fields":labels}


def requested(text):
    text = re.sub(r"^(?:(?:hey[, ]+)?atlas[, ]+|(?:could|would|can) you (?:please )?|please[, ]+)+", "", text.strip(), flags=re.I)
    from app.services.sdc_operations import intake
    if operation:=intake(text):
        return operation
    if not re.match(r"^(?:please )?(?:make|create|build|open|draft|design) (?:me )?(?:an? )?.{0,75}\bform\b",text,re.I):
        return None
    if ":" in text:
        title,raw=text.split(":",1)
        try:
            return schema(re.sub(r"^(?:please )?(?:make|create|build|open|draft|design) (?:me )?(?:an? )?","",title,flags=re.I),raw.split(","))
        except ValueError:
            return None
    for pattern,title in [(r"weekly posting schedule","Weekly posting schedule"),(r"research notebook|experiment","Research notebook"),(r"reel publishing","Reel publishing"),(r"reel","Reel planner"),(r"client|software|atlas|coding","Client software brief"),(r"intake|service|dispatch","Service intake"),(r"marketing|campaign|creative","Marketing brief")]:
        if re.search(pattern,text,re.I):
            return schema(title,TEMPLATES[title])
    return None


def complete(request,thread,turn,values,previous=None):
    require_studio(request)
    if not re.fullmatch(r"[a-f0-9-]{32,36}",thread) or not re.fullmatch(r"[a-f0-9-]{32,36}",turn):
        raise HTTPException(422,"Invalid conversation or form.")
    path=root(request)/(thread+".json")
    with file_transaction(path):
        data=history(request,thread)
        entry=next((row for row in data["turns"] if row["id"]==turn),None)
        form=(entry or {}).get("studio_form")
        if not form:
            raise HTTPException(404,"Form unavailable in this conversation.")
        if len(values)!=len(form["fields"]) or not any(v.strip() for v in values) or any(len(v)>500 for v in values):
            raise HTTPException(422,"Enter at least one answer and keep each answer within 500 characters.")
        values=[v.strip() for v in values]
        if "values" in form and values!=form["values"] and not (form["fields"]==EXPERIMENT and previous==form["values"]):
            raise HTTPException(409,"This form was already completed. Reopen the chat to see the saved answers.")
        if form.get("collection") and not form.get("record_id"):
            from app.services.sdc_operations import save_form
            record=save_form(request,thread,turn,form["collection"],values)
            form.update(record_id=record["id"],saved_label=f"Saved · {record['id'][:8]}")
        form["values"]=values
        atomic_write_text(path,json.dumps(data))
        return {"studio_form":form}
