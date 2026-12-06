"""Per-conversation assistant handoff without changing the signed-in workspace."""
import hashlib
import json
from pathlib import Path

from fastapi import HTTPException,Request

from app.services.assistant_teaching import owner
from app.services.file_transaction import atomic_write_text,file_transaction
from app.services import jesus_threads


def scoped(request,assistant,origin):
    from app.routers.doorks_assistant import allowed
    platform=allowed(request)
    if not owner(request):
        raise HTTPException(403,"The configured office admin can switch assistants.")
    target={"Jesus":"sdc","Moses":"pds"}[assistant]
    uid=request.state.auth_user["id"]
    conversation=hashlib.sha256(f"{uid}/{platform}/{origin}/{assistant}".encode()).hexdigest()[:32]
    local=Request({**request.scope,"session":{"active_platform":target,"user_id":uid},
                   "state":{"auth_user":dict(request.state.auth_user),"auth_role":request.state.auth_role}})
    return local,conversation


def archive(request,assistant,origin):
    local,key=scoped(request,assistant,origin)
    if assistant=="Jesus":
        return local,key,jesus_threads.root(local)/(key+".json")
    return local,key,Path(local.app.state.data_dir)/"assistant_side_chats"/(key+".json")


def history(request,assistant,origin):
    _,_,path=archive(request,assistant,origin)
    return {"turns":json.loads(path.read_text())["turns"] if path.exists() else []}


def respond(request,assistant,origin,message,turn):
    from app.routers.doorks_assistant import _reviewed_chat,Message,MosesTaskContext
    local,key,path=archive(request,assistant,origin)
    if assistant=="Jesus":
        return jesus_threads.respond(local,Message(message=message,saved_thread=key,saved_turn=turn),_reviewed_chat)
    with file_transaction(path):
        chat=json.loads(path.read_text()) if path.exists() else {"turns":[],"version":0}
        prior=next((row for row in chat["turns"] if row["id"]==turn),None)
        if prior:
            if prior["question"]!=message:raise HTTPException(409,"This turn already has a different message.")
            return prior
        context=[]
        for row in chat["turns"][-5:]:
            context.extend([{"role":"user","content":row["question"]},{"role":"assistant","content":row["answer"]}])
        result=_reviewed_chat(Message(message=message,history=context,task_context=MosesTaskContext(thread=key,turn=turn,version=chat["version"])),local)
        chat["version"]=result.get("task_version",chat["version"])
        row={"id":turn,"question":message,"answer":result["answer"],"assistant_review":result.get("assistant_review"),
             "clarification":result.get("clarification"),"conversation_bins":result.get("conversation_bins")}
        chat["turns"].append(row)
        atomic_write_text(path,json.dumps(chat))
        return result
