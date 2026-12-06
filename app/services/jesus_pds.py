"""Owner-directed PDS conversation from SDC, with explicit approval for each turn."""
import copy
import re
import uuid

from fastapi import HTTPException, Request

from app.services.assistant_teaching import owner


def pds_scope(request):
    from app.services.jesus_studio import require_studio
    require_studio(request)
    return Request({**request.scope,"session":{"active_platform":"pds","user_id":request.state.auth_user["id"]},
                    "state":{"auth_user":copy.copy(request.state.auth_user),"auth_role":request.state.auth_role}})


def relay(request, payload):
    text = payload.message.strip()
    proposed = re.fullmatch(r"(?:ask Moses|PDS)\s*:\s*(.{1,1500})", text, re.I | re.S)
    approve = re.fullmatch(r"(approve|cancel) PDS ([a-f0-9]{12})", text, re.I)
    if not (proposed or approve):
        return None
    if request.session.get("active_platform") != "sdc" or not owner(request):
        raise HTTPException(403, "The SDC assistant owner can direct PDS requests.")
    from pathlib import Path
    import json
    from app.services.file_transaction import atomic_write_text, file_transaction
    from app.routers.doorks_assistant import chat, Message, MosesTaskContext

    # Isolate each Jesus chat. Never accept a PDS thread, business record, or role
    # supplied by the caller as authority.
    import hashlib
    thread = payload.task_context.thread if payload.task_context else (payload.saved_thread or "default")
    scope = hashlib.sha256((request.state.auth_user["id"] + "/" + thread).encode()).hexdigest()
    path = Path(request.app.state.data_dir) / "assistant_teaching" / "pds_requests" / (scope + ".json")
    with file_transaction(path):
        state = json.loads(path.read_text()) if path.exists() else {"thread":uuid.uuid4().hex,"version":0}
        if proposed:
            message = proposed[1].strip()
            if state.get("pending",{}).get("message") != message:
                state["pending"]={"id":uuid.uuid4().hex[:12],"message":message}
            item = state["pending"]
            request.state.assistant_review = {"approve":f"Approve PDS {item['id']}","decline":f"Cancel PDS {item['id']}","label":"Send to Moses"}
            answer = f"Send this to PDS as your office-admin account?\n{message}\nApprove PDS {item['id']} or cancel PDS {item['id']}."
        else:
            item=state.get("pending")
            if not item or item["id"]!=approve[2].lower():
                raise HTTPException(409,"This PDS request is no longer pending.")
            state.pop("pending")
            atomic_write_text(path,json.dumps(state))
            if approve[1].lower()=="cancel":
                answer="PDS request cancelled."
            else:
                delegated=pds_scope(request)
                turn=MosesTaskContext(thread=state["thread"],version=state["version"],turn=uuid.uuid4().hex)
                result=chat(Message(message=item["message"],task_context=turn),delegated)
                state["version"]=result.get("task_version",state["version"])
                answer=result.get("answer") or "PDS returned a workspace view. Open PDS to review it."
                if result.get("navigation") or result.get("workspace_card") or result.get("document_drafts"):
                    answer+="\nUse the PDS workspace to open the linked record or editor."
        atomic_write_text(path,json.dumps(state))
        return {"workspace":"sdc","answer":answer,"matches":[],"navigation":[]}
