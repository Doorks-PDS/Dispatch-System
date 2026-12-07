"""Workspace-scoped administration of reference bins, source links and reviewed notes."""
from app.services.atlas_settings import chat_model
import json
import os
from datetime import datetime, timezone

from fastapi import HTTPException
from pydantic import BaseModel, Field, ValidationError, field_validator
from urllib.parse import urlsplit

from app.services import assistant_knowledge as graph, assistant_memory as memory, assistant_links
from app.services.assistant_teaching import owner
from app.services.file_transaction import atomic_write_text, file_transaction


class Idea(BaseModel):
    words: str = Field(min_length=1,max_length=6000)
    path: str = Field(default="",max_length=240)


class Note(BaseModel):
    path: str = Field(min_length=1,max_length=240)
    title: str = Field(min_length=1,max_length=150)
    guidance: str = Field(min_length=1,max_length=1200)
    related: list[str] = Field(default_factory=list,max_length=8)
    revision: str = Field(default="",max_length=64)


    citation: str | None = Field(default=None,max_length=1600)

    @field_validator("citation")
    @classmethod
    def valid_citation(cls,value):
        if value:
            url=urlsplit(value)
            if (url.scheme!="https" or not url.hostname or url.username or url.password
                    or any(c.isspace() or ord(c)<32 for c in value) or "\\" in value):
                raise ValueError("Enter a public HTTPS source link.")
        return value


class Move(BaseModel):
    path: str = Field(min_length=1,max_length=240)
    destination: str = Field(min_length=1,max_length=240)
    snapshot: str = Field(min_length=1,max_length=64)


def access(request,platform):
    _,scope=memory.db(request)
    if (scope!=platform or request.state.auth_role!="office_admin" or
            not isinstance(request.state.auth_user,dict) or not request.state.auth_user.get("id")):
        raise HTTPException(403,"Open the assistant center in the authorized admin workspace.")
    return scope


def clean(path,scope):
    chunks=[part.strip() for part in path.split("/")]
    value=graph.SEP.join(chunks)
    if (not 1<=len(chunks)<=8 or any(not part or len(part)>60 or any(ord(c)<32 for c in part) for part in chunks)
            or len(value)>240 or not graph.permitted(value,scope)):
        raise HTTPException(422,"Choose a valid bin in this workspace.")
    return value


def snapshot(data,path):
    import hashlib
    selected={k:v for k,v in data.items() if graph.under(k,path)}
    return hashlib.sha256(json.dumps(selected,sort_keys=True).encode()).hexdigest()


def browse(request,scope,path="",query="",offset=0):
    access(request,scope)
    notes=memory.note_rows(request)
    nodes=graph.outline(scope,[key for _,key,_,_ in notes])
    if path and path not in nodes:raise HTTPException(404,"This bin is unavailable.")
    children=graph.children(nodes,path)
    result=dict(path=path,children=[dict(path=key,count=nodes[key]) for key in children],count=nodes.get(path,0))
    if query:
        result["matches"]=memory.recall(request,path,query)[:8]
        # Include custom topics whose title matches even if they contain little text.
        result["matching_bins"]=[p for p in nodes if graph.under(p,path) and query.casefold() in p.casefold()][:16]
    info=graph.details(scope,path,max(0,offset),5)
    result.update(info)
    edges=assistant_links.network(scope,notes)
    result["connections"]=[dict(path=p,reason=why) for p,why in edges.get(path,{}).items() if p in nodes]
    result["related"]=[item["path"] for item in result["connections"]]
    if path=="Technical Library / Manufacturer documents / Weekly discoveries":
        from app.services.pds_reference_watch import search
        result["manufacturer_links"]=search(request.app.state.data_dir,query,limit=12)
    if scope=="sdc" and path=="Research library":
        from app.services.jesus_radar import intake_view
        from app.services.jesus_studio import projects
        result["intake"]=dict(intake_view(request.app.state.data_dir),projects=list(projects()) if owner(request) else [])
    if path:
        result["destinations"]=sorted(p for p in edges if p!=path and p in nodes)
    result["notes"]=[dict(title=title,scope=origin,**row) for origin,key,title,row in notes if key==path]
    for item in result.get("examples",[]):
        if item.get("record_id"):
            for note in result["notes"]:
                if note["title"]==item["record_id"]:
                    item.update(guidance=note["text"],kind="Reviewed practice")
    if not path:
        from app.services.assistant_coaching import suggestions
        from app.services.technical_bins import discover_lessons
        discover_lessons(request,scope)
        items=memory.read(proposal_file(request,scope))
        result["pending"]=[r for r in items.values() if r["status"]=="pending"]
        result["reviewed"]=[r for r in reversed(list(items.values())) if r["status"]!="pending"][:30]
        result["suggestions"]=suggestions(request)
        result["count"]=sum(nodes[key] for key in children)
    elif path not in graph.outline(scope):
        folder,_=memory.db(request)
        own=memory.read(folder/(scope+".json"))
        if any(graph.under(key,path) for key in own):
            result["snapshot"]=snapshot(own,path)
    if path:
        for note in result["notes"]:
            tag=str(note.get("source",""))
            if tag.startswith("Suggestion "):
                row=memory.read(proposal_file(request,scope)).get(tag.split(" ",1)[1],{})
                source=row.get("source","")
                if source.startswith("Technical bin "):
                    note["technical_node"]=source.removeprefix("Technical bin ")
    return result


def organize(request,scope,idea):
    access(request,scope)
    notes=memory.note_rows(request)
    nodes=graph.outline(scope,[key for _,key,_,_ in notes])
    selected=clean(idea.path,scope) if idea.path else ""
    nearby=memory.recall(request,query=idea.words)[:4]
    base=selected or (nearby[0]["bin"] if nearby else "Dialogue / Conversation")
    suggestions=list(dict.fromkeys([item["bin"] for row in nearby[:2] for item in row.get("connections",[])]
                                   +[row["bin"] for row in nearby]))
    suggestions=[p for p in suggestions if p!=base and p in nodes]
    fallback=dict(path=base,title=" ".join(idea.words.split())[:95],guidance=idea.words,
                  related=suggestions[:3],method="Reference match")
    if not os.getenv("OPENAI_API_KEY"):
        return fallback
    from openai import OpenAI, OpenAIError
    try:
        response=OpenAI(timeout=15,max_retries=0).chat.completions.create(
            model=chat_model(scope),response_format={"type":"json_object"},
            messages=[{"role":"system","content":"Organize an admin's idea into a reusable reference note for "+scope+
                       ". Return JSON with path, title, guidance and related (array of paths). Use a specific short title and actionable guidance under 1200 characters. Preserve exceptions and uncertainty. Prefer the selected path or a relevant existing path. Propose a new sub-bin if needed. Connections must be existing paths. No tool execution. Never invent policy, record values or approvals."},
                      {"role":"user","content":json.dumps({"idea":idea.words,"selected":selected,"existing":list(nodes)})}])
        note=Note.model_validate_json(response.choices[0].message.content or "{}")
        draft_path=clean(note.path,scope)
        links=list(dict.fromkeys(p for p in (note.related or suggestions) if p in nodes and p!=draft_path))
        return dict(path=draft_path,title=note.title,guidance=note.guidance,related=links[:8],method="AI draft")
    except (OpenAIError,ValidationError,HTTPException,ValueError,IndexError):
        fallback["method"]="AI unavailable · reference match"
        return fallback


def apply(request,scope,note,source="Admin center"):
    access(request,scope)
    path=clean(note.path,scope)
    existing=graph.outline(scope,[key for _,key,_,_ in memory.note_rows(request)])
    links=list(dict.fromkeys(note.related))
    if any(p not in existing or p==path for p in links):
        raise HTTPException(422,"Choose related bins already in this workspace.")
    return memory.save(request,path,note.title,note.guidance,note.revision,related=links,center=True,source=source,citation=note.citation)


def move(request,scope,change):
    access(request,scope)
    path,dest=clean(change.path,scope),clean(change.destination,scope)
    folder,_=memory.db(request)
    storage=folder/(scope+".json")
    if path in graph.outline(scope) or graph.under(dest,path):
        raise HTTPException(422,"Select a custom bin and a destination outside its branch.")
    all_nodes=graph.outline(scope,[key for _,key,_,_ in memory.note_rows(request)])
    if dest in all_nodes:raise HTTPException(409,"The destination already exists.")
    with file_transaction(storage):
        data=memory.read(storage)
        if not any(graph.under(k,path) for k in data):raise HTTPException(404,"Custom bin unavailable.")
        if snapshot(data,path)!=change.snapshot or any(graph.under(k,dest) for k in data):
            raise HTTPException(409,"This branch changed. Reopen it before moving.")
        now=datetime.now(timezone.utc).isoformat()
        user=request.state.auth_user
        def translate(key):
            return dest+key[len(path):] if graph.under(key,path) else key
        updated={}
        for key,items in data.items():
            new=clean(translate(key),scope)
            for title,row in items.items():
                links=[translate(k) for k in row.get("related",[])]
                if key!=new or links!=row.get("related",[]):
                    previous={k:row[k] for k in ("text","revision","at","by","related","source","citation") if k in row}
                    row.setdefault("history",[]).append(dict(previous,path=key))
                    row.update(related=links,at=now,by=str(user.get("name") or user["id"]),source="Bin moved")
                    row["revision"]=memory.hashlib.sha256((now+new+title).encode()).hexdigest()
            updated[new]=items
        atomic_write_text(storage,json.dumps(updated))
    return {"path":dest}


def proposal_file(request,scope):
    folder,active=memory.db(request)
    if active!=scope:raise HTTPException(403,"Select the proposal's workspace.")
    return folder/("proposals-"+scope+".json")


def propose(request,scope,path,title,guidance,origin="Assistant suggestion"):
    import hashlib
    draft=Note(path=clean(path,scope),title=title,guidance=guidance)
    key=hashlib.sha256((draft.path+"\n"+title+"\n"+guidance).encode()).hexdigest()[:16]
    file=proposal_file(request,scope)
    with file_transaction(file):
        pending=memory.read(file)
        if key not in pending:
            pending[key]=dict(id=key,path=draft.path,title=title,proposal=guidance,source=origin,
                              created=datetime.now(timezone.utc).isoformat(),status="pending")
            atomic_write_text(file,json.dumps(pending))
    return {"id":key,"status":pending[key]["status"]}


def decide(request,scope,key,accept,note=None):
    access(request,scope)
    file=proposal_file(request,scope)
    with file_transaction(file):
        pending=memory.read(file)
        row=pending.get(key)
        if not row:raise HTTPException(404,"Suggestion unavailable.")
        if row["status"]!="pending":return dict(bin=row.get("bin",row["path"]),status=row["status"])
        if accept:
            tag="Suggestion "+key
            saved=next(((p,r) for origin,p,t,r in memory.note_rows(request) if origin==scope
                        and any(entry.get("source")==tag for entry in [r,*r.get("history",[])])),None)
            if saved:row["bin"]=saved[0]
            else:row["bin"]=apply(request,scope,note,source=tag)["bin"]
        user=request.state.auth_user
        row.update(status="accepted" if accept else "dismissed",by=str(user.get("name") or user["id"]),
                   reviewed=datetime.now(timezone.utc).isoformat())
        atomic_write_text(file,json.dumps(pending))
    return dict(bin=row.get("bin",row["path"]),status=row["status"])


def route(request,scope,start,destination):
    access(request,scope)
    notes=memory.note_rows(request)
    nodes=graph.outline(scope,[p for _,p,_,_ in notes])
    if start not in nodes or destination not in nodes:
        raise HTTPException(404,"Choose two available bins.")
    edges=assistant_links.network(scope,notes)
    trail=next((steps for target,steps in assistant_links.routes(edges,start,len(nodes))
                if target==destination),[])
    return dict(start=start,destination=destination,steps=trail)
