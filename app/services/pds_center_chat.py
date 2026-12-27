"""Office Admin conversations about actual Moses Center inquiries and their source records."""
import hashlib
import json
import re
from pathlib import Path

from fastapi import HTTPException

from app.routers import pds_moses_center as center
from app.services.pds_inquiry_reading import case_view
from app.services import office_conversation, pds_inquiry_jobs, office_followups
from app.services.file_transaction import atomic_write_text, file_transaction
from app.services.moses_workspaces import inbox_question

CENTER = re.compile(r"\b(?:moses cent(?:er|re)|moses inbox|inquir(?:y|ies)|inbox)\b", re.I)
RESUME = re.compile(r"^(?:go back to|resume|return to|back to) (?:the |that |my )?(?:moses |last |previous )?(?:inquiry|inbox conversation|inbox ticket)[.!?]*$",re.I)
ACTIONS = {
    "reviewed": (r"(?:mark (?:this|that|it)(?: one| message| email)? (?:as )?reviewed|(?:archive|file) (?:it|this|that)(?: one| message| email| inquiry| conversation)?(?: (?:as|under) reviewed)?|move (?:it|this|that)(?: one| email| inquiry)? to reviewed)", "Resolve"),
    "assign": (r"assign (?:this|that|the selected)(?: inquiry| message| one)? to me", "Save review"),
    "route": (r"approve (?:the |its |this )?(?:suggested )?routing", "Approve routing"),
    "reply": (r"(?:(?:prepare|draft) (?:a |the )?(?:quick )?reply|quick reply)(?: (?:for|to) (?:this|that|the selected)(?: inquiry| message| one)?)?", "Draft reply"),
}
LOOKUP = re.compile(r'^(?:please )?(?:search|find|look up) (?:in )?(?:the )?(?:moses cent(?:er|re)|inbox|inquiries)(?: for)?\s+(.+)$',re.I)
UPDATE = re.compile(r"^(?:(?:actually|wait|sorry|no)[, ]+)?(?:set|update|change|correct) (?:this inquiry.s |the |that )?(jobsite address|site contact|customer name|requested work)(?: to|:)\s+(.{1,600})$",re.I)
JOB_PREVIEW = re.compile(r"^(?:please )?(?:prepare|create|start|make|draft) (?:a |an |new |a new )?(dispatch|job|sales lead)(?: (?:from|for) (?:this|that|the selected) (?:inquiry|message|request))?[.!]?$",re.I)
JOB_CONFIRM = re.compile(r"^confirm create (dispatch|sales lead)[.!]?$",re.I)
REPLY_PREVIEW = re.compile(r"^(?:what (?:would|should) (?:we|i|you) (?:say|write)(?: back)?|(?:preview|read|show)(?: me)? (?:my |the |that |our )?(?:suggested |draft |saved )?(?:reply|response))(?: (?:to|for) (?:this|that|them))?[.!?]*$",re.I)
DETAIL = re.compile(r"^(?:what(?:'s| is) missing|what (?:else )?do (?:we|you) need|show (?:me )?(?:its |the )?source|where did (?:it|this) come from)[?.!]*$",re.I)

BRIEF = re.compile(r"^(?:(?:hey[, ]+)?(?:give me (?:a |the )?(?:quick )?(?:rundown|read)|walk me through (?:this|it)|what(?:'s| is) (?:this|that) (?:one )?about|why (?:is it here|did (?:this|it) go (?:here|there))|what (?:should|can) (?:i|we) do with (?:this|it))|(?:what(?:'s| is) (?:in|attached to) (?:this|the attachments?|the files?)|what did they attach|(?:show|summarize|read) (?:me )?(?:the |its )?(?:attachments?|files?)))(?: (?:inquiry|request|email))?[?!. ]*$",re.I)


VISIT_COST = re.compile(r"^(?:what(?:'s| is) (?:the |their |our )?(?:NTE|visit minimum|spending limit)|does (?:that|it|the NTE|their limit) cover (?:the |our |a )?(?:visit|minimum|crew)|do we need (?:a crew|two techs)(?: for (?:this|that))?)[?!. ]*$",re.I)


def visit_answer(row):
    order=row.get('work_order_review') or {}
    visit=row.get('visit_review') or {}
    facts=[]
    if order.get('nte'):facts.append('Provider NTE · $'+order['nte'])
    if order.get('requested_nte'):facts.append('Requested NTE · $'+order['requested_nte']+' (confirm approval)')
    if visit:
        facts.extend(['PDS single-tech minimum · '+visit['minimum']+' ('+visit['breakdown']+').',visit['comparison']])
        if visit['crew_note']:facts.append(visit['crew_note'])
    return '\n'.join(facts) or 'This ticket has no service visit pricing to compare.'


def inquiry_brief(row):
    kind=row.get('suggested_kind') or row['kind']
    place=center.destination(kind)
    lines=[f"{kind} · {place}", row.get('request_excerpt') or row['subject']]
    refs=[label+' '+str(row[key]) for label,key in [('PO','po_number'),('Invoice','bill_number'),('Order','vendor_order_number'),('Tracking','tracking'),('Amount','amount')] if row.get(key)]
    if refs:lines.append(' · '.join(refs))
    if row.get('channel')=='Phone':lines.append('Phone intake · '+(row.get('site_contact') or 'Caller')+' · '+(row.get('phone') or 'Callback unavailable'))
    if row.get('triage'):lines.append(row['triage']['level']+' · '+row['triage']['reason'])
    receipt=row.get('expense_review') or {}
    if kind=='Expense receipt' and receipt:
        lines.append(' · '.join(filter(None,[receipt.get('vendor'),receipt.get('category'),('$'+receipt['amount']) if receipt.get('amount') else '',receipt.get('payment_evidence')])))
    for label,value in (row.get('bid_facts') or {}).items():lines.append(label+' · '+value)
    if row.get('requested_documents'):lines.append('Requested paperwork · '+' and '.join(row['requested_documents']))
    order=row.get('work_order_review') or {}
    for key,label in [('account','Issued by'),('site','Service location'),('address','Jobsite'),('nte','Source NTE · $'),('requested_nte','Requested increase · $'),('priority','Priority')]:
        if order.get(key):lines.append(label+('' if label.endswith('$') else ' · ')+order[key])
    if order.get('acceptance_required'):lines.append('Provider acceptance required. Open the ticket to review the decision link or original instructions.')
    if order.get('scope'):lines.append(order['scope'][:400])
    visit=row.get('visit_review')
    if visit:
        lines.append('PDS single-tech minimum · '+visit['minimum']+' ('+visit['breakdown']+'). '+visit['comparison'])
        if visit['crew_note']:lines.append(visit['crew_note'])
    originals=[f for f in row.get('files',[]) if not f.get('signature_image')]
    for file in originals[:4]:
        excerpt=' '.join((file.get('excerpt') or '').split())
        lines.append(file['name']+(' — '+excerpt[:220] if excerpt else ' · open the original to review'))
    if len(originals)>4:lines.append(f'{len(originals)-4} more files in the original email.')
    if not originals:lines.append('No supporting files attached.')
    if row['state']=='Review':
        step=row.get('next_step') or center.REVIEW_STEPS.get(kind,'Review the inquiry')
        if row.get('estimate_review')=='supplier_reprice':
            step='Check revised supplier pricing before requesting final written approval'
        elif row.get('estimate_review')=='site_visit':
            step='Review the sales lead for an estimating visit'
        elif row.get('estimate_review')=='after_service':
            step='Review the service visit and collect details for a follow-up estimate'
        if row.get('routing_pending') and kind in ('Question','Schedule inquiry','Job status inquiry'):
            step='Use Quick reply to check the ticket and review a draft'
        lines.append('Next · '+step+'.')
    else:
        lines.append('Status · '+row['state'])
    return '\n'.join(lines)


QUEUE_KINDS = {
    'phone tickets': (), 'urgent calls': (), 'urgent inquiries': (),
    'forwarded receipts': ('Expense receipt',), 'receipts to review': ('Expense receipt',), 'vendor bills': ('Supplier bill',), 'bills to review': ('Supplier bill',), 'forwarded bills': ('Supplier bill',),
    'expense receipts': ('Expense receipt',), 'expenses': ('Expense receipt',),
    'will-call pickups': ('Will-call pickup',), 'pickup notices': ('Will-call pickup',),
    'shipping updates': ('Shipment','Order confirmation','Will-call pickup'),
    'document requests': ('Document request',), 'customer pos': ('Customer purchase order',), 'supplier bills': ('Supplier bill',),
    'schedule questions': ('Schedule inquiry',), 'service concerns': ('Service concern',),
    'large bids': ('Large-scale bid',), 'estimate requests': ('Estimate request',),
}
QUEUE = re.compile(r"^(?:(?:hey|ok)[, ]+)?(?:show (?:me )?|list |any |do we have (?:any )?)(?:the |our |open )?("+
                   '|'.join(map(re.escape,QUEUE_KINDS))+r")(?: (?:in|from) (?:the )?(?:inbox|moses cent(?:er|re)))?[?.! ]*$",re.I)


NEXT_STEP = re.compile(r"^(?:(?:what(?:'s| is)(?: the)? (?:next(?: step)?|ready)|what (?:should|can) (?:we|i) do next)(?: (?:for|with|on) (?:this|that)(?: inquiry| request| email)?)?|(?:show|review|read)(?: me)? (?:the |this |that )?(?:prepared |draft )?(?:estimate draft|estimate scope|proposal|draft estimate))[?.!]*$",re.I)

RELATED = re.compile(r"^(?:(?:show|find|look up)(?: me)? (?:the |its )?(?:related |matching |linked )?(?:job|ticket|contact|schedule)|(?:what|which) (?:job|contact|ticket) (?:goes with|matches|is linked to) (?:this|that)(?: inquiry| email| request)?|when is (?:this|the) (?:job|visit|appointment) scheduled)[?.!]*$", re.I)


def lane(row):
    return "Inquiries" if row.get("routing_pending") else center.destination(row["kind"])


def link(row):
    return {"target":"moses_case","case_id":row["id"],"lane":lane(row),"label":row["subject"]}


def detail(row):
    row=case_view(row)
    kind=row.get("suggested_kind") or row["kind"]
    lines=[row["subject"], f'{kind} · {lane(row)} · {row["state"]}']
    if row.get("forwarded_by"):
        lines.append("From · "+(row.get("original_sender") or "Original sender unavailable"))
        label="Forwarded by office · " if row.get("office_forward") else "Forwarded by · "
        lines.append(label+row["forwarded_by"])
    elif row.get("sender"):
        lines.append("From · "+row["sender"])
    if row.get("moses_cc"):
        lines.append("Moses was CC’d.")
    for key, title in (("job_reference","Referenced job or estimate"),("customer","Customer"),("address","Jobsite"),("site_contact","Site contact"),
                       ("owner","Assigned to"),("po_number","PO"),("bill_number","Bill"),("job_number","PDS job")):
        if row.get(key):
            lines.append(title+" · "+row[key])
    if row.get("files"):
        lines.append("Attachments · "+", ".join(f["name"] for f in row["files"]))
    missing=center.missing_details(row)
    if missing:
        lines.append("Can you provide the "+", ".join(missing)+"?")
    nav=[link(row)]
    if row.get("bill_id") or row.get("kind")=="Supplier bill":
        nav.append({"target":"supplier_bills","label":"Open supplier bills"})
    if row.get("kind") in {"Payment inquiry","Invoice correspondence"}:
        nav.append({"target":"accounts_receivable","label":"Open Accounts Receivable"})
    if row.get("job_id"):
        nav.append({"target":"job","job_id":row["job_id"],"label":"Open job "+row.get("job_number","")})
    return {"answer":"\n".join(lines),"navigation":nav}


def job_review(request,row,work,state,confirmed):
    result=detail(row)
    if row.get("job_id"):
        result["answer"]="This inquiry already has a linked job.\n"+result["answer"]
        return row,result,False
    if row.get("routing_pending") or row["state"]!="Review" or row["kind"] not in {"Service request","Estimate request"}:
        result["answer"]="Review and approve the service or estimate routing first."
        return row,result,False
    missing=center.missing_details(row)
    if state.get("no_contact")==[row["id"],row["version"]]:
        missing=[field for field in missing if field!="on-site contact name"]
    if missing:
        result["answer"]="Before I can prepare the "+work+", please provide the "+", ".join(missing)+"."
        if "on-site contact name" in missing:
            result["answer"]+=" If none is available, say “no on-site contact”."
        return row,result,False
    token=[row["id"],row["version"],work]
    if not confirmed or state.get("pending_job")!=token:
        state["pending_job"]=token
        result["answer"]="\n".join([f"Review this {work} before creating it.",row["customer"],row["address"],
            "Site contact · "+(row.get("site_contact") or "None provided"),"Requested work · "+row["scope"]])
        result["task_choices"]=[{"text":"Confirm create "+work,"label":"Confirm create "+work}]
        return row,result,False
    decision="Approve lead" if work=="sales lead" else "Approve job"
    try:
        row=center.review(request,row["id"],center.Decision(**{**row,"action":decision}))
    except HTTPException as exc:
        result["answer"]=str(exc.detail)
        return row,result,False
    state.pop("pending_job",None)
    result=detail(row)
    result["answer"]="Created "+work+" #"+row["job_number"]+".\n"+result["answer"]
    return row,result,True


def _selection_path(request,actor,thread):
    key=hashlib.sha256((str(actor.get("id",""))+"\0"+thread).encode()).hexdigest()
    return Path(request.app.state.data_dir)/"moses_pds"/"inbox_chat"/(key+".json")


def pause_selection(request,payload):
    """An intervening settings, staff or research question can bypass the inbox router."""
    actor=getattr(request.state,"auth_user",None)
    thread=getattr(payload.task_context,"thread","")
    if not thread or not isinstance(actor,dict) or not actor.get("id") or not getattr(request.app.state,"data_dir",None):
        return
    path=_selection_path(request,actor,thread)
    if not path.is_file():
        return
    with file_transaction(path):
        if path.exists():
            paused=json.loads(path.read_text())
            if not paused.get("paused"):
                paused.pop("pending_job",None)
                paused["paused"]=True
                atomic_write_text(path,json.dumps(paused))


def handle(request,payload):
    text=" ".join(payload.message.replace("’","'").split())
    from app.services import statement_review
    statement_group=statement_review.breakdown_question(text)
    if (statement_group or statement_review.REVIEW_QUESTION.fullmatch(text.strip(' .!?'))) and not getattr(payload.task_context,'attachment_id',None) and not getattr(payload.job_context,'job_id',''):
        return statement_review.chat_report(request,'pds',statement_group)
    question=re.sub(r"^(?:hey )?moses[, ]+","",text.casefold().strip(" .!?"))
    pickup=re.fullmatch(r"(?:what(?:'s| is)|anything|which orders are) (?:ready|available) for (?:pick[ -]?up|will[ -]?call)",question)
    filed=re.fullmatch(r"what (?:(?:was|got) (?:automatically filed|filed automatically)|did (?:you|moses) (?:automatically )?file)",question)
    from app.services import office_purchase_chat as purchasing
    order_query=purchasing.query(text, 'pds')
    another=purchasing.ANOTHER.fullmatch(question)
    focus=purchasing.narrow(question)
    order_followup=purchasing.FOLLOW.fullmatch(question)
    cancel_selection=purchasing.CANCEL.fullmatch(question)
    attention=re.fullmatch(r"what (?:still )?needs (?:my|our) attention(?: today| this morning)?",question)
    review_pile = attention or re.fullmatch(r"(?:hey moses[, ]+)?(?:what(?:'s| is) (?:still )?(?:in (?:my |our |the )?review pile|waiting (?:for|on) (?:me|us))|(?:show|open|check)(?: me)? (?:my |our |the )?review pile)[?.! ]*", text, re.I)
    overview = (CENTER.search(text) and re.search(
        r"\b(?:overview|summary|summarize|breakdown|break down|going on|all queues|across|follow.?ups?|what (?:do I|should I) (?:need to )?do|what needs review)\b",
        text, re.I)) or re.fullmatch(
        r"(?:hey moses[, ]+)?(?:read|show|give)(?: me)? (?:my |the )?(?:moses )?morning (?:review|summary|briefing)[?.! ]*", text, re.I)
    reviewed_mail = re.fullmatch(r"(?:please )?(?:show|open|check|list)(?: me)? (?:my |our |the )?(?:reviewed (?:mail|emails?|messages?|inquiries)|reviewed (?:bin|folder))[?.! ]*", text, re.I)
    resume=RESUME.fullmatch(text)
    choice=office_conversation.PICK.fullmatch(text)
    edit=UPDATE.fullmatch(text)
    action=next((name for name,(pattern,_) in ACTIONS.items() if re.fullmatch(r"(?:please )?"+pattern+r"[.!]?",text,re.I)),None)
    preview=JOB_PREVIEW.fullmatch(text)
    confirm=JOB_CONFIRM.fullmatch(text)
    no_contact=text.lower().strip(".! ") in {"no on-site contact","no site contact"}
    from app.services import reply_windows
    timing_question = not re.search(r"\b(?:sdc|atlas)\b", text, re.I) and reply_windows.CHAT.fullmatch(text)
    waiting=office_followups.waiting(text,"pds")
    page_request=office_followups.PAGE.fullmatch(question)
    plan=office_followups.PLAN.fullmatch(question)
    suggest=office_followups.SUGGEST.fullmatch(question) and not action
    follow=bool(plan or suggest or order_followup or cancel_selection or timing_question or resume or choice or edit or action or preview or confirm or no_contact or BRIEF.fullmatch(text) or REPLY_PREVIEW.fullmatch(text) or DETAIL.fullmatch(text) or RELATED.fullmatch(text) or NEXT_STEP.fullmatch(text) or VISIT_COST.fullmatch(text))
    thread=getattr(payload.task_context,"thread","")
    turn=getattr(payload.task_context,"turn","")
    actor=getattr(request.state,"auth_user",None) or {}
    if not isinstance(actor,dict) or not actor.get("id"):
        if inbox_question(text):
            raise HTTPException(403,"A signed-in PDS office administrator is required.")
        return None
    path=_selection_path(request,actor,thread)
    request.state.inbox_checked=True
    explicit=not re.search(r"\b(?:sdc|atlas)\b",text,re.I) and (
        pickup or filed or order_query or overview or review_pile or reviewed_mail or inbox_question(text) or LOOKUP.fullmatch(text.strip(" .?!")) or
        re.search(r"\bmoses cent(?:er|re)\b",text,re.I) and re.search(r"summary|overview|status|going on|across",text,re.I))
    explicit=explicit or waiting
    prior=bool(thread and path.is_file())
    queue=QUEUE.fullmatch(text)
    if queue and (prior or CENTER.search(text) or queue[1].casefold() in {'forwarded receipts','receipts to review','bills to review','forwarded bills'}):
        explicit=True
    if getattr(payload.task_context,"attachment_id",None) or getattr(payload.job_context,"job_id","") or not (explicit or (follow or another or focus or page_request) and prior):
        if prior:
            pause_selection(request,payload)
        return None
    center.admin(request)
    # Bare references are only meaningful within a real, account-scoped conversation.
    with file_transaction(path):
        state=json.loads(path.read_text()) if thread and path.is_file() else {}
        if page_request and (state.get("paused") or not state.get("pending_ids")):
            return None
        if another or focus:
            order_query=purchasing.continuation(state,another,focus)
            if not order_query:
                return None
            follow=False
        receipts=state.get("mutation_receipts",[])
        replay=next((prior for prior in receipts if turn and prior["turn"]==turn),None)
        if replay:
            if replay["text"]!=text:
                raise HTTPException(409,"This message ID was already used")
            return replay["response"]
        if state.get("paused") and follow and not resume and not cancel_selection:
            if order_followup or choice or action=="reply" or REPLY_PREVIEW.fullmatch(text):
                return dict(workspace="pds",read_only=True,answer="Choose a message in Moses Center first. No reply was prepared.")
            return None
        state.pop("paused",None)
        if turn and state.get("turn")==turn:
            if state.get("text")!=text:
                raise HTTPException(409,"This message ID was already used")
            return state["response"]
        options=state.get("options",[])
        if cancel_selection:
            if not options and not state.get("purchase_search"):
                return None
            state.update(options=[],selected=None,paused=True,purchase_search=None)
            state.pop('pending_job',None)
            atomic_write_text(path,json.dumps(state))
            return {"workspace":"pds","read_only":True,"answer":"Cleared the inbox selection. No messages changed."}
        if follow and not options:
            return {"workspace":"pds","answer":"Which inquiry? Ask me to search Moses Center for its subject, customer or PO.","read_only":True}
        with center.database(request) as db:
            center.prepare_existing_inquiries(db,request)
            if follow:
                index=state.get("selected")
                if choice:
                    index=office_conversation.selection(choice[1],index,len(options))
                if index is None and not choice and len(options)==1:
                    index=0
                if index is None or not 0 <= index < len(options):
                    return {"workspace":"pds","read_only":True,"answer":"Choose an inquiry from the results first. For example, say “open the first inquiry”."}
                ref=options[index]
                saved=db.execute("SELECT data FROM cases WHERE id=?",(ref["id"],)).fetchone()
                row=center.read_case(request,json.loads(saved[0])) if saved else {}
            else:
                rows=[center.read_case(request,json.loads(r[0])) for r in db.execute("SELECT data FROM cases ORDER BY rowid DESC")]
        changed=False
        if follow:
            if not row or row["state"]=="Trash" or row.get("inbox_folder")=="Trash":
                return {"workspace":"pds","read_only":True,"answer":"That inquiry is no longer available. Search Moses Center again."}
            if (plan or suggest or REPLY_PREVIEW.fullmatch(text) or choice and choice[2]) and row["version"]!=ref["version"]:
                return dict(workspace="pds",read_only=True,navigation=[link(row)],
                            answer="The message changed. Check the updated ticket before preparing a reply.")
            result=detail(row)
            if order_followup:
                result['answer']=row['subject']+'\n'+purchasing.followup(purchasing.bill_links(request,[row])[0])
            if BRIEF.fullmatch(text):
                result['answer']=inquiry_brief(row)
            if plan:
                office_followups.proposed_visit(request,row,result,plan[1])
            if suggest or REPLY_PREVIEW.fullmatch(text) or choice and choice[2]:
                if row.get("reply_id"):
                    if row.get("reply_owner")==str(actor["id"]):
                        saved=center._case_reply(request,row)
                        result["answer"]=(saved or {}).get("body") or "Open the ticket to review the saved reply."
                    else:
                        result["answer"]="This inquiry already has a reply with another reviewer. Open the ticket for its status."
                elif row.get("kind")=="Spam" or row.get("channel")=="Phone" and "@" not in row.get("contact",""):
                    result["answer"]="There is no email reply to prepare for this inquiry."
                else:
                    result["answer"]=center.suggested_reply(row,request)
            if timing_question:
                result['answer'] = reply_windows.summarize(row, "pds")
            if VISIT_COST.fullmatch(text):
                result['answer']=visit_answer(row)
            if NEXT_STEP.fullmatch(text):
                if row.get('channel')=='Phone' and row.get('phone'):
                    result['answer']='Call '+row['phone']+' to follow up. '+(row.get('next_step') or 'Review the caller’s request in Moses Center.')
                elif row.get('routing_pending') and row['kind'] in ('Question','Job status inquiry','Schedule inquiry','Document request'):
                    result['answer']='Use Quick reply to review the requested paperwork.' if row['kind']=='Document request' else 'Use Quick reply to review matching tickets and prepare a response.'
                elif row.get('routing_pending'):
                    result['answer']='Review the suggested routing to '+center.destination(row.get('suggested_kind') or row['kind'])+' first.'
                elif row.get('next_step'):
                    result['answer']=row['next_step']+'.'
                    proposal=(row.get('prepared_estimate') or {}).get('proposal')
                    if proposal:
                        result['answer']+='\n'+proposal+'\nThe estimate starts with one trip and one fuel surcharge. Review quantities and pricing before sending.'
                    elif row.get('scope'):
                        result['answer']+='\n'+row['scope'][:500]
                    missing=center.missing_details(row)
                    if missing:
                        result['answer']+='\nStill needed: '+', '.join(missing)+'.'
                else:
                    result['answer']='This inquiry is in '+row['state']+'. Open the ticket to review its history.'
            if RELATED.fullmatch(text):
                jobs=pds_inquiry_jobs.matches(request,row)
                lines=[] if jobs else ['I could not match this inquiry to a PDS ticket. Check the job number or jobsite address.']
                if len(jobs)>1:lines.append('Several tickets match. Choose the one you want to review.')
                for job in jobs:
                    title=('Sales lead ' if job['kind']=='sales_lead' else 'Job ')+job['job_number']
                    lines.append(' · '.join(str(part) for part in [
                        job['address'] or 'Jobsite missing',title,job['customer'],job['description'],job['contact'],
                        job['status'],job['scheduled_date'] or 'No scheduled date',job['reason'],
                        'Possibly already handled' if job.get('completed_reference') else ''] if part))
                    if not any(n.get('job_id')==job['id'] for n in result['navigation']):
                        result['navigation'].append({'target':'job','job_id':job['id'],'label':'Open '+job['job_number']})
                result['answer']='\n'.join(lines)
            if no_contact:
                state["no_contact"]=[row["id"],row["version"]]
                result["answer"]="Understood. You can prepare the dispatch or sales lead with the site contact blank."
            if preview or confirm:
                work = "sales lead" if (preview or confirm)[1].lower()=="sales lead" else "dispatch"
                row,result,changed=job_review(request,row,work,state,bool(confirm))
            if edit or action:
                if row["version"]!=ref["version"]:
                    result["answer"]="This inquiry changed. Review the latest details before trying again.\n"+result["answer"]
                else:
                    fields={}
                    if edit:
                        field={"jobsite address":"address","site contact":"site_contact","customer name":"customer","requested work":"scope"}[edit[1].lower()]
                        value=edit[2].strip()
                        if len(value)>{"address":600,"customer":300,"site_contact":200,"scope":8000}[field]:
                            return {"workspace":"pds","read_only":True,"answer":"Please shorten that value before saving."}
                        fields[field]=value
                    elif action=="route" and row.get("suggested_kind"):
                        fields["kind"]=row["suggested_kind"]
                    elif action=="assign":
                        fields["assign_to_me"]=True
                    decision=ACTIONS[action][1] if action else "Save review"
                    try:
                        if action == 'reviewed' and row.get('channel') != 'Phone' and (row.get('reply_id') or row.get('job_id') or row['state']!='Review' or row.get('inbox_folder')):
                            row = center.file_inquiry(request, row['id'], center.InboxFiling(version=row['version'], folder='Reviewed'))
                        else:
                            row=center.review(request,row["id"],center.Decision(**{**row,**fields,"action":decision}))
                        row=center.read_case(request,row)
                        result=detail(row)
                        result["answer"]={"Resolve":"Moved to Reviewed.","Save review":"Inquiry updated.","Approve routing":"Routing approved.",
                                          "Draft reply":"Reply draft ready in My replies. Review it before sending."}[decision]+"\n"+result["answer"]
                        changed=True
                    except HTTPException as exc:
                        result["answer"]=str(exc.detail)+"\n"+result["answer"]
            state["selected"]=index
            ref["version"]=row["version"]
            if choice or edit or action:
                state.pop("pending_job",None)
            if thread and not result.get("task_choices"):
                result["task_choices"]=[{"label":"Quick rundown","text":"Give me a quick rundown"},{"label":"Show source details","text":"Show its source"},{"label":"Find related job","text":"Find the related job"}]
                if row['kind'] in ('Schedule inquiry','Job status inquiry','Service request','Question') and row['state']=='Review':
                    result['task_choices'].append({'label':'Check crew plan','text':'Where could this fit next week?'})
                if row.get('channel')!='Phone' and row['state']=='Review' and row.get('routing_pending') and row['kind'] in ('Question','Job status inquiry','Schedule inquiry','Document request'):
                    result['task_choices'].append({'label':'Quick reply','text':'Draft a quick reply'})
                if row["state"]=="Review" and row.get("routing_pending"):
                    result["task_choices"].append({"label":"Approve routing","text":"Approve the suggested routing"})
                elif row["state"]=="Review" and not row.get("reply_id") and row["kind"]!="Spam":
                    if row.get("next_step"):
                        result["task_choices"].append({"label":"Review next step","text":"What's ready for this inquiry?"})
                    if row.get('channel')!='Phone' or '@' in row.get('contact',''):result["task_choices"].append({"label":"Draft reply","text":"Draft a reply for this inquiry"})
        else:
            query=LOOKUP.fullmatch(text.strip(" .?!"))
            spoken = ""
            open_rows = [r for r in rows if r.get('inbox_folder') not in ('Reviewed', 'Trash')]
            paging={}
            if waiting or page_request:
                title,items,paging=office_followups.review_queue(open_rows,'pds',state,page_request)
            elif pickup or filed or order_query:
                from app.services import pds_supplier_notices as notices
                eligible=[r for r in rows if r['state']!='Trash' and r.get('inbox_folder')!='Trash' and r['kind']!='Spam']
                if pickup:
                    from app.routers import pds_purchase_orders as orders
                    current=orders._read(orders._paths(request,create=False)[0],[])
                    ready=notices.active_links(eligible,current)
                    items=[r for r in ready.values() if r['kind']=='Will-call pickup']
                    title=f"{len(items)} open orders with a verified pickup notice."
                elif filed:
                    items=[r for r in eligible if r['state'] in ('Approved','Resolved') and (r.get('auto_notice') or r.get('auto_shipment') or (r.get('auto_filing') and not r['auto_filing'].get('approved_by')))]
                    title=f"I filed {len(items)} message{'s' if len(items)!=1 else ''} automatically."
                else:
                    title,items=purchasing.lookup(request,'pds',eligible,order_query)
                def description(r):
                    if order_query or r.get('auto_shipment'):
                        return purchasing.describe(r)
                    status='Needs review' if r['state']=='Review' else 'Linked' if r.get('auto_notice') else 'Filed' if r.get('auto_filing') else r['state']
                    eta=r.get('shipment_eta')
                    return ' · '.join(filter(None,[r.get('po_number'),r['kind'],r.get('tracking'),'Expected '+eta if eta else '',status]))
            elif reviewed_mail:
                items = [r for r in rows if r.get('inbox_folder')=='Reviewed' or not r.get('inbox_folder') and r['state']=='Resolved']
                title = f'{len(items)} reviewed messages.'
            elif review_pile:
                items = []
                for r in open_rows:
                    if r.get('inbox_folder')=='Inbox' or (r['state']=='Review' and r['kind']!='Spam'):
                        items.append(r)
                    elif r['state']=='Approved':
                        waiting = (center.case_reply_summary(request,r) or {}).get('status') in ('draft','needs_review')
                        if waiting or not r.get('reply_id') and r['kind'] in ('Estimate request','Service request'):
                            items.append(r)
                spoken = center.review_brief(request, items)["spoken"]
                title = f'{len(items)} messages in your review pile.\n' + spoken
            elif queue:
                name=queue[1].casefold()
                kinds=QUEUE_KINDS[name]
                items=[r for r in open_rows if r['state']=='Review']
                if name in ('phone tickets','urgent calls'):items=[r for r in items if r.get('channel')=='Phone']
                if name in ('urgent inquiries','urgent calls'):items=[r for r in items if (r.get('triage') or {}).get('level') in ('Immediate review','Priority callback','Clarify urgency')]
                if kinds:items=[r for r in items if (r.get('suggested_kind') or r['kind']) in kinds]
                title=f"{queue[1].capitalize()} awaiting review · {len(items)}"
            elif query:
                words=query[1].strip(' "').casefold().split()
                items=[r for r in rows if r["state"]!="Trash" and r.get("inbox_folder")!="Trash" and all(w in " ".join(str(r.get(k) or "") for k in
                       ("subject","sender","original_sender","customer","address","work_order_reference","job_reference","job_number","po_number","bill_number","vendor_order_number","contact","site_contact","phone","kind","suggested_kind","owner")).casefold() for w in words)]
                title=f'{len(items)} matching {"inquiry" if len(items)==1 else "inquiries"}.'
            elif overview:
                brief = center.review_brief(request, open_rows)
                items = [row for row in open_rows if row["id"] in brief["assignments"]]
                title = spoken = brief["spoken"]
            elif inbox_question(text) or re.search(r"\b(?:pending|mail|inquir|inbox|moses cent)",text,re.I):
                items=[r for r in open_rows if r["state"]=="Review" and r.get("routing_pending")]
                title = spoken = center.review_brief(request, items)["spoken"] if items else "Your inquiry queue is clear."
            else:
                return None
            page=items[:5]
            result={"answer":"\n".join([title]+[f'{i}. {r["subject"]} → {center.destination(r.get("suggested_kind") or r["kind"])}' for i,r in enumerate(page,1)]),
                    "workspace_card":{"key":"receptionist","title":"Moses Center"},"navigation":[link(r) for r in page]}
            if pickup or filed or order_query:
                result['answer']='\n'.join([title]+[f"{i}. {description(r)} · {r['subject']}" for i,r in enumerate(page,1)])
            if spoken:
                result["review_summary"] = spoken
            state={**paging,"purchase_search":purchasing.remember(order_query),"options":[{"id":r["id"],"version":r["version"]} for r in page],"selected":0 if len(page)==1 else None}
            if thread and page:
                ordinals=("first","second","third","fourth","fifth")
                result["task_choices"]=[{"label":"Review "+r["subject"],"text":f"Open the {ordinals[i]} inquiry"} for i,r in enumerate(page)]
                if paging and paging['pending_offset']+5<len(paging['pending_ids']):
                    result['task_choices'].append({'label':'Next emails','text':'Next emails'})
        response={"workspace":"pds","matches":[],"read_only":not changed,**result}
        if thread:
            if changed and turn:
                receipts=[*receipts[-15:],dict(turn=turn,text=text,response=response)]
            state.update(turn=turn,text=text,response=response,mutation_receipts=receipts)
            atomic_write_text(path,json.dumps(state))
        return response
