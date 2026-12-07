"""Conversational shift handoff backed by current PDS tickets."""
import re

from fastapi import HTTPException
from app.services import pds_document_queue
from app.services.pds_quick_read import passages
from app.services.pds_visit_slot import open_work_bucket

QUEUES = {
    "needs_quote": "Estimates to prepare",
    "needs_invoice": "Invoices to prepare",
    "parts_on_order": "Parts on order",
    "scheduling": "Open dispatch",
}
FILTERS = {"estimates": "needs_quote", "quotes": "needs_quote", "invoices": "needs_invoice",
           "billing": "needs_invoice", "parts": "parts_on_order", "dispatch": "scheduling"}
INTRO = re.compile(r"(?:.*\b(?:morning|shift|office|dispatch) (?:handoff|briefing)|"
                   r"(?:what(?:'s| is) (?:on our plate|on deck)(?: (?:at pds|today|this morning))?|"
                   r"what (?:should (?:we|i)|do (?:we|i) need to) (?:tackle|work on|handle) first"
                   r"(?: (?:at pds|today|this morning))?))", re.I)
ORDINALS = ("first", "second", "third", "fourth", "fifth", "sixth")


def opening(message):
    return bool(INTRO.fullmatch(message.strip(" .!?")))


def work_queues(request):
    queues = {key: {} for key in QUEUES}
    jobs = pds_document_queue.job_index(request)
    document_steps = {"Needs field notes":"Collect the missing field notes.", "Needs parts pricing":"Verify parts pricing.",
                      "To prepare":"Prepare the document from the field notes.", "Draft ready":"Review the prepared draft."}
    for row in pds_document_queue.board(request)["rows"]:
        key = "needs_quote" if row["kind"] == "estimate" else "needs_invoice"
        if row["bucket"] in document_steps and row["job_id"] in jobs:
            queues[key][row["job_id"]] = document_steps[row["bucket"]]
    for ident, job in jobs.items():
        area = open_work_bucket(job)
        if area == "dispatch":
            queues["scheduling"][ident] = "Choose a visit date and crew."
        elif area == "parts_on_order":
            queues[area][ident] = "Check the purchase order and delivery before arranging the return visit."
    return jobs, queues


def card(job):
    return {key: job.get(key) or "" for key in ("id","job_number","customer","address","status","date")}


def handle(request, message, memo):
    text = message.strip(" .!?").casefold()
    start = opening(message)
    if not start and not memo:
        return None
    if request.state.auth_role not in {"office", "office_admin"}:
        if start:
            raise HTTPException(403, "Open the shift handoff with a PDS office account.")
        return None
    select = re.fullmatch(r"(?:(?:open|show me|take|use|let.s (?:take|look at)|tell me about) )?(?:the )?"
                          r"(first|second|third|fourth|fifth|sixth|[1-6])(?: (?:one|job|ticket))?", text)
    filtered = re.fullmatch(r"(?:(?:okay|and)[, ]+)?(?:show(?: me)?|what about|start with|just|focus on) "
                            r"(?:(?:just|the|our) )*(estimates|quotes|invoices|billing|parts|dispatch)(?: on order)?", text)
    more = text in {"show more", "more tickets", "next page", "show the next six"}
    explain = text in {"why that one", "why this one", "what should we do next", "what does it need", "what's holding it up"}
    if start or filtered or more:
        chosen = filtered[1] if filtered else ""
        group = memo.get("group", "") if more else FILTERS.get(chosen, "")
        jobs, queues = work_queues(request)
        ordered_ids = dict.fromkeys(ident for key, members in queues.items() if not group or key == group
                                    for ident in sorted(members, key=lambda i: (jobs[i].get("date") or "9999", i)))
        ordered = [jobs[i] for i in ordered_ids]
        seen = set(memo.get("seen", [])) if more else set()
        remaining = [j for j in ordered if j["id"] not in seen]
        page = remaining[:6]
        counts = "\n".join(f"{QUEUES[key]} · {len(jobs)}" for key, jobs in queues.items() if not group or group == key)
        title = QUEUES[group] if group else "PDS office handoff"
        lines = [f"{title}\n{counts}" if not group else counts]
        lines.extend(f"{i}. #{j['job_number']} · {j['customer']} · {j['status']}" for i,j in enumerate(page,1))
        if not page and more:
            lines.append("You’ve reached the end of this list.")
        choices = [{"text":"More tickets","label":"More tickets"}] if len(remaining)>len(page) else []
        ids = [j["id"] for j in page]
        cards = [dict(card(j),position=i, select_text=f"Open the {ORDINALS[i-1]} ticket") for i,j in enumerate(page,1)]
        return (dict(answer="\n".join(lines), display_answer=lines[0], ticket_view={"cards":cards},
                     task_choices=choices, read_only=True), {"group":group,"page":ids,"seen":sorted(seen.union(ids))})
    if not select and not explain:
        return None
    ids = memo.get("page", [])
    if select:
        pos = int(select[1])-1 if select[1].isdigit() else ORDINALS.index(select[1])
        ident = ids[pos] if pos < len(ids) else ""
    else:
        ident = memo.get("selected") or (ids[0] if len(ids)==1 else "")
    if not ident:
        return {"answer":"Which ticket on the list do you mean?", "read_only":True}, memo
    jobs, queues = work_queues(request)
    job = jobs.get(ident)
    if not job:
        return {"answer":"That ticket is no longer available. Ask for a fresh handoff.","read_only":True}, {}
    steps = [f"{QUEUES[key]} · {members[ident]}" for key,members in queues.items() if ident in members]
    lines = [f"#{job['job_number']} · {job['customer']} · {job['status']}"]
    for label, evidence in passages(job).items():
        lines.append(f"{label}: {evidence[0]}")
    if steps:
        lines.extend(steps)
    else:
        lines.append("This ticket is no longer in the handoff queues.")
    return {"answer":"\n".join(lines), "matches":[card(job)], "read_only":True}, dict(memo,selected=ident)
