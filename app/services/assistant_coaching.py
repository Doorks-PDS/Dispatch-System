"""Capture workflow friction without collecting field transcripts or customer records."""
import hashlib
import json
import re
from pathlib import Path

from app.services.assistant_teaching import owner
from app.services.file_transaction import atomic_write_text, file_transaction


TOPICS = {
    "ticket": ("Job selection", "Show distinct candidate tickets with the address and last visit when a job match is ambiguous."),
    "schedule": ("Schedule interpretation", "Preserve crew pairs, day, visit order and notes when one spoken schedule contains several assignments."),
    "document": ("Document drafting", "Check document type, visit grouping, parts and crew against the selected job before preparing the draft."),
    "part": ("Parts matching", "Ask for the missing model or variant when several supplier parts could match the description."),
    "dialogue": ("Conversation follow-through", "Carry the user's correction into the next turn and ask only for unresolved information."),
}
CORRECTION = re.compile(r"\b(?:that(?:'s| is) (?:not what i|the wrong)|wrong (?:job|ticket|crew|part|invoice|day|one)|i (?:said|meant)|keeps? (?:asking|picking|selecting|forgetting)|you (?:missed|misunderstood)|no[, ]+(?:the|i meant|i said))\b", re.I)


def observe(request, payload):
    workspace = request.session.get("active_platform")
    folder = getattr(request.app.state, "data_dir", None)
    if workspace not in {"pds", "sdc"} or not folder or not CORRECTION.search(payload.message):
        return
    # Only category counts leave the originating workspace. Never save the literal
    # transcript, contact, invoice amount or technician name in the learning bin.
    text = payload.message
    categories = (("schedule", r"crew|schedul|second stop|technician|first stop"),
                  ("document", r"invoice|estimate|proposal|multi.trip"), ("part", r"model|catalog|part number"),
                  ("ticket", r"job|address|ticket|first one|second one"))
    topic = next((name for name, pattern in categories if re.search(pattern, text, re.I)), "dialogue")
    turn = payload.saved_turn or getattr(payload.task_context, "turn", "")
    uid = str(request.state.auth_user.get("id", ""))
    key = hashlib.sha256((uid + "/" + turn).encode()).hexdigest() if turn else None
    path = Path(folder)/"assistant_teaching"/("feedback-"+workspace+".json")
    with file_transaction(path):
        data = json.loads(path.read_text()) if path.exists() else {"counts": {}, "recent": []}
        if key and key in data["recent"]:
            return
        if key:
            data["recent"] = (data["recent"]+[key])[-512:]
        data["counts"][topic] = data["counts"].get(topic, 0)+1
        atomic_write_text(path,json.dumps(data))
    if data["counts"][topic]>=2:
        from app.services.assistant_center import propose
        paths={"ticket":"Dispatch / Visits / Open Work","schedule":"Dispatch / Board / Stop order",
               "document":"Business / Estimates / Scope","part":"Purchasing / Catalog / Item identity",
               "dialogue":"Dialogue / Corrections / Last instruction"}
        title,rule=TOPICS[topic]
        propose(request,workspace,paths[topic],title,rule,"Repeated workflow correction")


def suggestions(request):
    active = request.session.get("active_platform")
    if not ((active == "sdc" and owner(request)) or (active == "pds" and request.state.auth_role == "office_admin")):
        return []
    result = []
    for workspace in (active,):
        path = Path(request.app.state.data_dir)/"assistant_teaching"/("feedback-"+workspace+".json")
        from app.services.assistant_efficiency import findings
        result.extend(findings(request.app.state.data_dir,workspace))
        counts = json.loads(path.read_text())["counts"] if path.exists() else {}
        for key, count in counts.items():
            title, fix = TOPICS[key]
            result.append(dict(title=title, workspace=workspace.upper(), count=count, proposal=fix))
    if active=="sdc":
        from app.services.jesus_pins import location as pins_path, read
        from app.services.jesus_studio import projects
        from app.services.jesus_radar import assessment
        for project in projects():
            for key,pin in read(pins_path(request,project)).items():
                cases=pin.get("trials",{})
                outcome=assessment(cases)
                if "Recommend a reviewed change." in outcome:
                    result.append(dict(title=pin["observation"],workspace=project,count=len(cases),evidence=outcome,
                                       proposal=pin["evidence"][-1]["test"],command=f"Prepare pin {key} for {project}"))
    return sorted(result, key=lambda row: row["count"], reverse=True)


def conversational(request, payload):
    from fastapi import HTTPException
    from app.services.assistant_teaching import handle
    from app.services.assistant_playbook import reference_answer
    from app.services.jesus_pds import relay
    workspace = request.session.get("active_platform")
    if workspace not in {"sdc","pds"}:
        return None
    text = payload.message.strip()
    lookup=re.fullmatch(r"(?:search|look (?:in|through)|check|consult) (?:the |our |my )?(?:research |knowledge |conversation )?bins? (?:about |for |on )?(.{2,500})",text,re.I|re.S)
    if not lookup:
        lookup=re.fullmatch(r"(?:what (?:does our guide|do our bins) say about|remind me how we handle|what is our process for) (.{3,450})",text,re.I)
    if lookup:
        from app.services.assistant_memory import recall
        hits=recall(request,query=lookup[1])[:3]
        lines=[]
        paths=[]
        for hit in hits:
            if hit["bin"] in paths:
                continue
            paths.append(hit["bin"])
            parts=[hit["bin"],hit["guidance"]]
            if hit.get("kind")=="Research lead":parts.insert(1,hit["situation"])
            if hit.get("finding"):
                parts.append("Source finding · "+hit["finding"])
            if hit.get("source"):
                parts.append(hit["source"])
            for link in hit.get("connections",[])[:1]:
                parts.append("Connected through "+" → ".join(step["path"] for step in link["trail"]))
                parts.extend(step["reason"] for step in link["trail"])
                parts.append(link["guidance"])
                if link.get("source"):parts.append(link["source"])
                paths.append(link["bin"])
            lines.append("\n".join(parts))
        return dict(workspace=workspace,answer="\n\n".join(lines) or "I couldn't find a matching bin.",
                    conversation_bins=list(dict.fromkeys(paths)),navigation=[],read_only=True)
    if text.casefold().rstrip(".!?") in {"show conversation bins","open conversation bins"}:
        from app.services.assistant_memory import recall
        bins=recall(request)["available"]
        return {"workspace":workspace,"answer":"Choose a conversation bin.","conversation_bins":list(bins),"navigation":[]}
    if text.casefold().startswith("open conversation bin "):
        from app.services.assistant_memory import recall
        from app.services import assistant_knowledge as graph
        from app.services.assistant_memory import catalog
        topic=text[len("open conversation bin "):].strip()
        roots=catalog(request)
        nodes=graph.outline(workspace,[key for key,rows in roots.items() for row in rows])
        if topic in nodes:
            rows=recall(request,topic)[:3]
            info=graph.details(workspace,topic)
            answer=[topic+" · "+str(nodes[topic])+" references and practice cases"]
            if info.get("guidance"):answer.append(info["guidance"])
            answer.extend(row["situation"]+"\n"+row["guidance"] for row in rows)
            if info.get("source"):answer.append(info["source"]["url"])
            from app.services.assistant_links import network
            from app.services.assistant_memory import note_rows
            linked=network(workspace,note_rows(request)).get(topic,{})
            if linked:
                answer.append("Connected bins\n"+"\n".join(key+" · "+why for key,why in list(linked.items())[:4]))
            return {"workspace":workspace,"answer":"\n\n".join(answer),
                    "conversation_bins":list(dict.fromkeys(graph.children(nodes,topic)+list(linked))),"navigation":[]}
    if workspace=="pds" and text.lower().rstrip(".?!") in {"show improvement bin","open improvement bin","show the improvement bin"}:
        if request.state.auth_role != "office_admin":
            from fastapi import HTTPException
            raise HTTPException(403, "Office admin access required.")
        rows = suggestions(request)
        return {"workspace":workspace, "read_only":True, "navigation":[], "answer":"\n\n".join(
            row["title"]+" · "+(row.get("evidence") or f'{row["count"]} possible corrections.')+"\n"+row["proposal"] for row in rows
        ) or "No PDS workflow corrections have been flagged yet."}
    if workspace=="pds" and re.fullmatch(r"(?:(?:show|open|explain|walk me through)(?: me)? (?:the )?)?(?:pds|doorks|dorks) (?:field guide|guide|capabilities)[?.! ]*",text,re.I):
        from app.services.assistant_guides import chat_index, available_views, CHAPTERS
        return {"workspace":workspace,"read_only":True,"answer":chat_index(request),
                "guide_views":[dict(v,chapter=CHAPTERS[v["key"]]) for v in available_views(request)],"navigation":[]}
    if re.fullmatch(r"(?:(?:show|open)(?: me)? (?:the )?)?(?:commercial door|business|receptionist) (?:field )?guide[?.! ]*",text,re.I):
        from app.services.assistant_guides import HARDWARE,BUSINESS
        from app.services.assistant_playbook import FIELD
        cards=HARDWARE+FIELD[:5] if "commercial" in text.lower() else BUSINESS[-2:-1] if "receptionist" in text.lower() else BUSINESS
        return {"workspace":workspace,"read_only":True,"answer":"\n\n".join(title+"\n"+guide+("\n"+src if src else "") for title,_,guide,src in cards),"navigation":[]}
    if payload.task_context or payload.saved_thread:
        if re.search(r"\b4040xp\b",text,re.I) and re.match(r"^(?:how|which|explain)",text,re.I) and re.search(r"adjust|regulate|latch speed|backcheck",text,re.I) and not re.search(r"pull.side|top.jamb|parallel.arm",text,re.I):
            from app.services.assistant_clarify import offer
            question="How is the LCN 4040XP mounted?"
            request.state.assistant_question=offer(question,["Pull side","Top jamb","Parallel arm"])
            return {"workspace":workspace,"answer":question,"matches":[],"navigation":[]}
    answer = None
    choose_project = False
    improvements = []
    if workspace == "sdc" and owner(request):
        from app.services import atlas_workflow_review, atlas_reference_browser
        browser = atlas_reference_browser.handle(request, payload)
        if browser is not None:
            return {"workspace": workspace, "read_only": True, "navigation": [], **browser}
        review = atlas_workflow_review.review(request, payload)
        if review is not None:
            return {"workspace": workspace, "read_only": True, "navigation": [], "answer": review}
        from app.services import jesus_series, jesus_delivery
        from app.services import jesus_pins
        action=jesus_series.control(request,text)
        pins=re.fullmatch(r"Show research pins(?: for ([a-z0-9-]+))?",text,re.I)
        fix=re.fullmatch(r"Prepare pin ([a-f0-9]{12}) for ([a-z0-9-]+)",text,re.I)
        if text.casefold().rstrip("?.!") in {"show ai research","open ai research","show research radar"}:
            from app.services.jesus_radar import overview
            action=overview(request)
        if pins:action=jesus_pins.summary(request,pins[1] or "doorks")
        if fix:action=jesus_pins.proposal(request,fix[2],fix[1])
        verify=re.fullmatch(r"(?:check|verify) Metricool (?:brand )?([a-z0-9-]+)",text,re.I)
        if verify:action="Verified Metricool brand "+jesus_series.verify(verify[1].lower(),request.app.state.data_dir)["blogId"]
        track=re.fullmatch(r"(?:track|check|show) (?:build|change|release)(?: progress)?(?: ([a-f0-9]{12}|latest))?[.!? ]*",text,re.I)
        release=re.fullmatch(r"Release reviewed ([a-f0-9]{12}) (\d+) ([a-f0-9]{40})",text)
        if release:action=jesus_delivery.release(request,*release.groups())
        review_release=re.fullmatch(r"(?:review release|prepare (?:the )?release|(?:go ahead[, ]+(?:and )?)?(?:push (?:it )?and )?deploy (?:it|this change))(?: ([a-f0-9]{12}|latest))?[.! ]*",text,re.I)
        if review_release:
            reference=review_release[1]
            if not reference and getattr(request.state,"jesus_thread",None):
                from app.services.jesus_threads import history
                try:
                    earlier=history(request,request.state.jesus_thread)["turns"]
                except HTTPException as err:
                    if err.status_code!=404:raise
                    earlier=[]
                for entry in reversed(earlier):
                    prior=(entry.get("assistant_review") or {}).get("approve","")
                    found=re.fullmatch(r"Approve change ([a-f0-9]{12})",prior,re.I)
                    if found:
                        reference=found[1];break
            action=jesus_delivery.progress(request,reference,prepare_release=True) if reference else "Which change should I release? Give me the change reference, or choose Review latest release."
        if text=="Keep release pending":action="Release kept pending."
        if track:
            action=jesus_delivery.progress(request,track[1] or "latest")
        series=re.fullmatch(r"Review weekly schedule ([a-f0-9-]{32,36}) ([a-f0-9-]{32,36})",text)
        if series:
            from fastapi import HTTPException
            from app.services.jesus_reels import answers
            if series[1]!=getattr(request.state,"jesus_thread",None):
                raise HTTPException(409,"Open the original schedule.")
            action=jesus_series.prepare(request,*answers(request,series[1],series[2],jesus_series.FIELDS))
        if action:
            return {"workspace":workspace,"answer":action,"navigation":[]}
        experiment=re.fullmatch(r"Review experiment ([a-f0-9-]{32,36}) ([a-f0-9-]{32,36})",text)
        if experiment:
            from fastapi import HTTPException
            from app.services.jesus_forms import EXPERIMENT
            from app.services.jesus_reels import answers
            thread,turn=experiment.groups()
            if thread!=getattr(request.state,"jesus_thread",None):
                raise HTTPException(409,"Open the original experiment.")
            question,baseline,proposal,test,result=answers(request,thread,turn,EXPERIMENT)
            brief=f"{proposal}\nQuestion: {question}\nObserved: {baseline}\nTest: {test}\nReported result and source: {result}"
            if len(brief)>1200:
                raise HTTPException(422,"Summarize the experiment in a new build request of up to 1,200 characters.")
            return {"workspace":workspace,"answer":handle(request,"Propose code change: "+brief),"navigation":[]}
        from app.services import jesus_business_design, jesus_setup
        design = jesus_business_design.handle(request,payload)
        if design is not None:
            return {"workspace":workspace,"answer":design,"navigation":[]}
        provider=jesus_setup.requested(text)
        if provider is not None:
            return {"workspace":workspace,"answer":jesus_setup.guide(request,provider),"navigation":[]}
        if re.match(r"^research (?:on )?the web\b",text,re.I):
            from app.services.moses_agent import readiness
            status=readiness("sdc")
            if not status["ready_for_live_check"] or not status["internet_research_requested"]:
                return {"workspace":"sdc","answer":"Web research needs the SDC agent, OpenAI API key and SDC_ATLAS_WEB_SEARCH_ENABLED on Render. Open Connection status to check setup.","navigation":[]}
        from app.services.jesus_forms import requested,TEMPLATES
        if text.casefold().strip(".!?") in {"create a form","make a form","build a form"}:
            return {"workspace":"sdc","answer":"What would you like to collect? Choose a starting form or describe the fields you need.","form_options":list(TEMPLATES),"navigation":[]}
        form=requested(text) if payload.saved_thread else None
        if form:
            return {"workspace":workspace,"answer":form["title"],"studio_form":form,"navigation":[]}
        from app.services.jesus_studio import projects, receipt
        from app.services.jesus_marketing import marketing
        from app.services.jesus_reels import publish
        creative=publish(request,text) or marketing(request,text)
        if creative:
            return {"workspace":workspace,"answer":creative,"navigation":[],"matches":[]}
        draft_request = re.fullmatch(r"Review project file ([a-z0-9-]+) ([a-f0-9]{64}) (.{1,200})",text)
        if draft_request:
            from fastapi import HTTPException
            from app.services.jesus_files import files
            project, revision, name = draft_request.groups()
            draft = files(request,project,name)
            if draft["revision"] != revision:
                raise HTTPException(409,"The file changed. Review the latest saved version.")
            from app.services.jesus_files import CHAT_FILE_BYTES
            if len(draft["content"].encode()) > CHAT_FILE_BYTES:
                return {"workspace":workspace,"answer":"This file is ready in Project files. Stage and push it from Terminal to review the full diff.","navigation":[]}
            result = handle(request,"Propose code change: Integrate the reviewed project file "+name+" and test its behavior.",
                            project=project,draft={**draft,"name":name})
            return {"workspace":workspace,"answer":result,"navigation":[]}
        targeted = re.fullmatch(r"Propose code change for ([a-z0-9-]+):\s*(.{1,1200})",text,re.S)
        if targeted:
            return {"workspace":workspace,"answer":handle(request,"Propose code change: "+targeted[2],project=targeted[1]),"navigation":[],"matches":[]}
        previous = getattr(request.state, "jesus_previous_question", "")
        if previous and len(previous)<=1200:
            alias = re.sub(r"^(?:use |for )?(?:project )?", "", text.lower()).strip(" .!?")
            if alias in projects():
                return {"workspace":workspace,"answer":handle(request,"Propose code change: "+previous,project=alias),"navigation":[],"matches":[]}
        check = re.fullmatch(r"(?:check|verify|test) (?:the |my |our )?(github|codex|render|openai|twilio|resend)(?: connection| status| deployment| workflow)?(?: for (?:project )?([a-z0-9-]+))?[?.! ]*", text, re.I)
        if check:
            return {"workspace":workspace,"answer":receipt(request,check[1],(check[2] or "doorks").lower()),"matches":[],"navigation":[]}
        if text.lower().rstrip(".?!") in {"show projects","which projects can you build for"}:
            return {"workspace":workspace,"answer":"Available development projects:\n"+"\n".join(f"{key} · {repo}" for key,repo in projects().items()),"matches":[],"navigation":[]}
        if re.fullmatch(r"(?:show (?:me )?(?:the )?(?:improvement bin|learning signals)|what (?:is|does) atlas (?:getting wrong|struggle with))[?.! ]*", text, re.I):
            rows = suggestions(request)
            improvements = rows[:5]
            answer = "\n\n".join(f"{r['workspace']} · {r['title']}\n"+(r.get("evidence") or str(r["count"])+" possible correction(s).")+"\n"+r["proposal"] for r in rows) or "No workflow corrections have been flagged yet."
        elif re.match(r"^(?:(?:hey[, ]+)?atlas[, ]+)?(?:please |can you |could you |i (?:want|need) (?:you )?to |let.s )?(?:build|implement|redesign|rewrite|develop|fix|improve)\b",text,re.I) and re.search(r"software|app\b|atlas|dashboard|feature|workflow|moses|website|integration",text,re.I):
            targets = projects()
            named = [key for key in targets if re.search(r"\b(?:for|project|in) (?:project )?"+re.escape(key)+r"\b",text,re.I)]
            if len(named)>1 or (not named and re.search(r"\b(?:client|customer|new (?:app|software)|project)\b",text,re.I)):
                choose_project = True
                answer = "Which project should own this build? Available projects: "+", ".join(targets)+". Reply with the project name."
            elif len(text)>1200:
                answer = "Which part should I build first? Give me the first change in a few sentences."
            else:
                answer = handle(request, "Propose code change: "+text, project=named[0] if named else "doorks")
        elif re.fullmatch(r"(?:what(?:'s| is)(?: (?:still|in))?|show(?: me)?|check) (?:the |our )?(?:(?:pds|sdc|saddleback) )?open work(?: bin)?[?!. ]*", text, re.I):
            from app.services.sdc_operations import handoff
            return handoff(request) if "pds" not in text.lower() else relay(request,payload.model_copy(update={"message":"PDS: "+text}))
        elif re.search(r"\b(?:pds )?parts (?:sales report|orders and inquiries|storefront (?:sales|orders))\b",text,re.I):
            from app.services.reception_chat import sales_overview
            return {"workspace":"sdc","read_only":True,"matches":[],**sales_overview(request,"sales report")}
        elif re.match(r"^(?:show|find|pull up|open|check|who|what|schedule|move|assign)\b",text,re.I) and re.search(r"\b(?:pds|open work|dispatch board|technician schedule)\b",text,re.I) and not re.search(r"\b(?:sdc|saddleback|atlas)\b",text,re.I):
            return relay(request,payload.model_copy(update={"message":"PDS: "+text})) if len(text)<=1500 else None
    if not answer and owner(request) and re.match(r"^(?:from now on[, ]+|in future[, ]+|next time[, ]+|going forward[, ]+|remember (?:that |to ))",text,re.I) and len(text)<=1200:
        answer = handle(request,"Teach: "+text)
    if not answer:
        answer = reference_answer(workspace,text)
    return {"workspace":workspace,"answer":answer,"matches":[],"navigation":[],"choose_project":choose_project,"improvements":improvements} if answer else None
