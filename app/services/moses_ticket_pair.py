"""Coordinate a file and a reviewed change on the same dispatch ticket."""
import re

from app.services import moses_chat_files, moses_schedule_lookup as schedule, moses_ticket_fields as tickets
from app.services.pds_conversation_tasks import ask, review, visible_job

BOUNDARY = re.compile(
    r"(?:\s*,?\s+(?:and(?:\s+(?:then|also|separately))?|as well as|then|separately,?)\s+|[.;]\s*)"
    r"(?=(?:please\s+)?(?:upload|attach|add|change|set|replace|update|edit|revise)\b)", re.I)
FILE = re.compile(r"\b(?:attach|upload|add)\b.*?\b(?:image|photo|picture|PDF|file|document)\b", re.I)


def commands(message):
    clauses = BOUNDARY.split(message, maxsplit=2)
    if len(clauses) != 2:
        return None
    for attachment, edit in (clauses, reversed(clauses)):
        kind = tickets.intent(edit)
        if kind and FILE.search(attachment) and not re.search(r"\b(?:don't|do not|never)\b", attachment, re.I):
            return attachment, edit, kind
    return None


def selector(clause):
    rest = clause[FILE.search(clause).end():]
    return re.sub(r"^\s*(?:please|here|to|for|on|of|the|this|that|same|current|job|ticket|it)\b"
                  r"(?:\s+(?:please|here|to|for|on|of|the|this|that|same|current|job|ticket|it)\b)*",
                  "", rest, flags=re.I).strip(" .,!")


def advance(request, task, message, pointer, confirm, uploaded):
    from fastapi import HTTPException
    if request.state.auth_role not in {"office", "office_admin"}:
        raise HTTPException(403, "Office access is required to change dispatch details.")
    if "edit" not in task:
        file_text, text, kind = commands(message)
        task["edit"] = {"kind":kind, "fields":{}, "inputs":[text]}
        task["edit_text"] = text
        task["file_selector"] = selector(file_text)
        task["phase"] = "target" if task["file_selector"] else "edit"
    edit = task["edit"]
    if task["phase"] == "target":
        lookup = task.setdefault("file_lookup", {"fields":{}})
        target, question = tickets.select_job(request, lookup, message if lookup.get("wait") else task["file_selector"], "")
        if not target:
            return ask(task, "job", "For the attachment: " + question)
        task["file_job"] = target["id"]
        task["phase"] = "edit"
    if task["phase"] == "edit":
        if uploaded and edit.get("last_question"):
            return "File selected. " + edit["last_question"]
        text = task.pop("edit_text", message)
        result = tickets.advance(request, edit, text, confirm, task.get("file_job") or pointer)
        if edit.get("job") and task.get("file_job") and edit["job"] != task["file_job"]:
            task["finished"] = True
            return "Those requests identify different tickets. Send each job separately so I can review the right attachment and description."
        if not confirm:
            task.update(review=bool(edit.get("review")), wait=edit.get("wait",""))
            edit["last_question"] = result
            return result + ("\nFile selected for this ticket." if task.get("file") else "\nYou can add the job photo or PDF now.")
        task.update(phase="file", job=edit["job"], updated_job=edit["updated_job"], review=False)
        prefix = result + "\n"
        confirm = False
    else:
        prefix = ""
    if not task.get("file"):
        return prefix + ask(task, "file", "Choose the photo or PDF for " + edit["fields"]["customer"] + ".")
    meta, dest = moses_chat_files.read(request, task["file"], task["thread"])
    job = request.app.state.calendar_store.get_job(task["job"])
    if not visible_job(request, job) or (job["customer"], job["job_number"]) != (edit["fields"]["customer"], edit["fields"]["number"]):
        raise ValueError("This ticket changed. Open it again before attaching the file.")
    label = f"{job['customer']} · #{job['job_number']}"
    if not confirm:
        return prefix + review(task, f"Attach {meta['name']} to {label}?")
    moses_chat_files.attach_job(request, job, meta, dest)
    task["finished"] = True
    return f"Attached {meta['name']} to {label}. Both tasks are complete."
