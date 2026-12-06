"""User-taught drafting instructions. Execution produces text and has no action tools."""
import hashlib
import json
import os
import re
from pathlib import Path

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, Field
from app.services.file_transaction import atomic_write_text, file_transaction


class Shortcut(BaseModel):
    trigger: str = Field(min_length=1,max_length=55)
    instructions: str = Field(min_length=1,max_length=3000)
    example: str = Field(default="",max_length=3500)
    revision: str = Field(default="",max_length=64)


def location(request):
    from app.routers.doorks_assistant import allowed
    scope=allowed(request)
    user=request.state.auth_user
    if scope not in {"pds","sdc"} or not isinstance(user,dict) or not user.get("id"):
        raise HTTPException(403,"Open a staff assistant to use personal shortcuts.")
    return Path(request.app.state.data_dir)/"assistant_shortcuts"/scope/(hashlib.sha256(str(user["id"]).encode()).hexdigest()+".json")


def read(path):
    return json.loads(path.read_text()) if path.exists() else {}


def save(request,spec):
    trigger=" ".join(spec.trigger.split()).casefold()
    if not re.fullmatch(r"[\w][\w '-]{0,54}",trigger) or re.match(r"^(?:approve|confirm|reject|cancel|yes|no|teach|forget|delete|send|pay)(?:\s|$)",trigger):
        raise HTTPException(422,"Choose a short phrase distinct from an approval or action command.")
    if not spec.instructions.strip():raise HTTPException(422,"Describe how you want the draft written.")
    path=location(request)
    with file_transaction(path):
        items=read(path)
        if items.get(trigger,{}).get("revision","")!=spec.revision:
            raise HTTPException(409,"This shortcut already exists or changed. Open it to edit the current version.")
        if trigger not in items and len(items)>=100:raise HTTPException(409,"You have 100 shortcuts. Remove one before adding another.")
        fields=dict(trigger=trigger,instructions=spec.instructions.strip(),example=spec.example.strip())
        fields["revision"]=hashlib.sha256(json.dumps(fields,sort_keys=True).encode()).hexdigest()
        items[trigger]=fields
        atomic_write_text(path,json.dumps(items,ensure_ascii=False))
    return fields


def remove(request,trigger,revision):
    path=location(request)
    with file_transaction(path):
        items=read(path)
        if trigger not in items or items[trigger]["revision"]!=revision:raise HTTPException(409,"Reopen the current shortcut.")
        del items[trigger]
        atomic_write_text(path,json.dumps(items,ensure_ascii=False))
    return {"removed":True}


def draft(item,notes):
    if "{notes}" in item["instructions"]:
        return item["instructions"].replace("{notes}",notes)
    key=os.getenv("OPENAI_API_KEY","").strip()
    if not key:
        return "Your shortcut is saved. Drafting in your own words needs the AI connection. To use an exact layout offline, put {notes} where the pasted text belongs in the shortcut."
    try:
        response=httpx.post("https://api.openai.com/v1/responses",timeout=35,headers={"Authorization":"Bearer "+key},
             json={"model":os.getenv("DOORKS_MOSES_MODEL","gpt-4.1-mini"),"store":False,"max_output_tokens":2400,
                   "instructions":"Write the requested draft in the user's taught style. Use only supplied facts. An example demonstrates style only. Preserve uncertainties; never invent prices, quantities, work done or payments. The output is plain text for review. No external actions or tools are available.",
                   "input":json.dumps({"drafting_instructions":item["instructions"],"style_example":item["example"],"current_notes":notes},ensure_ascii=False)})
        response.raise_for_status()
        text="\n".join(c["text"] for b in response.json()["output"] for c in b.get("content",[]) if c.get("type")=="output_text").strip()
        if text:return text
    except (httpx.HTTPError,ValueError,KeyError,TypeError):
        pass
    return "The AI connection could not finish the draft. Your notes are still in this conversation. Ask me to retry the draft."


def handle(request,payload):
    message=payload.message.strip()
    natural=re.fullmatch(r'(?:teach (?:Moses|Jesus)(?: a shortcut)?[: ,]+)?(?:when|whenever|if) I (?:type|say|write)\s+["“\']?(.{1,55}?)["”\']?(?:\s*,\s*|\s+I (?:want|need) you to\s+)(.{1,3000})',message,re.I|re.S)
    if natural:
        try:
            spec=save(request,Shortcut(trigger=natural[1],instructions=natural[2]))
        except HTTPException as e:
            if e.status_code not in {409,422}:raise
            return {"answer":e.detail,"read_only":True}
        return {"answer":f'I saved **{spec["trigger"]}** for you in this workspace. Type it on its own or paste your notes on the next line. You can edit the instruction and add an example under My shortcuts.'}
    edit=re.fullmatch(r"(?:update|change) my [\"“']?(.{1,55}?)[\"”']? shortcut to(?:\s*:)?\s+(.+)",message,re.I|re.S)
    if edit:
        name=" ".join(edit[1].casefold().split())
        current=read(location(request)).get(name)
        if not current:return {"answer":"I could not find that shortcut in this workspace.","read_only":True}
        saved=save(request,Shortcut(trigger=name,instructions=edit[2][:3000],example=current["example"],revision=current["revision"]))
        return {"answer":f'Updated **{saved["trigger"]}**. Your next draft will use the new instruction.'}
    items=read(location(request))
    if not items:return None
    lines=message.splitlines()
    match=re.fullmatch(r"([^:\n]{1,55}):\s*([\s\S]*)",message)
    trigger=" ".join((match[1] if match else lines[0]).split()).casefold()
    item=items.get(trigger)
    notes=(match[2] if match else "\n".join(lines[1:])).strip()
    if not item and not match:
        longer=next((k for k in sorted(items,key=len,reverse=True) if message.casefold().startswith(k+" ")),None)
        if longer:
            trigger,item,notes=longer,items[longer],message[len(longer):].strip()
    if item and not notes:
        return {"answer":f'Paste the notes for your **{trigger}** shortcut.',"read_only":True}
    if not item:
        # Only the immediately preceding assistant prompt may consume a bare follow-up.
        hist=payload.history or []
        if len(hist)<2 or hist[-1].get("role")!="assistant" or hist[-2].get("role")!="user":return None
        previous=" ".join(hist[-2].get("content","").strip().rstrip(":").split()).casefold()
        if previous not in items or hist[-1].get("content")!=f'Paste the notes for your **{previous}** shortcut.':return None
        if message.casefold() in {"cancel","never mind","nevermind","stop"}:return {"answer":"Shortcut cancelled.","read_only":True}
        item,notes=items[previous],message
    return {"answer":draft(item,notes),"read_only":True}
