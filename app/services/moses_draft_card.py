"""Editable fields for the current, versioned Moses draft."""
from datetime import date, time
from fastapi import HTTPException

INTAKE = ("customer","address","contact","caller_name","phone","email","date","job_notes")
TASK = ("title","date","notes","assignee")
TIMECARD = ("date","start","end","lunch_taken","lunch_start","lunch_end","notes")
COMPLETION = ("date","door_type","door_location","time_in","time_out","tech_notes","parts_used","additional_recommendations")
LEAD = ("date","door_type","door_location","time_in","time_out","recommendations","parts_required")


def card(task):
    if not task:
        return None
    fields = task["fields"]
    kind = task["kind"]
    if kind == "reception_intake":
        kind = task.get("entry_kind","dispatch")
        keys = TASK if kind == "task" else INTAKE
    elif kind == "personal_timecard":
        keys = TIMECARD
    elif kind == "form":
        if not task.get("job") or task.get("wait") == "attended":
            return None
        keys = LEAD if task.get("lead_form") else COMPLETION
    else:
        return None
    return {"linked_customer":bool(fields.get("customer_id")), **({"choices":task["directory_choices"]} if task.get("directory_choices") else {}), "kind":kind,"values":{key:fields.get(key,"") for key in keys},
            "person":fields.get("name") or fields.get("technician_name") or ""}


def apply(task, edits, request):
    draft = card(task)
    if not draft or not edits or set(edits) - set(draft["values"]):
        raise HTTPException(409,"Reopen the current draft before editing.")
    if task["kind"] == "reception_intake" and request.state.auth_role not in {"office","office_admin","lead","hybrid","tech"}:
        raise HTTPException(403,"Office access required.")
    normalized = {key:value.strip() for key,value in edits.items()}
    for key,value in normalized.items():
        if len(value) > (160 if key == "title" else 1200):
            raise HTTPException(422,"Shorten the "+key.replace("_"," ")+" field.")
        if not value:
            continue
        try:
            if key == "date":
                if date.fromisoformat(value).isoformat() != value:
                    raise ValueError
            if key in {"time_in","time_out","start","end","lunch_start","lunch_end"}:
                if time.fromisoformat(value).strftime("%H:%M") != value:
                    raise ValueError
            if key == "lunch_taken" and value not in {"yes","no"}:
                raise ValueError
            if key == "door_type":
                from app.services.calendar_store import DOOR_TYPES
                if value not in DOOR_TYPES:
                    raise HTTPException(422,"Choose a door type from the form.")
        except ValueError:
            raise HTTPException(422,"Check the "+key.replace("_"," ")+" field.")
    if task.get("helper") and "date" in normalized and normalized["date"] != task["helper"]["day"]:
        raise HTTPException(422,"Use the date of the visit you confirmed.")
    if draft["kind"] in {"dispatch","sales_lead"}:
        from app.services.moses_intake_directory import clear_links
        clear_links(task, normalized)
        task["edited_intake_fields"] = list(normalized)
    if "contact" in normalized and "caller_name" not in normalized and task["fields"].get("caller_name") == task["fields"].get("contact"):
        task["fields"].pop("caller_name", None)
    task["fields"].update(normalized)
    task.update(wait="",review=False)
