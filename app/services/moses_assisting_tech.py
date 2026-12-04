"""Narrow field-only permission to append the signed-in helper's own paperwork."""
import re

from app.services import moses_schedule_lookup as dates
from app.services.pds_conversation_tasks import ask, employee
from app.services.pds_visit_slot import scheduled_visits, primary_visit


def eligible(request, job, day):
    return (request.state.auth_role in {"lead","tech"} and job and job.get("kind") == "dispatch"
            and not str(job.get("source", "")).upper().startswith("LEGACY")
            and str(job.get("status", "")).lower() not in {"canceled","cancelled","invoiced","done"}
            and day <= dates.office_today().isoformat()
            and any(v.get("date")==day for v in scheduled_visits([job])))


def confirmed(request, task, job):
    entry = task.get("helper") or {}
    return bool(entry.get("confirmed") and eligible(request, job, entry["day"])
                and entry["job"] == job["id"] and entry["user"] == request.state.auth_user["id"])


def resolve(request, task, words, pointer):
    """Return (job, question) for an identified helper request; otherwise use normal lookup."""
    if request.state.auth_role not in {"lead","tech"}:
        return None
    store = request.app.state.calendar_store
    entry = task.get("helper")
    if entry:
        job = store.get_job(entry["job"])
        if entry["user"] != request.state.auth_user["id"] or not eligible(request, job, entry["day"]):
            task["finished"] = True
            return None, "This visit changed. Ask the office to verify the ticket."
        number = dates.NUMBER.search(words)
        if number and number[1] != job.get("job_number"):
            return None, ask(task,"attended","This draft belongs to a different visit. Cancel it to start another form.")
        if not entry.get("confirmed"):
            if re.fullmatch(r"(?:no|nope|i (?:wasn't there|didn't help))[.! ]*",words,re.I):
                task["finished"] = True
                return None, "Canceled. No paperwork was filed."
            if not re.fullmatch(r"(?:yes|yeah|yep|i (?:went|was there|helped))(?:[, ]+(?:i )?(?:went there|was there|helped(?: out)?|assisted)(?: and helped(?: out)?)?)*(?: on site)?[.! ]*", words.strip(), re.I):
                return None, ask(task,"attended","Did you personally help on that visit? Say “yes, I helped” or cancel.")
            entry["confirmed"] = True
            task["job"] = job["id"]
            task["fields"]["date"] = entry["day"]
            task.pop("wait",None)
        return job, ""
    number = dates.NUMBER.search(words)
    day = dates.day_from(words)
    if not number and not pointer and day:
        # A named site and date may identify one active ticket. Never list other crews' work.
        matches = [j for j in store.list_jobs() if eligible(request,j,day) and j.get("customer")
                   and re.search(r"(?<!\w)"+re.escape(j["customer"])+r"(?!\w)",words,re.I)]
        if len(matches) != 1:
            return None
        job = matches[0]
    else:
        job = store.get_by_job_number(number[1]) if number else store.get_job(pointer) if pointer else None
    day = day or dates.office_today().isoformat()
    if not eligible(request,job,day):
        return None
    person = employee(request,"",True)[0]
    if not person or any(person["id"] in primary_visit(v)["employee_ids"] for v in scheduled_visits([job]) if v.get("date")==day):
        return None
    task["helper"] = {"job":job["id"],"day":day,"user":request.state.auth_user["id"],"confirmed":False}
    return None, ask(task,"attended",f"You weren’t scheduled on job #{job['job_number']} for {day}. Did you personally help on site? I can file your own completion form.")
