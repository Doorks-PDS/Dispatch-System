"""Personal SDC conversation history and a daily review suggestion."""
import hashlib
import json
import re
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from app.services.assistant_teaching import location, rows
from app.services.assistant_coaching import suggestions
from app.services.file_transaction import atomic_write_text, file_transaction


def root(request):
    from app.routers.doorks_assistant import allowed
    if allowed(request)!="sdc":
        raise HTTPException(403,"Open Atlas in SDC.")
    user=request.state.auth_user
    if not isinstance(user,dict) or not user.get("id"):
        raise HTTPException(403,"A signed-in account is required.")
    uid=hashlib.sha256(str(user["id"]).encode()).hexdigest()
    return Path(request.app.state.data_dir)/"jesus_chats"/uid


def history(request, key):
    if not re.fullmatch("[a-f0-9-]{32,36}",key):
        raise HTTPException(422,"Invalid conversation.")
    path=root(request)/(key+".json")
    if not path.exists():
        raise HTTPException(404,"Conversation unavailable.")
    return json.loads(path.read_text())


def sidebar(request):
    folder=root(request)
    chats=[]
    recent_failures=0
    today_date=datetime.now(ZoneInfo("America/Los_Angeles")).date()
    for p in folder.glob("*.json"):
        if p.stem=="suggestion":
            continue
        data=json.loads(p.read_text())
        for turn in data["turns"][-12:]:
            if turn.get("at") and 0 <= (today_date-datetime.fromisoformat(turn["at"]).astimezone(ZoneInfo("America/Los_Angeles")).date()).days < 7:
                if re.search(r"unavailable|could not verify|unable to|not configured",turn["answer"],re.I):
                    recent_failures+=1
        chats.append({k:data[k] for k in ("id","title","updated")})
    path=folder/"suggestion.json"
    today=datetime.now(ZoneInfo("America/Los_Angeles")).date().isoformat()
    with file_transaction(path):
        tip=json.loads(path.read_text()) if path.exists() else {}
        if tip.get("day")!=today or tip.get("scope")!="atlas-sdc":
            rules=rows(location(request,"sdc"))
            tip={"day":today,"scope":"atlas-sdc"}
            pending=[r for r in rules if r["status"]=="pending"]
            if pending:
                tip.update(title="Review an improvement",text=pending[-1]["text"],
                           command="Show change requests" if pending[-1]["kind"]=="change" else "Show lessons")
            elif signals := suggestions(request):
                first = signals[0]
                tip.update(title=first["workspace"]+" · "+first["title"],
                           text=(first.get("evidence") or f'{first["count"]} possible corrections.')+" "+first["proposal"],
                           command=first.get("command") or "Propose code change: "+first["proposal"])
            elif recent_failures>=2:
                tip.update(title="Improve recovery when a tool is unavailable",
                           text=f"{recent_failures} recent replies reported unavailable tools or unverified results.",
                           command="Propose code change: When an SDC tool is unavailable, show which connection needs attention and preserve the unfinished request.")
            elif not any(r["kind"]=="lesson" and r["status"]=="approved" for r in rules):
                tip.update(title="Teach Atlas your first house rule",text="How should an SDC estimate describe the next step for the customer?",command="Teach Atlas: ")
            atomic_write_text(path,json.dumps(tip))
    if request.state.auth_role=="office_admin":
        from app.services.technical_bins import discover_lessons
        from app.services import assistant_center as center, assistant_memory as memory
        discover_lessons(request,"sdc")
        pending=memory.read(center.proposal_file(request,"sdc"))
        candidate=next((row for row in pending.values() if row["status"]=="pending" and row.get("source","").startswith("Technical bin ")),None)
        if candidate:
            tip={"title":"Create a learning bin?","text":candidate["title"]+" · "+candidate["path"],
                 "action":"review_technical_lesson"}
    return {"chats":sorted(chats,key=lambda r:r["updated"],reverse=True),"suggestion":tip}


def respond(request,payload,run):
    folder=root(request)
    key=payload.saved_thread
    path=folder/(key+".json")
    with file_transaction(path):
        data=json.loads(path.read_text()) if path.exists() else {"id":key,"title":payload.message.strip()[:72],"turns":[],"updated":""}
        prior=next((r for r in data["turns"] if r.get("id")==payload.saved_turn),None)
        if prior:
            if prior["question"]!=payload.message:
                raise HTTPException(409,"This message changed. Start a new turn.")
            return {"workspace":"sdc","answer":prior["answer"],"editor_preview":prior.get("editor_preview",[]),"navigation":prior.get("navigation",prior.get("atlas_mail_links",[])),"assistant_review":prior.get("assistant_review"),"clarification":prior.get("clarification"),"studio_image_url":prior.get("studio_image_url"),"studio_form":prior.get("studio_form"),"form_turn":prior["id"],"conversation_bins":prior.get("conversation_bins"),"public_topic":prior.get("public_topic"),"research_sources":prior.get("research_sources",[])}
        from app.services.jesus_pds import legacy_handoff
        context=[]
        for turn in data["turns"][-5:]:
            if legacy_handoff(turn) or "atlas_browser_links" in turn:
                continue
            question=turn.get("display_question",turn["question"])
            excerpt=question if len(question)<=1200 else question[:500]+" … "+question[-695:]
            context.extend([{"role":"user","content":excerpt},{"role":"assistant","content":turn["answer"][:1200]}])
            form=turn.get("studio_form") or {}
            if "values" in form:
                context[-1]["content"]+="\nUser-entered form data: "+json.dumps(dict(zip(form["fields"],form["values"])),ensure_ascii=False)[:3000]
        request.state.jesus_thread = key
        last = data["turns"][-1] if data["turns"] else {}
        request.state.sdc_quote = data.get("sdc_quote",{})
        request.state.atlas_finance_active = bool(last.get("atlas_finance_active"))
        request.state.sdc_navigation = last.get("sdc_navigation",[])
        request.state.atlas_mail_context = data.get("atlas_mail_context",{})
        request.state.atlas_mail_links = last.get("atlas_mail_links", [])
        request.state.atlas_browser_links = last.get("atlas_browser_links", [])
        request.state.jesus_previous_question = last.get("project_request",last.get("question","")) if last.get("choose_project") else ""
        request.state.business_design = data.get("business_design")
        result=run(payload.model_copy(update={"history":context}),request)
        if request.state.business_design and request.state.business_design.get("template") and request.state.business_design!=data.get("business_design") and not result.get("assistant_review"):
            result={**result,"editor_preview":["Field service template","Intake → dispatch","Estimate → purchase order","Receiving → installation","Completion → invoicing"],
                    "navigation":[*result.get("navigation",[]),dict(target="platform_editor",label="Preview workspace modules",group="Business Hub")]}
        if request.state.business_design:
            data["business_design"] = request.state.business_design
        image_url=getattr(request.state,"studio_image_url",None)
        if image_url:
            result={**result,"studio_image_url":image_url}
        form=result.get("studio_form") or getattr(request.state,"studio_form",None)
        if form:
            result={**result,"studio_form":form,"form_turn":payload.saved_turn}
        data["updated"]=datetime.now(ZoneInfo("UTC")).isoformat()
        data["turns"].append({"at":data["updated"],"id":payload.saved_turn,"question":payload.message,"display_question":getattr(request.state,"clarified_answer",payload.message),"answer":str(result.get("answer") or ""),"choose_project":bool(result.get("choose_project")),"assistant_review":result.get("assistant_review"),"clarification":result.get("clarification"),"studio_image_url":image_url,"studio_form":form,"conversation_bins":result.get("conversation_bins")})
        if "atlas_browser_links" in result:
            data["turns"][-1]["atlas_browser_links"] = result["atlas_browser_links"]
        for key in ("research_sources","public_topic","editor_preview"):
            if result.get(key):
                data["turns"][-1][key]=result[key]
        if result.get("atlas_finance_active"):
            data["turns"][-1]["atlas_finance_active"]=True
        if "sdc_quote" in result:
            data["sdc_quote"] = result.pop("sdc_quote")
        elif data.get("sdc_quote"):
            data["sdc_quote"]["paused"] = True
        if "atlas_mail_context" in result:
            data["atlas_mail_context"] = result["atlas_mail_context"]
        elif data.get("atlas_mail_context"):
            data["atlas_mail_context"]["paused"] = True
        if result.get("sdc_navigation"):
            data["turns"][-1]["sdc_navigation"]=result.pop("sdc_navigation")
        if result.get("navigation"):
            data["turns"][-1]["navigation"] = result["navigation"]
        if result.get("atlas_mail_links"):
            data["turns"][-1]["atlas_mail_links"]=result["atlas_mail_links"]
        if result.get("choose_project") and result.get("dialogue_recovery"):
            data["turns"][-1]["project_request"] = request.state.jesus_previous_question or payload.message
        atomic_write_text(path,json.dumps(data))
    return result
