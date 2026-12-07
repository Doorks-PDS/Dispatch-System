"""Keep a draft invoice active while the dispatcher chooses a completed ticket."""
import re

from app.services.pds_spoken_reference import job_number

STATUS = re.compile(r"\b(?:status(?:\s+(?:is|of))?\s+['\"]?complete(?:d)?|completed? (?:jobs|tickets)|(?:jobs|tickets).{0,30}\b(?:marked|are|were) complete(?:d)?)\b", re.I)
ASK = re.compile(r"^(?:(?:and|okay|please|can you|could you|let me)\s+)*(?:what|which|show|list|choose|pick|see|find)\b", re.I)


def followup(request, task, message):
    if request.state.auth_role not in {"office", "office_admin"}:
        return None
    menu = task.get("invoice_choices", {})
    more = message.strip(" .?!").casefold() in {"more", "more jobs", "next page", "show more"}
    if (ASK.search(message) and STATUS.search(message)) or (menu and more):
        rows = sorted((j for j in request.app.state.calendar_store.list_jobs()
                       if str(j.get("status") or "").casefold() in {"complete", "completed"}
                       and j.get("kind") != "sales_lead"), key=lambda j: (j.get("date") or "",j["id"]), reverse=True)
        start = min(menu.get("next",0),max(0,len(rows)-1)) if more else 0
        page = rows[start:start+6]
        task["invoice_choices"] = {"ids":[j["id"] for j in page], "next":start+len(page)}
        cards = [{k:j.get(k,"") for k in ("id","customer","job_number","date","status","address")} for j in page]
        for i,card in enumerate(cards,1):
            card.update(position=i, select_text=f"Option {i}")
        choices = [{"label":"More jobs","text":"More jobs"}] if start+len(page)<len(rows) else []
        return {"answer": f"{len(rows)} completed tickets. Which one should I use for the invoice?" if rows else
                "There are no tickets marked Complete. You can still give me a job number or a customer for this invoice.",
                "ticket_view":{"cards":cards}, "task_choices":choices}
    if not menu:
        return None
    choice = re.fullmatch(r"(?:(?:use|choose|pick) )?(?:option |number )?(\d+|first|second|third|fourth|fifth|sixth)(?: one)?[.! ]*",message,re.I)
    ident = None
    if choice:
        names = "first second third fourth fifth sixth".split()
        value = choice[1].lower()
        index = int(value) if value.isdigit() else names.index(value)+1
        if 1 <= index <= len(menu["ids"]):
            ident = menu["ids"][index-1]
    ref = job_number(message)
    store = request.app.state.calendar_store
    if ref:
        row = store.get_by_job_number(ref)
        if row and row["id"] in menu["ids"]:
            ident = row["id"]
    if not ident:
        return None
    row = store.get_job(ident)
    if not row or (row.get("status") or "").lower() not in {"complete", "completed"}:
        return {"answer":"That ticket’s status changed. Ask for completed jobs again to refresh the list."}
    task.pop("invoice_choices",None)
    task.update(job=ident,wait="")
    return "Use job #"+str(row["job_number"])
