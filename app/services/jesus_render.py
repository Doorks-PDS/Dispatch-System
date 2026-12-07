"""Deploy an exact repository revision to its configured Render service."""
from app.services.atlas_settings import setting
import json
import os
import re

import httpx
from fastapi import HTTPException
from app.services.file_transaction import atomic_write_text, file_transaction
from app.services.jesus_files import project_store
from app.services.jesus_studio import render_service

FAILED = {"build_failed","update_failed","pre_deploy_failed","canceled","cancelled"}


def api(method, path, *, body=None):
    token = setting("ATLAS_RENDER_DEPLOY_TOKEN") if method=="POST" else (
        setting("ATLAS_RENDER_READ_TOKEN") or setting("ATLAS_RENDER_DEPLOY_TOKEN"))
    if not token:
        raise HTTPException(503, "Configure the Render "+("deploy" if method=="POST" else "read")+" credential in the studio environment.")
    try:
        response=httpx.request(method,"https://api.render.com/v1/"+path,headers={"Authorization":"Bearer "+token},
                               json=body,timeout=12,follow_redirects=False)
        response.raise_for_status()
        return response.json()
    except httpx.HTTPStatusError as exc:
        raise HTTPException(502,f"Render returned HTTP {exc.response.status_code}. Check the service, access and deployment status.") from None
    except (httpx.HTTPError,ValueError):
        raise HTTPException(502,"Render did not confirm the result. Check render status.") from None


def receipt(dep):
    return f"Render {dep.get('status') or 'status pending'} · {dep.get('id') or 'ID pending'} · commit {(dep.get('commit') or {}).get('id') or 'pending'}"


def run(request,project,repo,args):
    from app.services.jesus_terminal import github
    service=render_service(project)
    if not service:
        raise HTTPException(409,"Set the Render service ID for "+project+".")
    prefix=f"services/{service}"
    if args==["render","status"]:
        recent=api("GET",prefix+"/deploys?limit=5")
        return "\n".join(receipt(row["deploy"]) for row in recent) or "No deployment receipts for "+project+"."
    if len(args) not in {2,3} or args[1] not in {"deploy","retry"}:
        raise HTTPException(422,"Use render status or render deploy <main commit>.")
    current=github(repo,"/commits/main")["sha"]
    if len(args)==2:
        return f"{repo} main · {current}\nDeploy this revision with render deploy {current}"
    sha=args[2]
    if not re.fullmatch("[a-f0-9]{40}",sha) or sha!=current:
        raise HTTPException(409,"The selected revision must match the current main commit of "+repo+".")
    linked=api("GET",prefix)
    remote=str(linked.get("repo") or "").removesuffix(".git").rstrip("/").casefold()
    if (remote!="https://github.com/"+repo.casefold() or linked.get("branch")!="main"
            or linked.get("id")!=service or linked.get("type") not in {"web_service","private_service","background_worker","static_site"}):
        raise HTTPException(409,"Render did not verify this service is connected to "+repo+" on main.")
    path=project_store(request,project).with_suffix(".deploy.json")
    with file_transaction(path):
        ledger=json.loads(path.read_text()) if path.exists() else {}
        key=service+"/"+sha
        prior=ledger.get(key,{})
        history=api("GET",prefix+"/deploys?limit=20")
        latest=next((row["deploy"] for row in history if (row["deploy"].get("commit") or {}).get("id")==sha),None)
        if prior.get("id") and (not latest or latest["id"]==prior["id"]):
            checked=api("GET",prefix+"/deploys/"+prior["id"])
            if (checked.get("commit") or {}).get("id") not in {None,sha}:
                raise HTTPException(409,"Render returned a receipt for another revision.")
            latest=checked
        if prior.get("uncertain") and (not latest or latest.get("id")==prior.get("previous")):
            return "The earlier deploy request is unconfirmed. Check Render activity before submitting another deploy."
        if latest:
            status=latest.get("status","")
            if status not in FAILED|{"deactivated"}:
                return receipt(latest)
            if status in FAILED and args[1]!="retry":
                return receipt(latest)+f"\nRetry this revision with render retry {sha}"
        if args[1]=="retry" and (not latest or latest.get("status") not in FAILED):
            raise HTTPException(409,"Retry requires a failed or canceled deployment for this exact revision.")
        if not setting("ATLAS_RENDER_DEPLOY_TOKEN"):
            raise HTTPException(503,"Set ATLAS_RENDER_DEPLOY_TOKEN in the studio environment.")
        # A timeout after transmission must not create a second deploy on a double tap.
        ledger[key]={"uncertain":True,"previous":latest.get("id") if latest else ""}
        atomic_write_text(path,json.dumps(ledger))
        try:
            dep=api("POST",prefix+"/deploys",body={"commitId":sha})
        except HTTPException as exc:
            if any(f"HTTP {code}." in str(exc.detail) for code in (400,401,403,404,422)):
                ledger.pop(key)
                atomic_write_text(path,json.dumps(ledger))
            raise
        if not isinstance(dep,dict) or not re.fullmatch(r"dep-[a-z0-9]+",str(dep.get("id",""))):
            raise HTTPException(502,"Render returned no usable deployment ID. Check render status.")
        ledger[key]={"id":dep["id"]}
        atomic_write_text(path,json.dumps(ledger))
        return receipt(dep)+"\nUse render status to follow the deployment."
