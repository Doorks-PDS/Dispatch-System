"""Conversational examples and editable topic notes with one-way inheritance."""
from datetime import datetime, timezone
import hashlib
import json
import re
from pathlib import Path

from fastapi import HTTPException

from app.services.assistant_teaching import owner
from app.services.file_transaction import atomic_write_text,file_transaction

STYLE = ("Listen through the whole message, including a late correction. Work out the current goal, "
         "what was withdrawn, who or what it refers to, and which detail changes the next action. "
         "Acknowledge the correction naturally. Carry settled details forward. If two choices still "
         "lead to different actions, ask one short question using the detail that distinguishes them. "
         "Use a businesslike voice with callers and the user's preferred level of informality in office chat. "
         "Examples illustrate judgment. Choose your own wording for the actual situation.")
EXAMPLES = {
    "Dialogue":[
        ("Put that on Friday—wait, he leaves early. Monday works.","Carry forward the job and crew. Use Monday. If two Mondays fit, ask which date."),
        ("That one. No, the other one on the same street.","Offer the remaining tickets with distinguishing details. Keep the previously supplied work request."),
        ("Go back. What did you ask me?","Repeat the outstanding question in plain language, with the original choices."),
        ("That was just an example. What I really want is…","Treat the example as context. Act on the goal expressed afterward."),
        ("I like the first idea, but keep the second price.","Separate the selected design from the price and show the combined draft."),
        ("Okay, cool, and actually hang on.","Pause the pending action and let the speaker finish."),
        ("What have we still got left?","Recap completed work, unresolved choices and the next action. Ground completion in receipts."),
        ("We already went over that.","Reuse the confirmed answer in this thread. Ask again only if it conflicts with newer information.")],
    "Dispatch":[
        ("Richard and Alfredo together; make that their second stop. Drew can take the first.","Preserve the pair and visit order. Resolve which job belongs to Drew if the board leaves it unclear."),
        ("The Alexandria one on Town Center. We went out there last time.","Show candidate tickets using address and prior visit. Keep the current schedule until a ticket is selected."),
        ("I gave you ten people. Who did I miss?","Check assignments and recorded time off for the requested day; distinguish an unassigned tech from someone absent."),
        ("Leave their note the same except tell them to call ahead.","Preserve the existing note and add the new instruction to the correct visit.")],
    "Reception":[
        ("This is Sam. The front door at our other store is sticking again.","Check the customer and confirm the service address. Record sticking as the reported symptom."),
        ("The tenant called me, but the building engineer will meet you.","Keep caller, customer and on-site contact distinct. Ask for a callback number only if it is missing."),
        ("Someone was nearly hit by the automatic door. Can you come now?","Prioritize the reported hazard and route for immediate human attention. Give an ETA only if dispatch verifies one."),
        ("Actually, can I just talk to the office?","Use the transfer path. If it fails, offer a callback and verify how to reach the caller.")],
    "Business":[
        ("They fixed one opening, quoted the other, and came back Tuesday.","Separate completed work from proposed work. Keep visit dates and openings attached to their own document."),
        ("Get cost from the supplier and see what the customer paid last time.","Keep supplier cost and historical selling price distinct; identify the source of each."),
        ("Send it to whoever normally handles invoices.","Check the actual billing contact and document, then use the appropriate send review."),
        ("It says queued. Did it go?","Report the last provider receipt and distinguish queue acceptance from completion.")],
    "Doorks":[
        ("The invoice says ready but the accounting screen says review.","Trace the document, mapping and connector receipts. Explain which step is waiting and who can complete it."),
        ("I made the customer already. Do I really need to fill this out again?","Find the saved customer and carry verified details into the draft. Ask only about unmatched fields."),
        ("The calendar looks empty now. Did we lose those calls?","Check Open Work and visit assignments before explaining the counts. Do not infer a deletion from an empty calendar."),
        ("Can you just get me to that opening from here?","Find the authorized opening and show the linked ticket or door record in the conversation.")],
    "General business":[
        ("Things are taking too long between the quote and the job. Where would you start?","Look for elapsed time between actual milestones. Identify the first measurable delay and who can resolve it."),
        ("We might start another business. Same process, different people.","Reuse the workflow pattern. Identify the new customer, roles and system of record before proposing a build."),
        ("Talk me through it. I'm on my phone and only see the first screen.","Give the current step and the label they should see. Wait for the observed result before advancing."),
        ("If it happens again, handle it the same way.","Clarify what qualifies as the same event and what the user is authorizing. Offer a reusable rule for review.")],
    "Research and design":[
        ("Make it work like that setup we did last week, but for another client.","Recover the workflow pattern and ask which project owns the change. Keep client records separate."),
        ("Moses keeps choosing the wrong door after I correct him.","Reconstruct the two interpretations and keep a synthetic regression example. Check selection after the correction."),
        ("I read that a new model does this better.","Find the source, identify the capability, then compare on the same task. Report what was measured."),
        ("Try it out. I might want to ship it later.","Prepare a testable draft and keep release as a separate decision.")],
}


def db(request):
    from app.routers.doorks_assistant import allowed
    workspace=allowed(request)
    if workspace not in {"pds","sdc"}:raise HTTPException(403,"Select an assistant.")
    folder=Path(request.app.state.data_dir)/"assistant_memory"
    if workspace=="sdc" and not owner(request):
        # An unbound SDC admin may teach the assistant in their own notebook.
        # Historical owner notes and PDS inheritance remain owner-scoped.
        user=request.state.auth_user
        if isinstance(user,dict) and user.get("id"):
            identity=hashlib.sha256(str(user["id"]).encode()).hexdigest()
            folder=folder/"admins"/identity
        else:
            folder=folder/"unbound"
    return folder,workspace


def read(path):
    return json.loads(path.read_text()) if path.exists() else {}


def catalog(request):
    folder,workspace=db(request)
    bins={name:[{"situation":a,"guidance":b} for a,b in pairs] for name,pairs in EXAMPLES.items()
          if workspace=="sdc" or name!="Research and design"}
    scopes=["pds","sdc"] if workspace=="sdc" and owner(request) else [workspace]
    for scope in scopes:
        for name,notes in read(folder/(scope+".json")).items():
            bins.setdefault(name,[]).extend(dict(situation=title,guidance=row["text"],revision=row["revision"],scope=scope,source=row.get("citation","")) for title,row in notes.items())
    return bins


def recall(request,topic="",query=""):
    from app.services.assistant_activity import report as report_activity
    report_activity("Searching saved knowledge bins")
    from app.services import assistant_knowledge as graph
    _,scope=db(request)
    bins=catalog(request)
    custom=[dict(bin=name,**row) for name,rows in bins.items() for row in rows if graph.permitted(name,scope)]
    nodes=graph.outline(scope,[row["bin"] for row in custom])
    if topic and topic not in nodes:return {"available":graph.children(nodes,"")}
    if query:
        if query.strip().upper().startswith("K1-"):
            from app.services.assistant_practice import resolve
            case=resolve(scope,query)
            if not case or not graph.under(case["bin"],topic):return []
            for note in custom:
                if note["bin"]==case["bin"] and note["situation"]==case["record_id"]:
                    case.update(guidance=note["guidance"],source=note.get("source",""),kind="Reviewed practice")
            return [case]
        from app.services.jesus_radar import local_research_rows
        custom.extend(local_research_rows(request.app.state.data_dir,scope))
        from app.services.pds_reference_watch import knowledge_rows
        custom.extend(knowledge_rows(request.app.state.data_dir,query))
        from app.services.assistant_links import enrich
        return enrich(scope,graph.search(scope,topic,query,custom),query,note_rows(request))
    if not topic:return {"available":{name:nodes[name] for name in graph.children(nodes,"")}}
    from app.services.assistant_links import card_reference, library
    if topic in library()["cards"]:
        return [card_reference(topic)]+[row for row in custom if row["bin"]==topic]
    return ([row for row in custom if row["bin"]==topic]+graph.details(scope,topic).get("examples",[]))[:24]


def note_rows(request):
    folder,scope=db(request)
    scopes=["pds","sdc"] if scope=="sdc" and owner(request) else [scope]
    return [(origin,path,title,row) for origin in scopes for path,notes in read(folder/(origin+".json")).items()
            for title,row in notes.items()]


def save(request,topic,title,text,revision,*,center=False,related=None,source="Chat",citation=None):
    from app.services.assistant_knowledge import SEP,permitted
    folder,scope=db(request)
    if not (owner(request) or (center and request.state.auth_role=="office_admin" and isinstance(request.state.auth_user,dict) and request.state.auth_user.get("id"))):
        raise HTTPException(403,"Assistant owner required.")
    path_name=SEP.join(part.strip() for part in topic.split("/"))
    bits=path_name.split(SEP)
    if (not 1<=len(bits)<=8 or any(not part or len(part)>60 for part in bits) or len(path_name)>240
            or not permitted(path_name,scope) or not title.strip() or not text.strip() or len(title)>150 or len(text)>1200):
        raise HTTPException(422,"Give the note a bin, short title and guidance.")
    title=title.strip()
    path=folder/(scope+".json")
    with file_transaction(path):
        data=read(path);notes=data.setdefault(path_name,{})
        current=notes.get(title,{})
        if current.get("revision","")!=revision:raise HTTPException(409,"This note changed. Reopen it before editing.")
        now=datetime.now(timezone.utc).isoformat()
        user=request.state.auth_user
        rev=hashlib.sha256((now+" "+text).encode()).hexdigest()
        existing=list(current.get("history",[]))
        if current:
            existing.append({k:current[k] for k in ("text","revision","at","by","related","source","citation") if k in current})
        notes[title]={"text":text.strip(),"revision":rev,"at":now,"by":str(user.get("name") or user["id"]),
                      "created":current.get("created",current.get("at",now)),"related":list(current.get("related",[]) if related is None else related),
                      "citation":current.get("citation","") if citation is None else citation,
                      "source":source,"history":existing}
        atomic_write_text(path,json.dumps(data))
    return dict(bin=path_name,title=title,revision=rev,scope=scope)


def style_path(request):
    folder,scope=db(request)
    uid=hashlib.sha256(str(request.state.auth_user["id"]).encode()).hexdigest()
    return folder/"styles"/scope/(uid+".json")


def note_feedback(request,level,turn):
    if level not in {"brief","detailed"} or not turn or not isinstance(request.state.auth_user,dict) or not request.state.auth_user.get("id"):return
    path=style_path(request)
    with file_transaction(path):
        data=read(path);ratings=data.get("recent",[])
        if any(r[0]==turn for r in ratings):return
        data["recent"]=(ratings+[[turn,level]])[-8:]
        atomic_write_text(path,json.dumps(data))


def preference(request):
    if not isinstance(request.state.auth_user,dict) or not request.state.auth_user.get("id"):return ""
    folder,scope=db(request)
    personal=style_path(request)
    ratings=read(personal).get("recent",[])
    if not ratings and scope=="sdc" and owner(request):
        ratings=read(folder/"styles"/"pds"/personal.name).get("recent",[])
    levels=[r[1] for r in ratings[-3:]]
    if len(levels)>=2 and levels[-1]==levels[-2]:
        return "This user recently preferred "+levels[-1]+" replies. Follow their current request first."
    return ""


def user_archive(request):
    folder,_=db(request)
    return folder/"conversations"/hashlib.sha256(str(request.state.auth_user["id"]).encode()).hexdigest()


def remember_office_turn(request,payload,result):
    if not owner(request) or request.session.get("active_platform")!="pds" or not payload.task_context:return
    task=payload.task_context
    if not re.fullmatch(r"[a-f0-9-]{32,36}",task.thread) or not task.turn:return
    path=user_archive(request)/(task.thread+".json")
    with file_transaction(path):
        data=read(path);turns=data.setdefault("turns",[])
        if not any(row["id"]==task.turn for row in turns):
            turns.append(dict(id=task.turn,question=payload.message,answer=result.get("answer","")))
            atomic_write_text(path,json.dumps(data))


def search_chats(request,query):
    if not owner(request):raise HTTPException(403,"Private chat recall requires the configured owner.")
    folder,scope=db(request)
    sources=[("Moses",user_archive(request))]
    if scope=="sdc":
        from app.services.jesus_threads import root
        sources.append(("Jesus",root(request)))
    words=set(re.findall(r"\w{3,}",query.casefold()))
    matches=[]
    for assistant,directory in sources:
        for path in directory.glob("*.json"):
            if not re.fullmatch("[a-f0-9-]{32,36}",path.stem):continue
            for row in read(path).get("turns",[]):
                text=row["question"]+"\n"+row["answer"]
                tokens=set(re.findall(r"\w{3,}",text.casefold()))
                score=len(words & tokens)
                if score:
                    first=min((text.casefold().find(w) for w in words & tokens))
                    matches.append((score,dict(assistant=assistant,chat=path.stem,
                                   excerpt=text[max(0,first-100):first+550])))
    matches.sort(key=lambda item:item[0],reverse=True)
    return [row for _,row in matches[:6]]

def compact_context(rows):
    """Deduplicate linked evidence and omit browsing-only fields from the model input."""
    records=[]
    identifiers={}
    def add(path,text,source):
        key=(path,text,source)
        if key not in identifiers:
            identifiers[key]=len(records)
            records.append({k:v for k,v in dict(bin=path,rule=text,source=source).items() if v})
        return identifiers[key]
    edges=[]
    for row in rows:
        rule=row["guidance"]
        if row.get("kind") in {"Research lead","Authored case"}:
            rule=row["situation"]+" — "+rule
        if row.get("finding"):
            rule+=" Source finding: "+row["finding"]
        origin=add(row["bin"],rule,row.get("source",""))
        for conn in row.get("connections",[])[:1]:
            end=add(conn["bin"],conn["guidance"],conn.get("source",""))
            edges.append([origin,end,[step["reason"] for step in conn["trail"]]])
    return json.dumps({"records":records,"links":edges},ensure_ascii=False,separators=(",",":"))
