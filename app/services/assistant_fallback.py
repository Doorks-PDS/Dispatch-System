"""A bounded, read-only second route for unanswered factual questions."""
import hashlib
import json
import os
import re
import time
from pathlib import Path

import httpx

from app.services import assistant_dialogue as dialogue, public_research
from app.services.assistant_activity import report
from app.services.file_transaction import atomic_write_text, file_transaction
from app.services.moses_agent import web_enabled
from fastapi import HTTPException

# These public topics also give the assistant a publisher to offer during a provider outage.
# Text sent automatically comes from the public catalog, never a pasted record or chat history.
SOFTWARE = {
    "Render": "https://render.com/docs",
    "GitHub Actions": "https://docs.github.com/en/actions",
    "PostgreSQL": "https://www.postgresql.org/docs/current/",
    "OpenAI Codex": "https://developers.openai.com/codex/",
    "Gemini SDK": "https://ai.google.dev/gemini-api/docs/libraries",
    "OpenAI API": "https://developers.openai.com/api/docs/",
    "Twilio": "https://www.twilio.com/docs",
    "Resend": "https://resend.com/docs",
}
ASPECTS = {
    "persistent disks": r"(?:persistent|durable) (?:disks?|storage)",
    "health checks": r"health checks?", "deployment": r"deploy(?:ment|ing|s)?",
    "webhooks": r"webhooks?", "rate limits": r"rate limit(?:s|ing)?", "retry behavior": r"retr(?:y|ies)",
    "release notes": r"latest|release notes|new version", "function calling": r"function call(?:s|ing)?",
    "workflow artifacts": r"artifacts?", "backups": r"backups?", "documentation": r"documentation|manuals?",
}
UNANSWERED = re.compile(
    r"^(?:i (?:do(?:n[’']t| not) (?:know|have (?:a verified|enough|the information))|"
    r"(?:can[’']t|cannot|couldn[’']t|could not|was (?:not|unable) to) (?:verify|match|find|answer|complete|determine))|"
    r"(?:moses|atlas)(?: ai| business tools)? (?:is (?:not configured|not enabled|temporarily unavailable)|"
    r"are not enabled|could not complete)|here is your sdc snapshot:|i can help navigate|"
    r"(?:the |my )?(?:search|lookup|request) (?:failed|timed out))",re.I)
PRIVATE = re.compile(r"[@#/$\\]|https?:|\b(?:our|my|customer|client|employee|password|secret|api key|access token|invoice|ticket|"
                     r"account|address|tenant|visit|caller|job number|payroll|work order|file attached|on file|our repo)\b|"
                     r"\b\d{4}-\d+\b|\b\d{3}[- .]\d{3}[- .]\d{4}\b",re.I)
QUESTION = re.compile(r"\b(?:what|why|how|which|where|when|who|explain|tell me about|look up|find (?:me )?(?:a |the )?manual|can you explain)\b",re.I)
SIDE_EFFECT = re.compile(r"\b(?:send|submit|publish|push|delete|purchase|charge|reschedule|assign|approve|wire|unlock|cancel|bypass)\b",re.I)
STRUCTURED = ("reception_practice","internal_lookup","matches","technical_bins","assistant_review","field_draft","clarification","action_proposals",
              "document_proposals","document_drafts","job_proposals","work_plans","task_decision","active_task",
              "schedule_card","ticket_view","studio_form","research_sources","dialogue_recovery")


RELEASES = {"OpenAI Codex":"openai/codex", "Gemini SDK":"googleapis/python-genai", "OpenAI API":"openai/openai-python"}
PAGES = {
    ("Render","persistent disks"):("Render · Persistent disks","https://render.com/docs/disks"),
    ("Render","health checks"):("Render · Health checks","https://render.com/docs/health-checks"),
    ("GitHub Actions","workflow artifacts"):("GitHub · Workflow artifacts","https://docs.github.com/en/actions/concepts/workflows-and-actions/workflow-artifacts"),
}


# Operational answers must come from a workspace receipt, even if the primary provider fails.
BUSINESS_QUERY = re.compile(
    r"\b(?:to-?do list|sales report|sales inquir(?:y|ies)|dispatch|who (?:is|can|could) (?:come|go|take|cover)|"
    r"(?:crew|technician|staff|service) availability|time off|on (?:the |our )?(?:schedule|calendar)|"
    r"what happened (?:at|with)|status (?:of|on)|(?:last|next) visit|call ?back|who called|billing contact|"
    r"(?:jobs?|repairs?|payments?|orders?) (?:at|for|from)|(?:job|crew|order|payment) status|arrival time|when (?:can|will) (?:we|you|the crew)|parts on order|purchase order|shared number|"
    r"(?:our|their|my) (?:sales|inventory|schedule|parts|order)|was .* (?:sent|paid|scheduled))\b", re.I)


def internal_subject(request, text, platform):
    if platform not in ("pds","sdc") or request.session.get("active_platform")!=platform:
        return True
    import unicodedata
    normalized = " ".join(unicodedata.normalize("NFKC",text).casefold().split())
    if public_research.CONTROL.search(text) or public_research.ACTION.search(normalized):
        return True
    # Generic research about customer service software is a public topic.
    generic = normalized.replace("customer service software", "support software")
    from app.services.reception_chat import SITE, CONTACT_PHONE
    if PRIVATE.search(generic) or public_research.INTERNAL.search(generic) or BUSINESS_QUERY.search(generic) or SITE.search(generic) or CONTACT_PHONE.search(generic):
        return True
    state = getattr(getattr(request, "app", None), "state", None)
    records = []
    if platform == "pds" and hasattr(getattr(state, "crm_store", None), "list_customers"):
        records = state.crm_store.list_customers() + (state.crm_store.list_contacts() if hasattr(state.crm_store, "list_contacts") else [])
    elif platform == "sdc" and getattr(state, "data_dir", None):
        from app.routers import pds_parts_store, sdc_door_quotes, workspaces
        for kind in ("customers", "software_leads", "orders"):
            records.extend(workspaces.load(workspaces.location(request, "sdc", kind)))
        records.extend(sdc_door_quotes._read_existing(sdc_door_quotes._records_path(request)))
        # The SDC sales report also receives parts checkouts. Include older buyer
        # names even when their orders have moved off the report's first page.
        records.extend(pds_parts_store._load(pds_parts_store._orders_path(request)))
    if platform=="pds" and hasattr(getattr(state,"calendar_store",None),"list_jobs"):
        records = [*records,*state.calendar_store.list_jobs()]
    if platform=="pds" and hasattr(getattr(state,"employees_store",None),"list"):
        records = [*records,*state.employees_store.list()]
    actor=getattr(getattr(request,"state",None),"auth_user",None)
    if isinstance(actor,dict):
        records=[*records,actor]
    def canonical(value):
        return " "+" ".join(re.findall(r"[\w]+", str(value or "").casefold()))+" "
    query = canonical(normalized)
    for row in records:
        fields = row.get("data") if isinstance(row.get("data"),dict) else row
        for field in ("company", "company_name", "customer", "customer_name", "name", "contact", "address",
                      "full_name", "contact_name", "order_number", "work_order_number", "ref", "job_number",
                      "billing_address", "jobsite", "service_address", "estimate_number", "po_number", "invoice_number"):
            value = " ".join(str(fields.get(field) or "").casefold().split())
            if len(value) >= 3 and canonical(value) in query:
                return True
    return False


def catalog_query(text, request):
    from app.services.pds_reference_watch import DIRECTORIES
    for name, url in {**DIRECTORIES, **SOFTWARE}.items():
        if name=="Record":  # “record” is also an ordinary office verb.
            matched = re.search(r"\brecord (?:doors?|automatic)\b",text,re.I)
        else:
            term = name.removeprefix("BEA ").removeprefix("Command Access ")
            matched = re.search(r"(?<!\w)"+re.escape(term)+r"(?!\w)",text,re.I)
        if matched:
            aspects=[key for key,pattern in ASPECTS.items() if re.search(r"\b(?:"+pattern+r")\b",text,re.I)]
            if name=="Render" and not aspects and not re.search(r"\b(?:on|about|does|is|with) render\b|render\.com",text,re.I):
                continue
            title,url=next((PAGES[name,a] for a in aspects if (name,a) in PAGES),(name+" documentation",url))
            return " ".join([name,*aspects[:3]]), {"title":title,"url":url}
    if re.search(r"\b(?:manual|documentation|controller|closer|sensor|parts list)\b",text,re.I):
        from app.services import pds_technical_library as library
        # The reviewed public seed excludes private uploaded documents and customer equipment labels.
        try:
            docs,_=library._seed(request)
        except (HTTPException,OSError,ValueError):
            return "",None
        for doc in docs.values():
            url=doc.get("source_page_url") or doc.get("source_url") or ""
            model=next((m for m in doc.get("models",[]) if len(m)>=3 and re.search(
                r"(?<![\w-])"+re.escape(m)+r"(?![\w-])",text,re.I)),None)
            if model and url.startswith("https://"):
                return f"{doc['manufacturer']} {model} manufacturer documentation", {"title":doc["title"],"url":url}
    return "",None


def lookup(request, platform, topic, source, *, primary=True):
    """Reuse the same public lookup briefly. One search can run per topic and account at a time."""
    if not web_enabled(platform):
        return {"answer":"Live web search is off here. The publisher’s reference is available below.",
                "research_sources":[source]} if source else None
    folder=getattr(request.app.state,"data_dir",None)
    if not folder:
        return fetch(request,platform,topic,source,primary=primary)
    ident="cited-v2|"+platform+"|"+str(request.state.auth_user["id"])+"|"+topic.casefold()
    key=hashlib.sha256(ident.encode()).hexdigest()
    # Fixed cache slots bound storage even when a workspace sees many different topics.
    path=Path(folder)/"assistant_teaching"/"public_lookup_cache"/(key[:3]+".json")
    with file_transaction(path):
        record=json.loads(path.read_text()) if path.exists() else {}
        if record.get("key")==key and record.get("until",0)>time.time():
            return record["reply"]
        reply=fetch(request,platform,topic,source,primary=primary)
        ttl=900 if reply.get("lookup_status")=="cited" else 90
        atomic_write_text(path,json.dumps(dict(key=key,until=time.time()+ttl,reply=reply)))
        return reply


def fetch(request,platform,topic,source,*,primary=True):
    if primary and os.getenv("OPENAI_API_KEY","").strip():
        result=dialogue.public_search(request,"Search the web for "+topic,platform)
        if result and result.get("research_sources"):
            return {**result,"lookup_status":"cited"}
    if source and topic.endswith("release notes"):
        repo=next((repo for name,repo in RELEASES.items() if topic.startswith(name+" ")),None)
        if repo:
            report("Checking the publisher’s release")
            try:
                response=httpx.get("https://api.github.com/repos/"+repo+"/releases/latest",
                                   headers={"Accept":"application/vnd.github+json","User-Agent":"Doorks-Assistant"},timeout=4)
                response.raise_for_status()
                item=response.json()
                tag=item["tag_name"]
                if (re.fullmatch(r"[a-zA-Z0-9._+-]{1,100}",tag) and not item.get("prerelease") and not item.get("draft")
                    and item["html_url"]=="https://github.com/"+repo+"/releases/tag/"+tag):
                    return {"answer":f"The publisher lists {tag} as its latest stable release.",
                            "research_sources":[{"title":repo+" release","url":item["html_url"]}],"lookup_status":"cited"}
            except (httpx.HTTPError,KeyError,TypeError,ValueError):
                pass
    if source:
        return {"answer":"I couldn’t verify an answer from a live search. Here’s the publisher’s own reference.",
                "research_sources":[source],"lookup_status":"publisher_reference"}
    # A separate public index remains available if the model service is down. Report index hits as leads.
    report("Checking a public reference index")
    try:
        response=httpx.get("https://en.wikipedia.org/w/api.php",params=dict(action="query",format="json",
            list="search",srsearch=topic,srlimit=2,srprop=""),headers={"User-Agent":"Doorks-Assistant/7.11 (public reference lookup)"},timeout=4)
        response.raise_for_status()
        hits=response.json()["query"]["search"]
        sources=[{"title":row["title"].strip()[:180],"url":"https://en.wikipedia.org/?curid="+str(row["pageid"])}
                 for row in (hits[:2] if isinstance(hits,list) else [])
                 if isinstance(row,dict) and isinstance(row.get("title"),str) and row["title"].strip()
                 and not public_research.UNTRUSTED_CLAIM.search(row["title"])
                 and type(row.get("pageid")) is int and row["pageid"]>0]
    except (httpx.HTTPError,KeyError,TypeError,ValueError):
        sources=[]
    if sources:
        return {"answer":"I found these public references. I haven’t verified a direct answer from them.",
                "research_sources":sources,"lookup_status":"index_matches"}
    return {"answer":"I couldn’t verify an answer from the available sources. If you share the document or a link to it, I can work from that.",
            "lookup_status":"unverified"}


def recover(request,payload,result):
    platform=request.session.get("active_platform")
    if platform not in {"pds","sdc"} or any(result.get(key) for key in STRUCTURED):
        return result
    answer=str(result.get("answer") or "").strip()
    if answer and not UNANSWERED.search(answer):
        return result
    message=payload.message.strip()
    if len(message)>1200 or not QUESTION.search(message) or internal_subject(request,message,platform) or SIDE_EFFECT.search(message):
        return result
    if payload.action_context or getattr(payload.task_context,"attachment_id","") or getattr(payload.job_context,"job_id","") or getattr(payload.task_context,"job_id",""):
        return result
    if public_research.topic(message) is not None or result.get("task_version") and not result.get("read_only"):
        return result
    topic,source=catalog_query(message,request)
    if topic:
        recovered=lookup(request,platform,topic,source)
    else:
        # Unknown named entities may be private. The user can submit the displayed topic explicitly.
        if not web_enabled(platform):
            return result
        general=re.fullmatch(r"(?:in (?:physics|biology|chemistry|astronomy|mathematics|computer science|general engineering)|as a general knowledge question)[, ]+"
                             r"(?:what (?:is|are)|explain|how (?:does|do)) ([a-z -]{3,65})[.!?]*",message,re.I)
        if general:
            subject=re.sub(r"\s+work$","",general[1],flags=re.I).strip()
            recovered=lookup(request,platform,subject,None)
            return {**result,**recovered,"read_only":True}
        match=re.fullmatch(r"(?:what (?:is|are)|explain|tell me about|how (?:does|do))\s+([^?!.\n]{3,90})[.!?]*",message,re.I)
        if not match:
            return result
        subject=re.sub(r"\s+work$","",match[1],flags=re.I).strip()
        recovered={"answer":f"I couldn’t verify that here. Look up “{subject}” in public sources?",
                   "public_topic":subject}
    return {**result,**recovered,"read_only":True} if recovered else result


def after_explicit_search(request,message,platform,result):
    subject=public_research.topic(message)
    if (not subject or result.get("internal_lookup") or result.get("research_sources") or not web_enabled(platform)
            or len(subject)>450 or public_research.AMBIGUOUS.search(subject) or internal_subject(request,subject,platform)):
        return result
    topic,source=catalog_query(subject,request)
    return lookup(request,platform,topic or subject,source,primary=False)


def explicit(request,message,platform):
    match=re.fullmatch(r"Look up this public topic: ([^\n]{3,90})",message,re.I)
    if not match:
        return None
    if public_research.AMBIGUOUS.search(match[1]) or internal_subject(request,match[1],platform):
        return {"answer":"Which public product or topic should I look up?"}
    if not web_enabled(platform):
        return {"answer":"Live web search is off here."}
    topic,source=catalog_query(match[1],request)
    return lookup(request,platform,topic or match[1],source)

def answer_turn(request,payload,run):
    try:
        result=run()
    except HTTPException as exc:
        if exc.status_code not in {502,503,504} or not QUESTION.search(payload.message):
            raise
        # Authentication, permission errors and write failures retain their original semantics.
        candidate=recover(request,payload,{"answer":"I could not complete the lookup."})
        if not candidate.get("read_only"):
            raise
        return dict(candidate,workspace=request.session["active_platform"],matches=[],navigation=[])
    recovered=recover(request,payload,result)
    if not str(recovered.get("answer") or "").strip():
        if any(recovered.get(key) for key in STRUCTURED):
            return dict(recovered,answer="Here’s what I found.")
        return dict(recovered,answer="I didn’t get an answer on that pass. Which record or public topic should I check?",read_only=True)
    return recovered
