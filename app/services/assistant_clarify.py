"""Private, resumable clarification cards for an ambiguous conversational turn."""
import hashlib
import json
import re
import secrets
from pathlib import Path

from fastapi import HTTPException
from app.services.file_transaction import atomic_write_text,file_transaction


def offer(question,choices):
    choices=list(dict.fromkeys(s.strip()[:96] for s in choices if isinstance(s,str) and s.strip()))[:3]
    if len(choices)<2:
        return None
    return {"id":secrets.token_hex(6),"question":question.strip()[:260],"choices":choices}


def contradiction(text,workspace):
    match=re.search(r"\b(?:for|in|to) (Atlas|Moses|PDS|SDC)\s*[,.;!?—-]+\s*(?:but |actually )?not (?:for |in |to )?\1[.!? ]*$",text,re.I)
    if match and workspace=="sdc":
        return offer("Which workspace should get this change?",["Atlas in SDC only","Moses in PDS only","Both assistants"])
    # A trailing exclusion leaves the intended visit day unspecified.
    match=re.search(r"\b(Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)\b[,.;! ]+(?:wait[, ]+|actually[, ]+)?not (?:on )?\1[.!? ]*$",text,re.I)
    if match and re.search(r"schedule|visit|crew|move|book",text,re.I):
        return offer("Which day should I put on the schedule?",[match[1].title(),"Keep it unscheduled","Use another day"])
    return None


def preference_path(folder, workspace, user):
    person=hashlib.sha256((workspace+"/"+str(user)).encode()).hexdigest()
    return Path(folder)/"assistant_teaching"/"choice_order"/(person+".json")


def remember_preference(path, group, label, card_id):
    # Only fixed public labels from built-in questions enter this preference file.
    with file_transaction(path):
        data=json.loads(path.read_text()) if path.exists() else {}
        group_data=data.setdefault(group,{"counts":{},"recent":[]})
        if card_id not in group_data["recent"]:
            counts=group_data["counts"]
            counts[label]=counts.get(label,0)+1
            group_data["recent"]=(group_data["recent"]+[card_id])[-64:]
            atomic_write_text(path,json.dumps(data))


def preferred_order(path, group, choices):
    if not path.exists():
        return choices
    counts=json.loads(path.read_text()).get(group,{}).get("counts",{})
    return sorted(choices,key=lambda choice:-counts.get(choice,0) if counts.get(choice,0)>=2 else 0)


def route(payload,request,run):
    from app.routers.doorks_assistant import allowed
    workspace=allowed(request)
    thread=payload.saved_thread or getattr(payload.task_context,"thread","")
    folder=getattr(request.app.state,"data_dir",None)
    if not thread or not folder or workspace not in {"pds","sdc"}:
        return run(payload,request)
    key=hashlib.sha256((workspace+"/"+str(request.state.auth_user["id"])+"/"+thread).encode()).hexdigest()
    path=Path(folder)/"assistant_teaching"/"clarifications"/(key+".json")
    message=payload.message.strip()
    preference=preference_path(folder,workspace,request.state.auth_user["id"])
    selected=re.fullmatch(r"Answer ([a-f0-9]{12}) option ([1-3])",message,re.I)
    turn=payload.saved_turn or getattr(payload.task_context,"turn","")
    with file_transaction(path):
        saved=json.loads(path.read_text()) if path.exists() else {}
        if saved and turn and saved.get("turn")==turn and saved.get("original")==message:
            return {"workspace":workspace,"answer":saved["card"]["question"],"clarification":saved["card"]}
        if selected and (not saved or selected[1]!=saved["card"]["id"]):
            raise HTTPException(409,"That question is no longer open.")
        repeat = re.fullmatch(r"(?:wait[, ]+)?(?:go back(?: to (?:that|the) question)?|(?:can you )?(?:ask (?:me )?(?:that|the question) again|repeat (?:that|the question)|show (?:me )?(?:those|the) (?:choices|options) again))[?.! ]*",message,re.I)
        if saved and repeat:
            return {"workspace":workspace,"answer":saved["card"]["question"],"clarification":saved["card"]}
        if saved:
            card=saved["card"]
            replies={"first":0,"second":1,"third":2,"the first one":0,"the second one":1,"the third one":2}
            index=int(selected[2])-1 if selected else replies.get(message.lower().strip(".!"),-1)
            if index<0:
                index=next((i for i,s in enumerate(card["choices"]) if s.casefold()==message.casefold()),-1)
            if selected and index>=len(card["choices"]):
                raise HTTPException(422,"Choose a listed option.")
            if message.casefold() in {"cancel","never mind","nevermind"}:
                path.unlink(missing_ok=True)
                return {"workspace":workspace,"answer":"Clarification dismissed."}
            free_reply=(len(message)<=160 and not re.match(r"^(?:show|find|open|build|prepare|approve|reject|retire|check|generate|create|schedule|move|send|draft|propose|teach|what|how|why)\b",message,re.I))
            if 0<=index<len(card["choices"]) or saved.get("awaiting_day") or free_reply:
                reply=card["choices"][index] if 0<=index<len(card["choices"]) else message
                request.state.clarified_answer=reply
                if saved["type"]=="workspace" and reply in card["choices"]:
                    remember_preference(preference,"workspace",reply,card["id"])
                if reply=="Keep it unscheduled":
                    path.unlink(missing_ok=True)
                    return {"workspace":workspace,"answer":"I left the schedule as it was."}
                if reply=="Use another day":
                    saved["awaiting_day"]=True
                    atomic_write_text(path,json.dumps(saved))
                    return {"workspace":workspace,"answer":"Which day works for the visit?"}
                text=saved["original"]
                if saved["type"]=="workspace":
                    text=re.split(r"\b(?:for|in|to) (?:Atlas|Moses|PDS|SDC)\s*[,.;!?—-]+\s*(?:but |actually )?not\b",text,flags=re.I)[0].rstrip(" ,.")
                    text=f"{text} for {reply}."
                elif saved["type"]=="day":
                    text=re.sub(r"\b(Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)\b[,.;! ]+(?:wait[, ]+|actually[, ]+)?not (?:on )?\1[.!? ]*$","",text,flags=re.I).strip()+" · "+reply
                else:
                    text=text+"\nMy clarification: "+reply
                result=run(payload.model_copy(update={"message":text}),request)
                path.unlink(missing_ok=True)
                return result
            path.unlink(missing_ok=True)
        card=contradiction(message,workspace)
        if card:
            kind="workspace" if "Atlas in SDC only" in card["choices"] else "day"
            if kind=="workspace":
                card["choices"]=preferred_order(preference,kind,card["choices"])
        else:
            result=run(payload,request)
            card=getattr(request.state,"assistant_question",None)
            if not card:
                return result
            kind="model"
        atomic_write_text(path,json.dumps({"original":message,"turn":turn,"type":kind,"card":card}))
        return {"workspace":workspace,"answer":card["question"],"clarification":card}
