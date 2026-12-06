"""Explicit owner-reviewed workspace lessons and SDC development requests."""
import json
import os
import re
import uuid
from pathlib import Path
from urllib import request as http
from urllib.error import HTTPError, URLError

from fastapi import HTTPException
from app.services.file_transaction import atomic_write_text, file_transaction

REPO = "Doorks-PDS/Dispatch-System"
WORKFLOW = "jesus-review.yml"


def owner(request):
    user = getattr(request.state, "auth_user", None)
    return (isinstance(user, dict) and request.state.auth_role == "office_admin"
            and bool(user.get("id")) and user["id"] == os.getenv("DOORKS_ASSISTANT_OWNER_ID"))


def location(request, workspace):
    if workspace not in {"pds", "sdc"} or request.session.get("active_platform") != workspace:
        raise HTTPException(403, "Select the assistant’s workspace first.")
    return Path(request.app.state.data_dir) / "assistant_teaching" / (workspace + ".json")


def rows(path):
    return json.loads(path.read_text()) if path.exists() else []


def active_lessons(request, workspace, kind="lesson"):
    if workspace not in {"pds", "sdc"} or not getattr(getattr(getattr(request,"app",None),"state",None), "data_dir", None):
        return []
    path=location(request, workspace)
    rules=rows(path)
    if workspace=="sdc" and owner(request):
        rules=rows(path.with_name("pds.json"))+rules
    return list(dict.fromkeys(r["text"] for r in rules if r["kind"]==kind and r["status"]=="approved"))


def dispatch(token, item):
    data = {"ref":"main","inputs":{"request":item["text"] + ("\n\nReviewed project file: "+item["draft"]["name"]+"\n"+item["draft"]["content"] if item.get("draft") else ""),"reference":item["id"]}}
    if item.get("release_after_tests"):
        data["inputs"]["release_after_tests"]="true"
    repo = item.get("repo", REPO)
    url = f"https://api.github.com/repos/{repo}/actions/workflows/{WORKFLOW}/dispatches"
    call = http.Request(url, data=json.dumps(data).encode(), headers={
        "Authorization":"Bearer "+token, "Content-Type":"application/json","Accept":"application/vnd.github+json"})
    with http.urlopen(call, timeout=12) as response:
        if response.status != 204:
            raise ValueError("Unconfirmed workflow dispatch")


def handle(request, message, *, project="doorks", draft=None):
    workspace = request.session.get("active_platform")
    msg = message.strip()
    shared=re.fullmatch(r"Shared ((?:approve|reject|retire) lesson [a-f0-9]{12})",msg,re.I)
    if shared and workspace=="sdc":
        from app.services.jesus_pds import pds_scope
        return handle(pds_scope(request),shared[1])
    if msg.casefold().rstrip(".?!")=="assistant setup":
        if request.state.auth_role!="office_admin":
            raise HTTPException(403,"Office admin required.")
        from app.services.moses_agent import readiness
        config=readiness(workspace)
        account=request.state.auth_user
        integrations=[]
        if workspace=="sdc" and owner(request):
            providers={
                "Codex workflow":("JESUS_GITHUB_ACTIONS_TOKEN",),
                "Render deployment status":("RENDER_SERVICE_ID","JESUS_RENDER_READ_TOKEN"),
                "Twilio":("TWILIO_ACCOUNT_SID","TWILIO_AUTH_TOKEN"),
                "Resend":("RESEND_API_KEY",),
                "Meta campaigns":("JESUS_META_AD_ACCOUNT","JESUS_META_GRAPH_VERSION","JESUS_META_TOKEN"),
                "Higgsfield images":("HF_KEY",),
            }
            for provider,settings in providers.items():
                missing=[key for key in settings if not os.getenv(key)]
                integrations.append(provider+" · "+("configure "+", ".join(missing) if missing else "settings present; verify with provider"))
            integrations.append("Codex also needs the target repository workflow and its OpenAI API secret. These are verified by a GitHub run.")
        return "\n".join([
            "Signed-in account ID: "+str(account["id"]),
            "Teaching owner: "+("this account" if owner(request) else "another account" if os.getenv("DOORKS_ASSISTANT_OWNER_ID") else "unconfigured"),
            "Model connection: "+("configured, untested" if config["ready_for_live_check"] else "setup incomplete"),
            "Web research: "+("enabled" if config["internet_research_requested"] else "off"),
        ] + integrations)
    cmd = re.fullmatch(r"(teach(?: Moses| Jesus| receptionist)?|propose code change)\s*:\s*(.{1,1200})", msg, re.I|re.S)
    auto_release = re.fullmatch(r"approve build and release ([0-9a-f]{12})",msg,re.I)
    if auto_release:
        msg = "approve change "+auto_release[1]
    decision = re.fullmatch(r"(approve|retire|reject) (lesson|change|receptionist) ([0-9a-f]{12})[.!]?", msg, re.I)
    listing = msg.casefold().rstrip(".?!") in {"show lessons","show change requests","show receptionist lessons"}
    briefing = msg.casefold().rstrip(".?!") == "pds operations briefing"
    if not (cmd or decision or listing or briefing):
        return None
    if listing and msg.casefold().rstrip(".?!")=="show lessons" and not owner(request):
        return "\n".join(active_lessons(request,workspace)) or "No approved workspace lessons yet."
    if workspace not in {"pds","sdc"} or not owner(request):
        raise HTTPException(403, "This command requires the configured assistant owner.")
    kind = ("change" if (cmd and cmd[1].lower()=="propose code change") or
            (decision and decision[2].lower()=="change") or msg.lower().startswith("show change") else "lesson")
    if (cmd and cmd[1].casefold()=="teach receptionist") or (decision and decision[2].casefold()=="receptionist") or msg.casefold()=="show receptionist lessons":
        kind="receptionist"
        if workspace!="pds":
            raise HTTPException(403,"Teach the phone receptionist from PDS.")
    if (briefing or kind == "change") and workspace != "sdc":
        raise HTTPException(403, "Use Jesus in SDC for this request.")
    if briefing:
        from app.services.pds_visit_slot import open_work_bucket
        jobs=request.app.state.calendar_store.list_jobs()
        return f"PDS register: {len(jobs)} tickets, including {sum(bool(open_work_bucket(j)) for j in jobs)} in Open Work. Open PDS to act on a ticket."
    if workspace=="sdc" and cmd and cmd[1].casefold()=="teach moses":
        from app.services.jesus_pds import pds_scope
        target=pds_scope(request)
        answer=handle(target,"Teach Moses: "+cmd[2])
        card=target.state.assistant_review.copy()
        for key in ("approve","decline"):
            card[key]="Shared "+card[key]
        request.state.assistant_review=card
        return answer+" This lesson applies to Moses and Jesus."
    if cmd and cmd[1].lower() in {"teach moses","teach jesus"} and cmd[1].lower()!=("teach jesus" if workspace=="sdc" else "teach moses"):
        raise HTTPException(409,"Switch to that assistant’s workspace to teach it.")
    path=location(request,workspace)
    with file_transaction(path):
        items=rows(path)
        if listing:
            return "\n".join(f"{r['id']} · {r['status']} · {r['text']}" for r in items if r["kind"]==kind) or "No entries yet."
        if cmd:
            body=cmd[2].strip()
            if not body:
                raise HTTPException(422,"Enter the instruction to review.")
            from app.services.jesus_studio import projects
            repo = projects().get(project) if kind=="change" else None
            if kind=="change" and not repo:
                raise HTTPException(422,"Choose a configured project: "+", ".join(projects()))
            prior=next((r for r in items if r["kind"]==kind and r["text"]==body and r.get("draft")==draft and r["status"]=="pending" and (kind!="change" or r.get("repo",REPO)==repo)),None)
            item=prior or dict(id=uuid.uuid4().hex[:12],kind=kind,text=body,status="pending")
            if kind=="change":
                item.update(project=project,repo=repo)
                if draft:
                    item["draft"]=draft
            if not prior:
                items.append(item)
            answer=f"Review this {kind}: {body}\n"
            if kind=="lesson":
                answer+="Approved lessons are shared with signed-in staff in this workspace.\n"
            if kind=="receptionist":
                answer+="Approval includes this caller-facing guidance in the next receptionist setup download.\n"
            if kind=="change":
                answer+=f"Target: {repo} (main). Approval sends this exact request to its GitHub workflow. {'This repository is public.' if repo==REPO else 'Repository collaborators can see submitted material; check its visibility.'} Review the draft PR before merging.\n"
            request.state.assistant_review = {"approve":f"Approve {kind} {item['id']}","decline":f"Reject {kind} {item['id']}","label":"Start Codex review" if kind=="change" else "Save this rule"}
            if kind=="change":
                request.state.assistant_review["project"]=project
                if draft:
                    answer += "File included with approval: "+draft["name"]+" ("+draft["revision"][:12]+").\n"+draft["content"]+"\n"
            if kind=="change" and project in os.getenv("JESUS_AUTO_RELEASE_PROJECTS","").split(","):
                request.state.assistant_review.update(release=f"Approve build and release {item['id']}")
                answer+="Build, test & release authorizes the generated change to merge into main automatically if the project suite and repository rules pass.\n"
            answer+=f"Approve {kind} {item['id']} or reject {kind} {item['id']}."
        else:
            verb,_,key=decision.groups()
            verb=verb.lower()
            item=next((r for r in items if r["id"]==key.lower() and r["kind"]==kind),None)
            if not item:
                raise HTTPException(404,"Request unavailable in this workspace.")
            if verb=="retire" and (kind=="change" or item["status"]!="approved"):
                raise HTTPException(409,"Only an approved lesson can be retired.")
            if verb!="retire" and item["status"]!="pending":
                return f"This {kind} is already {item['status']}."
            if verb=="approve" and kind=="change":
                from app.services.jesus_studio import projects
                if projects().get(item.get("project","doorks"))!=item.get("repo",REPO):
                    raise HTTPException(409,"Project mapping changed. Reject this proposal and create a new one.")
                token=os.getenv("JESUS_GITHUB_ACTIONS_TOKEN")
                if not token:
                    raise HTTPException(503,"Configure the SDC GitHub Actions connection before approving.")
                if auto_release:
                    if item.get("project","doorks") not in os.getenv("JESUS_AUTO_RELEASE_PROJECTS","").split(","):
                        raise HTTPException(409,"Automatic release is not configured for this project.")
                    item["release_after_tests"]=True
                else:
                    item.pop("release_after_tests",None)
                item["status"]="dispatch unconfirmed"
                atomic_write_text(path,json.dumps(items))
                try:
                    dispatch(token,item)
                except HTTPError as error:
                    if 400 <= error.code < 500:
                        item["status"]="pending"
                        atomic_write_text(path,json.dumps(items))
                    raise HTTPException(502,"GitHub did not confirm receipt. Check the workflow before retrying.") from None
                except (URLError,TimeoutError,ValueError,OSError):
                    raise HTTPException(502,"Delivery uncertain. Check GitHub Actions before requesting another run.") from None
                item["status"]="submitted"
            else:
                if verb=="approve" and kind!="change" and sum(r["kind"]==kind and r["status"]=="approved" for r in items)>=20:
                    raise HTTPException(409,"Retire an older lesson before approving another.")
                item["status"]={"approve":"approved","reject":"rejected","retire":"retired"}[verb]
            answer=f"{kind.title()} {item['id']} is {item['status']}."
        atomic_write_text(path,json.dumps(items))
        return answer
