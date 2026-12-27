"""Private reception practice and customer reply drafting using workspace evidence."""
import hashlib
import json
import re
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from app.services.file_transaction import atomic_write_text, file_transaction
from app.services.moses_intake_directory import key
from app.services.reception_evidence import phone_context, phone_key

START = re.compile(r"\b(?:practice|practise|rehearse|role[ -]?play|simulate)\b.{0,45}\b(?:call|reception|inquir|customer)|\btest (?:a |the |our )?(?:phone call|receptionist|reception flow|reception call|customer call|call intake)\b|\b(?:pretend|imagine) (?:i.m|i am|you.re|you are) (?:a |the )?(?:caller|customer|receptionist)",re.I)
DRAFT = re.compile(r"\b(?:(?:write|draft|prepare|help me (?:write|answer|respond to)) (?:a |an |the |this )?(?:reply|response|customer inquiry)|(?:how (?:do|should|would) (?:i|we|you) (?:reply|respond)|reply to (?:this|the) (?:caller|customer|inquiry)))\b", re.I)
END = re.compile(r"^(?:(?:end|stop|finish|cancel|exit)(?: (?:this|the))?(?: (?:rehearsal|practice|call|task|role[ -]?play))?|we.re done)[.! ]*$", re.I)
HUMAN = re.compile(r"\b(?:human|real person|someone in (?:the )?office|(?:speak|talk|transfer me|put me through) (?:with|to) (?!the ai)\w+)",re.I)
CONTACT_PHONE = re.compile(r"(?<!\d)(?:\+?1[ \-.]*)?\(?[2-9]\d{2}\)?[ .-]*\d{3}[ .-]*\d{4}(?!\d)")
SITE = re.compile(r"\b\d{1,6}\s+(?:[\w'-]+\s+){0,6}(?:street|st|road|rd|drive|dr|way|lane|ln|avenue|ave|boulevard|blvd)\b(?:,?\s*(?:suite|ste|unit)\s*[\w-]+)?",re.I)
ISSUE = re.compile(r"\b(?:glass|door|closer|lock|panel|repair|hinge|gate|operator|shattered|broken|quote|estimate|demo|software|parts?|order|shipping)\b",re.I)
REFERENCE = re.compile(
    r"\b(?:(?:order|inquiry|quote)\s+(?:reference|ref|number|no\.?)|reference|ref|order|inquiry)"
    r"(?:\s+is)?[\s:#]+([a-z\d][a-z\d-]{1,63})\b", re.I)


def spoken_reference(text):
    for match in REFERENCE.finditer(text):
        value = match[1].casefold()
        if any(c.isdigit() for c in value) or re.fullmatch(r"[a-f]{8}|[a-f]{32}", value):
            return value
    return ""


def scoped_customers(request,scope):
    if scope=="pds":
        return [r.get("company_name","") for r in request.app.state.crm_store.list_customers()]
    from app.routers import workspaces as ws
    records=ws.load(ws.location(request,"sdc","customers"))+ws.load(ws.location(request,"sdc","software_leads"))
    return [str(r.get("company") or r.get("company_name") or r.get("name") or "") for r in records]


def collect(request, scope, text, fields):
    words = " "+key(text)+" "
    names = [n for n in scoped_customers(request,scope) if n and " "+key(n)+" " in words]
    supplied = re.search(r"(?:calling from|(?:i|we) work (?:at|for)|my company is|company(?: is|:)|i.m (?:with|at)|i am (?:with|at)|(?:actually|sorry)[, ]+(?:it.s|we.re with))\s+([^.,;!?]{2,100})", text,re.I)
    company = (max(names,key=len) if len(set(names))==1 else "") or (re.split(r"\s+(?:at \d|and |about |because |our )",supplied[1],flags=re.I)[0].strip() if supplied else "")
    if company and not CONTACT_PHONE.search(company):
        if fields.get("company") and key(company)!=key(fields["company"]):
            for field in ("contact","phone","address","reference","new_site","issue","crew_size","requested_day"):
                fields.pop(field,None)
        fields["company"]=company
    numbers = CONTACT_PHONE.findall(text)
    if numbers:
        correction = re.search(r"\b(?:actually|correction|instead|I meant|scratch that|use this one)\b", text, re.I)
        corrected = CONTACT_PHONE.findall(text[correction.end():]) if correction else []
        fields["phone"] = corrected[-1] if corrected else numbers[0]
    if site:=SITE.search(text):
        fields["address"]=site[0]
    if not site and (suite:=re.search(r"\b(?:suite|unit) (?:is )?([\w-]+)",text,re.I)) and fields.get("address"):
        fields["address"]=re.sub(r",?\s*(?:suite|ste|unit) [\w-]+$","",fields["address"],flags=re.I)+", Suite "+suite[1]
    if who:=re.search(r"\b(?:my name is|this is|the caller is)\s+([^,.;!?]+)",text,re.I):
        fields["contact"]=re.split(r"\s+(?:from|with|at|calling|and|my)\b",who[1],flags=re.I)[0].strip()[:160]
    for category,pattern in (("parts",r"\bparts? (?:orders?|inquir\w*|quotes?|store)\b"),("doors",r"\b(?:door quote|custom doors?|saddleback doors?)\b"),
                             ("software",r"\b(?:atlas|software|demo)\b"),("orders",r"\b(?:production order|door order|wood order)\b")):
        if re.search(pattern,text,re.I):
            if category != fields.get("category"):
                fields.pop("reference",None)
            fields["category"]=category
            break
    if reference := spoken_reference(text):
        fields["reference"] = reference
    if ISSUE.search(text):
        fields["issue"]=text[:750]
    if re.search(r"\b(?:two|2)[ -](?:people|person|technician|tech)|\bpair of techs",text,re.I):
        fields["crew_size"]=2
    if match:=re.search(r"\b(today|tomorrow|monday|tuesday|wednesday|thursday|friday|saturday|sunday|\d{4}-\d{2}-\d{2})\b",text,re.I):
        fields["requested_day"]=match[0].lower()


def studio_context(request, fields):
    from app.routers import workspaces as ws
    from app.routers import sdc_door_quotes as doors
    from app.services.sdc_order_documents import ORDER_REF_FIELDS
    names=scoped_customers(request,"sdc")
    account=key(fields.get("company")); name=key(fields.get("contact")); number=phone_key(fields.get("phone"))
    category=fields.get("category","")
    if category=="parts":
        from app.routers.pds_parts_store import sdc_order_report
        records=[dict(r,company=r.get("customer_name",""),contact=r.get("customer_name",""),phone=r.get("customer_phone",""),
                      status=str(r.get("state") or "requested").replace("_"," ")) for r in sdc_order_report(request)["items"]]
    elif category=="orders":
        records=ws.load(ws.location(request,"sdc","orders"))
    elif category=="doors":
        records=doors._read_existing(doors._records_path(request))
    else:
        records=ws.load(ws.location(request,"sdc","software_leads"))
        if not category:
            records=records+doors._read_existing(doors._records_path(request))

    matches=[r for r in records if (not account or account==key(r.get("company") or r.get("company_name") or r.get("customer") or r.get("customer_name")))
             and (not name or name==key(r.get("contact") or r.get("full_name")))
             and (not number or number==phone_key(r.get("phone"))) and (account or name or number)]
    if reference := fields.get("reference"):
        def matches_reference(row):
            record_id = str(row.get("id") or "").casefold()
            if reference in {record_id, record_id[:8]}:
                return True
            return category == "orders" and any(
                reference == str(row.get(field) or "").strip().casefold()
                for field in ORDER_REF_FIELDS
            )
        matches = [r for r in matches if matches_reference(r)]
    if len(matches)==1 and (account or name) and not (category or fields.get("reference")):
        return "I found an inquiry for that name. Is this about software, a door quote or a parts order?"
    if len(matches)==1 and (account or name):
        status = str(matches[0].get("status") or "New")
        return ("I found the order. Its recorded status is " if category in {"parts","orders"} else "I found the inquiry. Its recorded status is ")+status+". What would you like the team to follow up on?"
    if len(matches)>1 and category in {"parts","orders"}:
        return "I found more than one order. What order number or checkout reference do you have?"
    if len(matches)>1:
        return "Which inquiry are you calling about? The product or request reference will help me find the right one."
    if category in {"parts","orders"} and (account or name or fields.get("reference")):
        return "I couldn’t match that order in the sales records. What’s the order reference and the name used at checkout?"
    if account and any(key(n)==account for n in names):
        return "I have the company. Is this about an existing order or a new inquiry?"
    if not account:
        return "What company are you calling from, and is this about software, doors or a parts order?"
    return "What would you like help with, and what’s the best way for the team to reach you?"


def greeting(request,scope):
    from app.services.assistant_teaching import active_lessons
    hour=datetime.now(ZoneInfo("America/Los_Angeles")).hour
    day="morning" if hour<12 else "afternoon" if hour<18 else "evening"
    who="Moses, the AI receptionist for Priority Door Systems" if scope=="pds" else "Atlas, the AI assistant for Saddleback Design Co"
    opening=f"Good {day}. This is {who}. How can I help?"
    for rule in reversed(active_lessons(request,scope,"receptionist")):
        phrase=re.fullmatch(r"(?:greet (?:customers|callers) with|open (?:calls|inquiries) with|start (?:calls|inquiries) with)\s*[“\"](.{2,100})[”\"][.! ]*",rule,re.I)
        if phrase:
            return phrase[1].strip()+" This is "+who+". How can I help?"
    return opening


def sales_overview(request,text):
    if request.session.get("active_platform")!="sdc" or request.state.auth_role!="office_admin":
        return None
    if not re.fullmatch(r"(?:please |can you )?(?:(?:show|open|read|check|give)(?: me)? (?:our |the )?|(?:what.s (?:in|on) |how many ))?(?:our |the )?(?:(?:combined |sdc )?sales (?:and |& )?(?:inquiry |inquiries )?(?:report|inquiries)|sales inquiries)(?: (?:do we have|are (?:there|on file)))?[.!? ]*",text,re.I):
        return None
    from app.routers import doorks_storefront, sdc_door_quotes, pds_parts_store
    atlas=len(doorks_storefront.list_software_inquiries(request)["items"])
    doors=len(sdc_door_quotes.list_door_quotes(request)["items"])
    parts=len(pds_parts_store.sdc_order_report(request)["items"])
    part_count="1,000 most recent" if parts==1000 else str(parts)
    return {"answer":f"Atlas software inquiries: {atlas}\nSDC door quotes: {doors}\nPDS parts orders and inquiries: {part_count}",
            "internal_lookup":True,"navigation":[{"label":"Open sales and inquiry report","target":"sdc_sales_report"}]}

def handle(request,payload,scope,*,practice_only=False):
    if request.state.auth_role not in {"office","office_admin"} or (scope=="sdc" and request.state.auth_role!="office_admin"):
        return None
    thread=payload.saved_thread or getattr(payload.task_context,"thread","")
    folder=getattr(request.app.state,"data_dir",None)
    if not thread or not folder or payload.action_context:
        return None
    text=payload.message.strip()
    start=START.search(text)
    draft=DRAFT.search(text)
    identity=scope+"/"+str(request.state.auth_user["id"])+"/"+thread
    path=Path(folder)/"assistant_teaching"/"reception_practice"/(hashlib.sha256(identity.encode()).hexdigest()+".json")
    if not (start or (draft and not practice_only) or path.exists()):
        return None
    with file_transaction(path):
        fields=json.loads(path.read_text()) if path.exists() else {}
        if END.fullmatch(text) and path.exists():
            path.unlink()
            answer="Reception practice ended."
        elif start:
            fields={}
            answer=greeting(request,scope)
            atomic_write_text(path,json.dumps(fields))
        else:
            if not draft and not path.exists():
                return None
            if draft and not path.exists():
                fields={}
            is_yes=bool(re.fullmatch(r"(?:yes|yeah|please do|go ahead|yes please|that.s right|correct)[.!, ]*",text,re.I))
            waiting=fields.get("waiting","")
            recap = re.fullmatch(r"(?:can you |please )?(?:read (?:it|that) back|recap|what (?:number|details) (?:do you have|did you get))[,?.! ]*", text, re.I)
            withdraw = re.search(r"\b(?:forget|scratch|remove|wrong|change) (?:that |my |the )?(?:phone |callback )?number\b", text, re.I)
            old_number = fields.get("phone")
            attention = re.fullmatch(r"(?:hello|hi|hey|are you (?:still )?there|can you hear me)[.!? ]*",text,re.I)
            if not recap and not (attention and waiting):
                fields.pop("waiting",None)
                collect(request,scope,text,fields)
            if attention and waiting:
                prompts = {"handoff":"Would you like me to pass those details to the office?",
                           "callback_number":"What number should the office call?",
                           "callback":"Would you like to leave a callback?",
                           "new_site":"Is that a new service location?"}
                answer="I’m here. "+prompts.get(waiting,"How can I help?")
            elif recap:
                facts = [fields[k] for k in ("company","address","issue","phone") if fields.get(k)]
                answer = " · ".join(facts) if facts else "I don’t have any details yet."
                if waiting == "handoff": answer += " Would you like me to pass that to the office?"
                if waiting == "callback_number": answer += " What number should the office call?"
                if waiting == "callback": answer += " Would you like to leave a callback?"
            elif withdraw and not CONTACT_PHONE.search(text):
                fields.pop("phone", None)
                fields["waiting"]="callback_number"
                answer="What number should the office call?"
            elif waiting=="handoff" and fields.get("phone") and fields["phone"] != old_number:
                fields["waiting"]="handoff"
                answer="I have "+fields["phone"]+". Would you like the office to call you there?"
            elif is_yes and waiting=="handoff":
                parts=[fields.get(k) for k in ("company","contact","address","phone","issue") if fields.get(k)]
                answer="Practice handoff · "+" · ".join(parts)+". No request was sent."
                path.unlink(missing_ok=True)
            elif is_yes and waiting=="callback":
                answer="What number should the office call?"
                fields["waiting"]="callback_number"
            elif waiting=="callback_number" and CONTACT_PHONE.search(text):
                answer="I have "+fields["phone"]+". Would you like the office to call you there?"
                fields["waiting"]="handoff"
            elif re.search(r"\b(?:someone is hurt|someone is injured|active break.in|immediate danger)\b",text,re.I):
                answer="If anyone is in immediate danger, call emergency services now. I can take a callback when it’s safe."
            elif re.search(r"\b(?:other (?:customers?|jobs?|properties)|where (?:are|is) (?:all |your )?(?:the )?(?:technicians?|crew)|where (?:all )?(?:your|the) (?:technicians?|crew) (?:are|is)|who else is scheduled|credit card|bank details)\b",text,re.I):
                answer="I can help with your own request or connect you with the office."
            elif HUMAN.search(text):
                named=re.search(r"\b(?:speak|talk) (?:with|to) ([\w'-]+)",text,re.I)
                person=named[1] if named and named[1].casefold() not in {"a","an","the","someone","somebody","human"} else "the office"
                fields["waiting"]="callback"
                answer="Of course. I can try "+person+". If they’re unavailable, would you like to leave a callback?"
            elif re.fullmatch(r"(?:hi|hello|hey)[, !.]*|how are you(?: doing)?[?!. ]*",text,re.I):
                answer="I’m doing well, thanks. How can I help you today?"
            elif scope=="sdc":
                answer=studio_context(request,fields)
            else:
                context=phone_context(request,fields)
                answer=context.get("availability") or context["next_question"]
                if context["site"]=="new" and waiting=="new_site" and is_yes:
                    fields["new_site"]=fields["address"]
                new_site = context["site"]=="new" and fields.get("new_site")==fields.get("address")
                if not context.get("availability"):
                    if context["site"]=="new" and not new_site:
                        fields["waiting"]="new_site"
                    if new_site or context["site"]=="confirmed" and fields.get("issue"):
                        location = "I’ve noted the new service location. " if new_site else "I have the service location and the issue. "
                        if not fields.get("issue"):
                            answer=location+"Which entrance needs attention?"
                        elif not fields.get("phone"):
                            answer=location+"What’s the best callback number?"
                        else:
                            answer=location+"Would you like me to pass those details to dispatch?"
                if answer.endswith("pass those details to dispatch?"):
                    fields["waiting"]="handoff"
            if path.exists():
                atomic_write_text(path,json.dumps(fields))
            if draft:
                answer="Draft reply\n"+answer
        return {"answer":answer,"workspace":scope,"read_only":True,"reception_practice":True,"matches":[],"navigation":[]}
