"""Draft from the conversation when the user asks for an estimate or invoice write-up."""
import os
import re
from app.services import assistant_shortcuts as shortcuts
from app.services.assistant_teaching import active_lessons
from app.services.assistant_memory import preference
from app.services.pds_roles import can_view_prices

DOC=r"(estimate|proposal|quote|invoice|billing write[- ]?up)"
HEADER=re.compile(r"^\s*(?:(?:please\s+)?(?:draft|write up|write|prepare|make)\s+(?:(?:me|this)\s+)?(?:an?\s+)?)?"+DOC+r"\s*[:.\-]?\s*$",re.I)
TRAILING=re.compile(r"(?:can (?:you|we) |please )?(?:turn|make|write|draft|put)\s+(?:this|these notes|that|it)(?:\s+up)?\s+(?:as|into|for)\s+(?:an?\s+)?"+DOC+r"\s*[?.!]*$",re.I)
WORK=re.compile(r"\b(install(?:ed)?|repair(?:ed)?|replace(?:d|ment)?|labor|hours?|parts?|door|closer|opening|measure(?:d)?|supply|furnish|materials?|service|technician)\b",re.I)
PROMPTS={"estimate":"What scope or field notes should I use for the estimate?",
         "invoice":"What completed work and field notes should I use for the invoice?"}


def kind(word):
    return "invoice" if word.casefold().startswith(("invoice","billing")) else "estimate"


def handle(request,payload):
    text=payload.message.strip()
    task=getattr(payload,"task_context",None)
    if getattr(task,"version",0) or getattr(task,"draft_edits",None) or getattr(payload,"action_context",{}):
        return None
    first,_,body=text.partition("\n")
    heading=HEADER.fullmatch(first)
    doc=kind(heading[1]) if heading else None
    notes=body.strip() if doc else ""
    if not doc:
        # Colon-delimited text, or a natural drafting request before or after field notes.
        inline=re.match(r"^(?:please\s+)?(?:(?:draft|write)\s+(?:an?\s+)?)?"+DOC+r"\s*:\s*(.+)$",text,re.I|re.S)
        if inline:
            doc,notes=kind(inline[1]),inline[2].strip()
        elif direct:=re.match(r"^(?:(?:please|can you)\s+)?(?:(?:draft|write|prepare)\s+(?:an?\s+)?)?"+DOC+r"\s+(?:for\s+)?((?:replac(?:e|ed|ing)|install(?:ed|ing)?|repair(?:ed|ing)?|furnish|supply|adjust(?:ed)?)\b.+)$",text,re.I|re.S):
            doc,notes=kind(direct[1]),direct[2].strip()
        elif tail:=TRAILING.search(text):
            doc,notes=kind(tail[1]),text[:tail.start()].strip(" \n.,:;")
        elif body and (match:=re.search(r"\b(?:turn|make|draft|write|need|prepare)\b.{0,65}?\b"+DOC+r"\b",first,re.I)):
            if not re.search(r"\b(send|email|post|upload|save|schedule|job #|open)\b",first,re.I):
                doc,notes=kind(match[1]),body.strip()
    history=payload.history or []
    if not doc and history and history[-1].get("role")=="assistant":
        doc=next((k for k,v in PROMPTS.items() if history[-1].get("content")==v),None)
        if doc:
            if text.casefold() in {"cancel","never mind","nevermind","stop"}:return {"answer":"Draft cancelled.","read_only":True}
            if text.endswith("?") or re.match(r"^(open|show|schedule|send|approve|switch)\b",text,re.I):return None
            notes=text
    if not doc:return None
    if request.session.get("active_platform") == "pds" and not can_view_prices(request):
        return {"answer":"The office can prepare documents from your completion or recommendation form.", "read_only":True}
    if not notes:
        previous=history[-2] if len(history)>=2 and history[-1].get("role")=="assistant" else {}
        recent=previous.get("content","") if previous.get("role")=="user" else ""
        if WORK.search(recent) and len(recent)>20 and not recent.endswith("?"):
            notes=recent
    if not notes and heading and getattr(task,"thread","") and request.session.get("active_platform")=="pds":
        # An explicit creation request in an office conversation should open a reviewable
        # document. The task engine collects the customer and work in either order.
        from app.services.moses_document_request import explicit_kind
        if explicit_kind(text) in {"estimate","invoice"}:
            return None
    if not notes:return {"answer":PROMPTS[doc],"read_only":True}
    scope=request.session["active_platform"]
    personal=shortcuts.read(shortcuts.location(request))
    item=next((personal[k] for k in (doc,"proposal" if doc=="estimate" else "billing write-up") if k in personal),None)
    if item:return {"answer":shortcuts.draft(item,notes),"read_only":True}
    title="Proposal Includes -" if doc=="estimate" else "Invoice Includes -"
    if not os.getenv("OPENAI_API_KEY","").strip():
        return {"answer":title+"\n"+notes,"read_only":True}
    instruction=("Use proposed scope and supplied quantities." if doc=="estimate" else
                 "Use past tense for completed work. Separate reported time, crew, parts and additional recommendations. Mark missing information.")
    voice=preference(request)
    lessons=active_lessons(request,scope)
    item={"instructions":f"Draft a {doc} using the heading {title}. {instruction} {voice} "
          +"\nSaved working preferences:\n"+"\n".join(lessons[-8:])[:2600],"example":""}
    return {"answer":shortcuts.draft(item,notes),"read_only":True}
