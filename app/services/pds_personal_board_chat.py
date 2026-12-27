"""Summarize the signed-in office employee's work and prepare selected estimate and invoice drafts."""
import json
import re
from contextlib import nullcontext

from fastapi import HTTPException
from app.services.pds_roles import can_view_prices

from app.routers import moses_action_center, pds_calendar_tasks
from app.services import pds_moses_batch
from app.services.file_transaction import atomic_write_text, file_transaction
from app.services.pds_conversation_tasks import conversation_file
from app.services.pds_sick_leave import office_today

TODAY = re.compile(r"(?:what(?:'s| is) (?:on )?my (?:to[- ]?do list|plate|workload)|(?:show|give|read) (?:me )?my (?:to[- ]?do list|tasks|open paperwork)|what should i work on)(?: (?:for )?today)?(?: look like)?(?: today)?", re.I)
PREPARE = re.compile(
    r"(?:put|prepare|draft|create|make|start) (?:drafts? (?:of|for) )?"
    r"(?P<which>(?:(?:all|those|these|my|the|four|one|two|three|five|six|[0-9]{1,4}) ){1,5})"
    r"(?P<documents>estimates?(?: and invoices?)?|invoices?(?: and estimates?)?)"
    r"(?: (?:in|into|as) (?:a |separate )?drafts?)?", re.I)
COUNTS = "zero one two three four five six".split()
BOARD = {"target":"personal_draft_board","label":"Open My Draft Board","kind":"estimate"}


def answer(message, links=None, changed=False):
    return {"workspace":"pds","answer":message,"read_only":not changed,"matches":[],"navigation":links or [BOARD]}


READINESS = re.compile(
    r"(?:(?:what(?:'s| is)|which|show(?: me)?|list|check|are|how many) "
    r"(?:(?:all|our|the|my|of|are|is|any|drafts?|invoices?|estimates?|and|or) ){0,11}"
    r"(?:ready (?:to (?:email|send|go)|for (?:email|review))|drafts?|draft (?:invoices?|estimates?))"
    r"(?: (?:in|on) (?:the |my )?draft board| today)?|"
    r"(?:send|email) (?:all |my |the )*(?:ready )?(?:invoices?|estimates?)(?: and (?:invoices?|estimates?))?"
    r"(?: (?:that are |that're )?ready(?: to (?:send|email))?)?)",re.I)


def readiness(request,text):
    """Report the same draft-board checks used at delivery. Never stage or send."""
    words=text.lower().split()
    personal="my" in words
    kinds=[k for k in ("invoice","estimate") if k in words or k+"s" in words] or ["invoice","estimate"]
    mixed=len(kinds)==2 or "ready" in words or words[0] in ("send","email")
    board=moses_action_center.billing_tickets(request,saved=mixed,personal=personal)
    rows=[r for r in board["rows"] if r["kind"] in kinds and not r.get("deferred")
          and not (r.get("upload_receipt") or {}).get("uploaded") and not r.get("upload")
          and (not mixed or r.get("delivery_lane")=="Ready to email" or not r["number"] and r["draft"])]
    # The newer batch review permits customer email before a QuickBooks sync.
    def eligible(row):
        return row.get("can_stage") or row.get("verify_lines") or row.get("delivery_lane")=="Ready to email"
    links=[]
    lines=[]
    if mixed:
        links.append(dict(target="personal_draft_board" if personal else "billing_board",
                          kind="mail",label="Review email batch"))
    for kind in kinds:
        group=[r for r in rows if r["kind"]==kind]
        ready=sum(bool(eligible(r)) for r in group)
        lines.append(f"{kind.title()}s · {ready} ready for email review · {len(group)-ready} to prepare or check")
        links.append(dict(target="personal_draft_board" if personal else "billing_board",
                          kind=kind,label=("My " if personal else "")+kind.title()+" drafts"))
    for r in [r for r in rows if not eligible(r)][:3]:
        reason=(r.get("issues") or r.get("supplier_holds") or [r["bucket"]])[0]
        lines.append(f"#{r['job_number']} · {r['customer']} · {reason}")
    if any(eligible(r) for r in rows):
        lines.append("Select the drafts on the board and check each recipient before sending.")
    lines.append("Nothing sent.")
    return answer("\n".join(lines),links)


def handle(request,payload):
    if (not can_view_prices(request) or getattr(payload.job_context,"job_id","")
            or getattr(payload.task_context,"job_id","") or getattr(payload.task_context,"attachment_id","")):
        return None
    text = re.sub(r"^(?:(?:okay|ok|hey moses|moses|please|go ahead and|can you|could you)[ ,]+)+", "", payload.message.strip(), flags=re.I).strip(" .!?").replace("’","'")
    if READINESS.fullmatch(text) and re.search(r"\b(?:drafts|invoices?|estimates?|ready (?:to (?:email|send)|for email))\b",text,re.I):
        return readiness(request,text)
    listing = TODAY.fullmatch(text)
    command = PREPARE.fullmatch(" ".join(text.split()))
    if not listing and not command:
        return None
    ctx = payload.task_context
    if not ctx and command:
        return answer("Open My Draft Board and select the documents to prepare.",[dict(BOARD,kind=k) for k in ("estimate","invoice") if k in command["documents"].lower()])
    base = conversation_file(request,ctx.thread) if ctx else None
    path = base.parent / "personal_board" / base.name if base else None
    with file_transaction(path) if path else nullcontext():
        state = json.loads(path.read_text()) if path and path.exists() else {}
        if ctx and state.get("turn") == ctx.turn:
            if state.get("text") != text:
                raise HTTPException(409,"This message ID was already used")
            return state["result"]
        rows = moses_action_center.billing_tickets(request,personal=True)["rows"]
        estimates = {r["job_id"]:r for r in rows if r["kind"]=="estimate" and not r["number"] and not r["deferred"]}
        invoices = {r["job_id"]:r for r in rows if r["kind"]=="invoice" and not r["number"] and not r["deferred"]}
        if listing:
            day = office_today()
            try:
                tasks = pds_calendar_tasks.listing(request,mine=True)["items"]
            except HTTPException as exc:
                if exc.status_code not in {403,409}:
                    raise
                tasks = []
            items = [r for r in rows if not r["number"] and not r["deferred"]]
            n_estimates = len(estimates)
            n_invoices = sum(r["kind"]=="invoice" for r in items)
            lines = [f"{n_estimates} estimate{'s' if n_estimates!=1 else ''} and {n_invoices} invoice{'s' if n_invoices!=1 else ''} on your personal board."]
            lines += [f"{r['kind'].title()} · #{r['job_number']} · {r['customer']} · {r['bucket']}" for r in items]
            lines += [f"Task · {r['title']} · {r['date'] or 'Unscheduled'}" for r in tasks if not r["date"] or r["date"]<=day.isoformat()]
            links = [BOARD] + [{"target":"job","job_id":r["job_id"],"label":f"Open #{r['job_number']} · {r['customer']}"} for r in items]
            result = answer("\n".join(lines),links)
            state["estimates"] = {k:r["revision"] for k,r in estimates.items()}
            state["invoices"] = {k:r["revision"] for k,r in invoices.items()}
            if ctx:
                result['task_choices'] = [
                    {"label":f"Prepare {len(group)} {kind} draft{'s' if len(group)!=1 else ''}",
                     "text":f"Draft those {len(group)} {kind}s"}
                    for kind,group in (("estimate",estimates),("invoice",invoices)) if group]
        else:
            which = command["which"].lower().split()
            kinds = [k for k in ('estimate','invoice') if k in command['documents'].lower()]
            labels = ' and '.join(k+'s' for k in kinds)
            groups = {"estimate":estimates,"invoice":invoices}
            # A reference to a previous list must never sweep in new assignments.
            listed = bool(set(which)&{"those","these","the"})
            if 'invoice' in kinds and not listed and 'my' not in which:
                return None
            links = [dict(BOARD,kind=k,label=f"Review my {k}s") for k in kinds]
            if listed and not all(k+'s' in state for k in kinds):
                return answer(f"Ask me for your to-do list to check which {labels} to draft.",links)
            count=next((int(w) if w.isdigit() else COUNTS.index(w) for w in which if w.isdigit() or w in COUNTS),None)
            selected=[(k,ident,revision) for k in kinds for ident,revision in (
                state[k+'s'].items() if listed else ((i,r['revision']) for i,r in groups[k].items()))]
            if count is not None and len(selected)!=count:
                return answer(f"Your list contains {len(selected)} eligible {labels}. Open My Draft Board to select the ones you meant.",links)
            if not selected:
                return answer(f"You have no eligible {labels} to prepare.",links)
            lines = []
            changed = False
            for kind,ident,revision in selected:
                row = groups[kind].get(ident)
                if not row:
                    lines.append(f"A listed {kind} left your board. Refresh your to-do list.")
                    continue
                label = f"{kind.title()} · #{row['job_number']} · {row['customer']}"
                if kind=="invoice" and row.get("estimate_choices") and (not row["draft"] or row.get("estimate_pending")):
                    choices=", ".join(row["estimate_choices"])
                    lines.append(f"{label} · Choose a linked estimate ({choices}) or field paperwork on the Draft Board.")
                    continue
                if row["draft"] and not row["multi"]:
                    lines.append(f"{label} · Existing draft" + (" · "+" · ".join(row["issues"]) if row["issues"] else ""))
                    continue
                try:
                    packet = pds_moses_batch.prepare(request,kind,ident,revision,personal=True)
                except HTTPException as exc:
                    if exc.status_code not in {403,404,409,422}:
                        raise
                    lines.append(f"{label} · {exc.detail}")
                    continue
                changed = True
                issues = list(dict.fromkeys(packet.get("issues",[]) + row["issues"] + row.get("supplier_holds",[])))
                lines.append(f"{label} · Draft prepared" + (" · "+" · ".join(issues) if issues else ""))
            links.append(dict(BOARD,kind="mail",label="Review email batch"))
            result = answer("\n".join(lines+["Nothing sent."]),links,changed=changed)
        if path:
            state.update(text=text,turn=ctx.turn,result=result)
            atomic_write_text(path,json.dumps(state))
        return result
