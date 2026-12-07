"""Repository console for the authenticated SDC owner."""
from app.services.atlas_settings import setting
import json
import os
import re
import shlex
from urllib.error import HTTPError
from urllib.request import Request, build_opener

from fastapi import HTTPException
from app.services.jesus_studio import NoRedirect, projects, require_studio

HELP = """projects                   List connected repositories
git status                 Show saved, staged and committed project files
git pull                   Connect or sync the selected repository's main branch
git ls [directory]         List repository files
git pull <path>            Open a text file in Project files
git add <path> | git add . Stage saved project files
git restore --staged <path> Unstage a file and keep the edit
git diff --staged          Inspect staged changes
git commit -m "message"    Commit the staged snapshot inside Atlas
git push                   Push the workspace branch and open or update its PR
render status              List this project's latest deployment receipts
render deploy              Show the exact main commit ready to deploy
render deploy <SHA>        Deploy that main commit to the mapped service
render retry <SHA>         Retry a failed deployment
git log                    Show recent main commits
git diff 12                Read the proposed patch
gh pr list                 Show open pull requests
gh pr view 12              Inspect a change and its revision
pytest 12                  Run the project test suite on PR 12
gh run list                Show latest test runs and log links
builds                     Track Codex requests and their review PRs
release 12 <full SHA>      Merge a reviewed, passing Atlas PR
codex <request>            Prepare a coding request in chat"""


def github(repo, path, *, method="GET", payload=None, release=False):
    token = setting("ATLAS_GITHUB_RELEASE_TOKEN" if release else "ATLAS_GITHUB_ACTIONS_TOKEN")
    if not token:
        raise HTTPException(503,"Configure the GitHub release connection." if release else "Configure the GitHub project connection.")
    call = Request("https://api.github.com/repos/"+repo+path,method=method,
                   headers={"Authorization":"Bearer "+token,"Accept":"application/vnd.github+json","User-Agent":"SDC-Atlas"},
                   data=json.dumps(payload).encode() if payload is not None else None)
    try:
        with build_opener(NoRedirect()).open(call,timeout=12) as response:
            raw=response.read(1048577)
            return json.loads(raw) if raw else {}
    except HTTPError as exc:
        raise HTTPException(502,f"GitHub returned HTTP {exc.code}. Check repository access and the run before retrying.") from None
    except (OSError,ValueError):
        raise HTTPException(502,"GitHub status is uncertain. Check the repository before retrying.") from None


def require_pr(repo, number):
    item=github(repo,"/pulls/"+number)
    if (item["state"]!="open" or item["base"]["ref"]!="main" or item["head"]["repo"]["full_name"].lower()!=repo.lower()
            or not re.fullmatch(r"[a-f0-9]{40}",item["head"]["sha"])):
        raise HTTPException(409,"Select an open same-repository change targeting main.")
    return item


def run(request, project, line):
    require_studio(request)
    targets=projects()
    if project not in targets:
        raise HTTPException(422,"Unknown project.")
    repo=targets[project]
    if line in ("help","?"):
        return HELP
    if line=="projects":
        return "\n".join(f"{k}  {v}" for k,v in targets.items())
    try:
        args=shlex.split(line)
    except ValueError:
        raise HTTPException(422,"Unclosed quote in command.")
    if args[:1]==["render"]:
        from app.services import jesus_render
        return jesus_render.run(request,project,repo,args)
    if args[:2] in (["git","status"],["git","pull"],["git","add"],["git","restore"],["git","commit"],
                    ["git","push"],["git","ls"]) or args==["git","diff","--staged"]:
        from app.services import jesus_git
        return jesus_git.run(request,project,repo,args)
    if args==["git","log"]:
        commits=github(repo,"/commits?sha=main&per_page=8")
        return "\n".join(c["sha"][:10]+"  "+c["commit"]["message"].splitlines()[0][:150] for c in commits) or "No commits."
    if args==["gh","pr","list"]:
        pulls=github(repo,"/pulls?state=open&per_page=15")
        return "\n".join(f"#{p['number']}  {p['title'][:150]}  {p['html_url']}" for p in pulls) or "No open pull requests."
    if args==["builds"]:
        runs=github(repo,"/actions/workflows/jesus-review.yml/runs?branch=main&event=workflow_dispatch&per_page=10")["workflow_runs"]
        if not runs:
            return "No Codex builds have run for this project."
        blocks=[]
        for build in runs:
            summary=f"{build['display_title']} · {build.get('conclusion') or build['status']}\n{build['html_url']}"
            prefix="atlas" if build.get("display_title","").startswith("Atlas ") else "jesus"
            branch=f"{prefix}/review-{build['id']}-{build.get('run_attempt',1)}"
            # GitHub search link includes closed and merged PRs as well as open ones.
            blocks.append(summary+f"\nhttps://github.com/{repo}/pulls?q=is%3Apr+head%3A{branch}")
        return "\n\n".join(blocks)
    workflow="/actions/workflows/jesus-test.yml"
    if args==["gh","run","list"]:
        runs=github(repo,workflow+"/runs?branch=main&event=workflow_dispatch&per_page=10")["workflow_runs"]
        return "\n".join(f"{r['display_title']}  {r['conclusion'] or r['status']}\n{r['html_url']}" for r in runs) or "No test runs."
    if len(args)==3 and args[:2]==["git","diff"] and args[2].isdigit():
        require_pr(repo,args[2])
        files=github(repo,f"/pulls/{args[2]}/files?per_page=10")
        return "\n".join(f"{f['filename']} (+{f['additions']} −{f['deletions']})\n"+str(f.get("patch") or "See GitHub for this file.")[:2200] for f in files)[:14000]+f"\nhttps://github.com/{repo}/pull/{args[2]}/files"
    if len(args)==4 and args[:3]==["gh","pr","view"] and args[-1].isdigit():
        item=require_pr(repo,args[-1])
        return f"{item['title']}\n{item['html_url']}/files\n{item['changed_files']} files · +{item['additions']} −{item['deletions']}\nRevision {item['head']['sha']}\n"+("Draft" if item["draft"] else "Ready for review")
    if len(args)==2 and args[0]=="pytest" and args[1].isdigit():
        item=require_pr(repo,args[1])
        sha=item["head"]["sha"]
        github(repo,workflow+"/dispatches",method="POST",payload={"ref":"main","inputs":{"sha":sha}})
        return f"Requested isolated tests for {sha}. Use gh run list for results."
    if len(args)==3 and args[0]=="release" and args[1].isdigit() and re.fullmatch(r"[a-f0-9]{40}",args[2]):
        item=require_pr(repo,args[1])
        sha=args[2]
        if (item["head"]["sha"]!=sha or not re.fullmatch(r"(?:atlas|jesus)/(?:review-\d+-\d+|workspace-[a-f0-9]{32})",item["head"]["ref"])
                or item["draft"] or item.get("mergeable_state")!="clean"):
            raise HTTPException(409,"Review the current Atlas PR and mark it ready in GitHub. GitHub must report that it can merge cleanly.")
        runs=github(repo,workflow+"/runs?branch=main&event=workflow_dispatch&per_page=100")["workflow_runs"]
        latest=next((r for r in runs if r["display_title"] in [brand+" tests "+sha for brand in ("Atlas","Jesus")]),None)
        if not latest or latest.get("conclusion")!="success":
            raise HTTPException(409,"Run pytest for this revision and wait for a passing result.")
        result=github(repo,f"/pulls/{args[1]}/merge",method="PUT",payload={"sha":sha},release=True)
        if not result.get("merged"):
            raise HTTPException(409,"GitHub did not confirm the merge.")
        return f"GitHub confirmed merge {result['sha']}. Check Render for deployment status."
    raise HTTPException(422,"Unknown command. Type help for the available commands.")
