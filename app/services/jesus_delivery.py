"""Follow one owner-approved request from its workflow run to a deployment receipt."""
from app.services.atlas_settings import setting
import os
import re

import httpx
from fastapi import HTTPException
from app.services.assistant_teaching import location,rows
from app.services.jesus_studio import projects,render_service,require_studio
from app.services.jesus_terminal import github


def progress(request,reference,prepare_release=False):
    require_studio(request)
    changes=[r for r in rows(location(request,"sdc")) if r["kind"]=="change"]
    item=next((r for r in reversed(changes) if reference in {"latest",r["id"]}),None)
    if not item:return "No matching development request."
    repo=item["repo"]
    if projects().get(item.get("project","doorks"))!=repo:
        raise HTTPException(409,"The repository mapping changed.")
    report=[f"Change {item['id']} · {repo} · {item['status']}"]
    if item["status"] not in {"submitted","dispatch unconfirmed"}:
        return "\n".join(report)
    from app.services.assistant_activity import report as report_activity
    report_activity("Checking the GitHub build")
    runs=github(repo,"/actions/workflows/jesus-review.yml/runs?event=workflow_dispatch&branch=main&per_page=100")["workflow_runs"]
    run=next((r for r in runs if r["display_title"] in [brand+" review "+item["id"] for brand in ("Atlas","Jesus")]),None)
    if not run:return report[0]+"\nNo matching run in the latest 100 workflow runs."
    report.append(run["html_url"])
    jobs=github(repo,f"/actions/runs/{int(run['id'])}/attempts/{int(run['run_attempt'])}/jobs?per_page=100")["jobs"]
    for job in jobs:
        report.append(f"{job['name']} · {job.get('conclusion') or job['status']}")
        for step in job.get("steps",[]):
            if step.get("conclusion")=="failure":report.append("  Failed step · "+step["name"])
    prefix="atlas" if run["display_title"].startswith("Atlas ") else "jesus"
    head=f"{repo.split('/')[0]}:{prefix}/review-{int(run['id'])}-{int(run['run_attempt'])}"
    pulls=github(repo,f"/pulls?state=all&base=main&head={head}")
    if not pulls:return "\n".join(report)
    pr=pulls[0];report.append(pr["html_url"]+"/files")
    if not pr.get("merged_at"):
        if prepare_release:
            from app.services.jesus_terminal import require_pr
            number=str(pr["number"])
            current=require_pr(repo,number)
            if current["head"]["ref"]!=head.split(":",1)[1]:
                raise HTTPException(409,"Review branch changed.")
            sha=current["head"]["sha"]
            command=f"Release reviewed {item['id']} {number} {sha}"
            request.state.assistant_review={"label":"Test, merge and deploy","approve":command,"decline":"Keep release pending"}
            report.append(f"Release {repo} PR #{number} at {sha}. Approval runs tests and merges this revision if they pass. Hosting follows the repository deployment configuration.")
        else:
            from app.services.assistant_activity import report as report_activity
            report_activity("Checking the GitHub build")
            runs=github(repo,"/actions/workflows/jesus-release.yml/runs?event=workflow_dispatch&branch=main&per_page=50")["workflow_runs"]
            release=next((r for r in runs if r["display_title"] in [f"{brand} release PR {pr['number']} at {pr['head']['sha']}" for brand in ("Atlas","Jesus")]),None)
            if release:report.extend(["Release · "+str(release.get("conclusion") or release["status"]),release["html_url"]])
        return "\n".join(report+["Awaiting merge."])
    sha=pr.get("merge_commit_sha","")
    report.append("Merged · "+str(sha))
    service=render_service(item.get("project","doorks"))
    token=setting("ATLAS_RENDER_READ_TOKEN")
    if not token or not service:
        return "\n".join(report+["Render receipt unavailable for this project."])
    try:
        response=httpx.get(f"https://api.render.com/v1/services/{service}/deploys",headers={"Authorization":"Bearer "+token},params={"limit":20},timeout=8)
        response.raise_for_status()
        deploy=next((d["deploy"] for d in response.json() if (d["deploy"].get("commit") or {}).get("id")==sha),None)
        report.append("Render · "+deploy["status"] if deploy else "No matching deployment among the latest 20.")
    except (httpx.HTTPError,TypeError,ValueError,KeyError,AttributeError):
        report.append("Render did not verify this deployment.")
    return "\n".join(report)

def release(request,reference,number,sha):
    from app.services.file_transaction import atomic_write_text,file_transaction
    from app.services.jesus_terminal import require_pr
    from app.services.jesus_threads import history,root
    import json
    require_studio(request)
    thread=getattr(request.state,"jesus_thread","")
    chat=history(request,thread)
    command=f"Release reviewed {reference} {number} {sha}"
    latest=chat["turns"][-1] if chat["turns"] else {}
    if (latest.get("assistant_review") or {}).get("approve")!=command:
        raise HTTPException(409,"Review the release in this conversation first.")
    item=next((r for r in rows(location(request,"sdc")) if r["id"]==reference and r["kind"]=="change"),None)
    if not item or projects().get(item["project"])!=item["repo"]:
        raise HTTPException(409,"Project changed. Review the release again.")
    repo=item["repo"]
    pr=require_pr(repo,number)
    if pr["head"]["sha"]!=sha or not re.fullmatch(r"(?:atlas|jesus)/review-\d+-\d+",pr["head"]["ref"]):
        raise HTTPException(409,"Revision changed. Review the new code first.")
    path=root(request)/"releases"/(reference+"-"+sha+".json")
    with file_transaction(path):
        if path.exists():
            return "Release "+json.loads(path.read_text())["state"]+". Check build progress."
        atomic_write_text(path,json.dumps({"state":"unconfirmed"}))
        github(repo,"/actions/workflows/jesus-release.yml/dispatches",method="POST",payload={"ref":"main","inputs":{"pr":number,"sha":sha}})
        atomic_write_text(path,json.dumps({"state":"submitted"}))
    return "Release submitted for "+sha+". Check build progress for the test and deployment receipts."
