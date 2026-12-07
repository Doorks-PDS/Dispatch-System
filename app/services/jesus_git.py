"""A persistent, sparse Git workspace sharing the existing Atlas project editor."""
from app.services.atlas_settings import setting
import base64
import hashlib
import json
import os
import subprocess
from uuid import uuid4
from urllib.parse import urlencode

from fastapi import HTTPException

from app.services import jesus_files
from app.services.file_transaction import atomic_write_text, file_transaction


def remote_url(repo):
    return "https://github.com/"+repo+".git"


def git_env(push=False):
    env = {"PATH":os.environ.get("PATH","/usr/bin:/bin"),"LANG":"C.UTF-8",
           "GIT_TERMINAL_PROMPT":"0","GIT_CONFIG_NOSYSTEM":"1","GIT_CONFIG_GLOBAL":"/dev/null",
           "GIT_ALLOW_PROTOCOL":"https","GIT_CONFIG_COUNT":"1","GIT_CONFIG_KEY_0":"http.followRedirects",
           "GIT_CONFIG_VALUE_0":"false","GIT_AUTHOR_NAME":"Atlas Studio","GIT_AUTHOR_EMAIL":"atlas-studio@users.noreply.github.com",
           "GIT_COMMITTER_NAME":"Atlas Studio","GIT_COMMITTER_EMAIL":"atlas-studio@users.noreply.github.com"}
    token = setting("ATLAS_GITHUB_RELEASE_TOKEN" if push else "ATLAS_GITHUB_ACTIONS_TOKEN")
    if token:
        basic=base64.b64encode(("x-access-token:"+token).encode()).decode()
        env.update(GIT_CONFIG_COUNT="2",GIT_CONFIG_KEY_1="http.https://github.com/.extraHeader",
                   GIT_CONFIG_VALUE_1="Authorization: Basic "+basic)
    return env


def git(folder, *args, data=None, push=False):
    try:
        result=subprocess.run(["git","-c","core.hooksPath=/dev/null","-c","commit.gpgSign=false",*args],
                              cwd=folder,env=git_env(push),input=data,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=50)
    except (OSError,subprocess.TimeoutExpired):
        raise HTTPException(503,"Git is unavailable or timed out. Check git status before retrying.") from None
    if result.returncode:
        # Network errors can contain provider output. Credentials stay out of terminal history.
        if args[0] in {"fetch","push"}:
            raise HTTPException(409,"Git did not confirm the "+args[0]+". Check repository access and the remote branch, then retry.")
        raise HTTPException(409,"Git could not complete "+args[0]+". Check the path, staged changes and repository state.")
    return result.stdout


def head(folder):
    return git(folder,"rev-parse","HEAD").decode().strip()


def fetch_main(folder):
    git(folder,"fetch","--filter=blob:none","--no-tags","--depth=1","origin","+refs/heads/main:refs/remotes/origin/main")
    return git(folder,"rev-parse","refs/remotes/origin/main").decode().strip()


def start_branch(folder, base):
    branch="atlas/workspace-"+uuid4().hex
    git(folder,"update-ref","refs/heads/"+branch,base)
    git(folder,"symbolic-ref","HEAD","refs/heads/"+branch)
    git(folder,"read-tree",base)
    return {"branch":branch,"base":base,"known":{}}


def file_entry(folder,name):
    row=git(folder,"ls-tree","-z","HEAD","--",name)
    if not row:
        return ""
    info,actual=row.rstrip(b"\0").split(b"\t",1)
    mode,kind,sha=info.decode().split()
    if actual.decode()!=name or kind!="blob" or mode not in {"100644","100755"}:
        raise HTTPException(422,"Choose a regular project file.")
    return sha


def staged(folder):
    return git(folder,"diff","--cached","--name-only","-z","HEAD").decode().split("\0")[:-1]


def blob_hash(content):
    raw=content.encode()
    return hashlib.sha1(b"blob "+str(len(raw)).encode()+b"\0"+raw).hexdigest()


def remote_pr(repo,branch):
    from app.services.jesus_terminal import github
    params=urlencode(dict(state="all",base="main",head=repo.split("/")[0]+":"+branch))
    pulls=github(repo,"/pulls?"+params)
    return next((pr for pr in pulls if pr["head"]["ref"]==branch and
                 (pr["head"].get("repo") or {}).get("full_name","").casefold()==repo.casefold()),None)


def run(request,project,repo,args):
    from app.services.jesus_terminal import github
    path=jesus_files.project_store(request,project)
    folder=path.with_suffix(".git")
    ledger=folder/"studio.json"
    # The editor uses the same per-project transaction while saving.
    with file_transaction(path):
        folder.mkdir(mode=0o700,parents=True,exist_ok=True)
        if not ledger.exists():
            if args==["git","status"]:
                return repo+" · workspace ready\nUse git pull to connect main.\n"+"\n".join(jesus_files.load(path))
            if args[:2] not in (["git","pull"],["git","add"]):
                raise HTTPException(409,"Use git pull to connect this workspace first.")
            if not (folder/"HEAD").exists():
                git(folder,"init","--bare","-q")
            git(folder,"config","remote.origin.url",remote_url(repo))
            git(folder,"config","remote.origin.promisor","true")
            git(folder,"config","remote.origin.partialclonefilter","blob:none")
            state=start_branch(folder,fetch_main(folder))
            atomic_write_text(ledger,json.dumps(state))
        state=json.loads(ledger.read_text())
        branch=state["branch"]
        version=head(folder)
        drafts=jesus_files.load(path)
        if args==["git","status"]:
            paths=staged(folder)
            lines=[repo+" · "+branch,"Current commit "+version]
            if state.get("pr"):lines.append(state["pr"])
            lines.extend("Staged · "+name for name in paths)
            entries={}
            for record in git(folder,"ls-files","--stage","-z").decode().split("\0"):
                if record:
                    info,name=record.split("\t",1)
                    entries[name]=info.split()[1]
            for name,file in drafts.items():
                if entries.get(name)!=blob_hash(file["content"]):
                    lines.append(("Modified" if name in entries else "New")+" · "+name)
            return "\n".join(lines)
        if args==["git","pull"]:
            new=fetch_main(folder)
            if new==state["base"]:return f"{repo} main · {new}"
            pr=remote_pr(repo,branch) if state.get("pr") else None
            merged_here=pr and pr.get("merged_at") and pr["head"]["sha"]==version
            if staged(folder) or (version!=state["base"] and not merged_here):
                raise HTTPException(409,"Main changed. Finish the current review before starting the next branch.")
            updated=start_branch(folder,new)
            updated["known"]=state["known"]
            atomic_write_text(ledger,json.dumps(updated))
            return f"Synced {repo} main · {new}"
        if args[:2]==["git","ls"] and len(args)<=3:
            if len(args)==3:jesus_files.valid_name(args[2])
            tree="HEAD:"+args[2] if len(args)==3 else "HEAD"
            return git(folder,"ls-tree","--name-only",tree).decode()[:14000] or "Empty directory."
        if args[:2]==["git","pull"] and len(args)==3:
            name=args[2];jesus_files.valid_name(name)
            blob=file_entry(folder,name)
            if not blob:raise HTTPException(404,"File unavailable at the workspace commit.")
            if int(git(folder,"cat-file","-s",blob))>jesus_files.MAX_FILE_BYTES:raise HTTPException(422,"The project editor supports text files up to 4 MiB.")
            try:content=git(folder,"cat-file","blob",blob).decode()
            except UnicodeDecodeError:raise HTTPException(422,"The project editor accepts text files.") from None
            existing=drafts.get(name,{})
            if existing and blob_hash(existing["content"]) not in {blob,state["known"].get(name)}:
                raise HTTPException(409,"This file has local edits. Save them under another name or commit them before importing.")
            jesus_files.save(request,project,name,content,existing.get("revision",""))
            state["known"][name]=blob
            atomic_write_text(ledger,json.dumps(state))
            return "Opened "+name+" in Project files at "+version[:12]+"."
        if args[:2]==["git","add"] and len(args)>=3:
            names=list(drafts) if args[2:]==["."] else list(dict.fromkeys(args[2:]))
            if not names:raise HTTPException(422,"Save a project file before staging.")
            entries=[]
            for name in names:
                jesus_files.valid_name(name)
                if name not in drafts:raise HTTPException(404,"Project file unavailable: "+name)
                base=file_entry(folder,name)
                content=drafts[name]["content"]
                if base and base not in {state["known"].get(name),blob_hash(content)}:
                    raise HTTPException(409,"Review the current repository copy of "+name+" before staging your edits.")
                blob=git(folder,"hash-object","-w","--stdin",data=content.encode()).decode().strip()
                mode=git(folder,"ls-tree","HEAD","--",name)[:6] if base else b"100644"
                entries.append(mode+b" "+blob.encode()+b"\t"+name.encode()+b"\0")
            git(folder,"update-index","-z","--index-info",data=b"".join(entries))
            return "Staged "+", ".join(names)+"."
        if args[:3]==["git","restore","--staged"] and len(args)==4:
            jesus_files.valid_name(args[3])
            entry=git(folder,"ls-tree","-z","HEAD","--",args[3])
            if not entry:
                entry=b"0 "+b"0"*40+b"\t"+args[3].encode()+b"\0"
            git(folder,"update-index","-z","--index-info",data=entry)
            return "Unstaged "+args[3]+"."
        if args==["git","diff","--staged"]:
            return git(folder,"diff","--cached","--no-ext-diff","HEAD").decode(errors="replace")[:16000] or "No staged changes."
        if args[:3]==["git","commit","-m"] and len(args)==4 and args[3].strip():
            paths=staged(folder)
            if not paths:return "No staged changes. Current commit "+version
            tree=git(folder,"write-tree").decode().strip()
            sha=git(folder,"commit-tree",tree,"-p",version,"-m",args[3]).decode().strip()
            git(folder,"update-ref","HEAD",sha,version)
            for name in paths:state["known"][name]=file_entry(folder,name)
            atomic_write_text(ledger,json.dumps(state))
            return "Committed "+sha+"\n"+"\n".join(paths)
        if args==["git","push"]:
            if version==state["base"]:return "No local commits to push."
            pr=remote_pr(repo,branch)
            if pr and pr["state"]!="open":raise HTTPException(409,"This review is closed. Use git pull after a merge.")
            git(folder,"push","origin","HEAD:refs/heads/"+branch,push=True)
            if not pr:
                pr=github(repo,"/pulls",method="POST",release=True,payload=dict(title=git(folder,"log","-1","--format=%s").decode().strip()[:180],
                          head=branch,base="main",body="Changes committed in the Atlas project workspace."))
            state["pr"]=pr["html_url"]
            atomic_write_text(ledger,json.dumps(state))
            return f"Pushed {version} to {repo} · {branch}\n{pr['html_url']}\nTest this revision with pytest {pr['number']}."
        raise HTTPException(422,"Use git status, pull [path], ls [directory], add <path>, diff --staged, commit -m \"message\", or push.")
