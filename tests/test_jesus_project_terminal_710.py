"""Use a real Git server on disk. Provider calls outside Git use fixture responses."""
from concurrent.futures import ThreadPoolExecutor
import subprocess

import pytest
from fastapi import HTTPException
from app.services import jesus_files, jesus_git, jesus_render, jesus_terminal
from test_jesus_studio_697 import req


@pytest.fixture
def project(req,monkeypatch,tmp_path):
    upstream=tmp_path/"origin.git"
    seed=tmp_path/"seed"
    def git(*args,cwd=None):
        return subprocess.run(["git",*args],cwd=cwd,check=True,capture_output=True,text=True).stdout.strip()
    git("init","--bare","-b","main",str(upstream))
    git("init","-b","main",str(seed))
    git("config","user.name","Tester",cwd=seed)
    git("config","user.email","test@example.org",cwd=seed)
    (seed/"app.py").write_text("print('original')\n")
    (seed/"other.py").write_text("unchanged\n")
    git("add",".",cwd=seed);git("commit","-m","Base",cwd=seed)
    git("push",str(upstream),"main",cwd=seed)
    monkeypatch.setenv("JESUS_CLIENT_REPOSITORIES",'{"shop":"Example/Store"}')
    monkeypatch.setattr(jesus_git,"remote_url",lambda repo:upstream.as_uri())
    real_env=jesus_git.git_env
    monkeypatch.setattr(jesus_git,"git_env",lambda push=False:dict(real_env(push),GIT_ALLOW_PROTOCOL="file"))
    pulls=[]
    def github(repo,path,**options):
        assert repo=="Example/Store"
        if options.get("method")=="POST":
            payload=options["payload"]
            pulls.append(dict(html_url="https://github.com/Example/Store/pull/1",number=1,state="open",
                              head=dict(ref=payload["head"],repo={"full_name":repo})))
            return pulls[-1]
        assert path.startswith("/pulls?")
        return pulls
    monkeypatch.setattr(jesus_terminal,"github",github)
    return lambda cmd:jesus_terminal.run(req,"shop",cmd),upstream,git,pulls


def test_pull_edit_stage_commit_push_and_update_pr(req,project):
    command,upstream,git,pulls=project
    base=git("rev-parse","main",cwd=upstream)
    assert "workspace ready" in command("git status")
    assert base in command("git pull")
    assert "app.py" in command("git ls")
    assert "Opened app.py" in command("git pull app.py")
    file=jesus_files.files(req,"shop","app.py")
    jesus_files.save(req,"shop","app.py","edited\n",file["revision"])
    command("git add app.py")
    assert "+edited" in command("git diff --staged")
    command("git restore --staged app.py")
    assert command("git diff --staged")=="No staged changes."
    command("git add .")
    file=jesus_files.files(req,"shop","app.py")
    jesus_files.save(req,"shop","app.py","second edit\n",file["revision"])
    sha=command('git commit -m "Edit the operator"').split()[1]
    assert len(sha)==40 and "Modified · app.py" in command("git status")
    # Instantiate the next command from stored data. The open review is reused on concurrent requests.
    with ThreadPoolExecutor(2) as pool:
        results=list(pool.map(command,["git push","git push"]))
    assert all(sha in r for r in results) and len(pulls)==1
    branch=pulls[0]["head"]["ref"]
    assert git("show",branch+":app.py",cwd=upstream)=="edited"
    assert git("show",branch+":other.py",cwd=upstream)=="unchanged"
    assert git("rev-parse","main",cwd=upstream)==base
    command("git add app.py");new=command('git commit -m "Second edit"').split()[1]
    assert new in command("git push") and git("rev-parse",branch,cwd=upstream)==new and len(pulls)==1
    git("update-ref","refs/heads/main",new,cwd=upstream)
    pulls[0].update(merged_at="today",state="closed");pulls[0]["head"]["sha"]=new
    assert new in command("git pull")
    assert branch not in command("git status")


def test_editor_conflicts_remain_intact_and_no_shell(req,project):
    command,upstream,git,pulls=project
    jesus_files.save(req,"shop","app.py","private draft","")
    with pytest.raises(HTTPException,match="current repository copy"):
        command("git add app.py")
    with pytest.raises(HTTPException,match="local edits"):
        command("git pull app.py")
    assert jesus_files.files(req,"shop","app.py")["content"]=="private draft"
    for bad in ["git push --force","git add ../missing","sh echo hello"]:
        with pytest.raises(HTTPException):
            command(bad)
    req.state.auth_role="tech"
    with pytest.raises(HTTPException) as denied:command("git status")
    assert denied.value.status_code==403 and not pulls


@pytest.fixture
def render(req,monkeypatch):
    monkeypatch.setenv("JESUS_CLIENT_REPOSITORIES",'{"shop":"Example/Store"}')
    monkeypatch.setenv("JESUS_CLIENT_RENDER_SERVICES",'{"shop":"srv-shop"}')
    monkeypatch.setenv("JESUS_RENDER_DEPLOY_TOKEN","fixture")
    sha="a"*40
    monkeypatch.setattr(jesus_terminal,"github",lambda repo,path:{"sha":sha})
    service=dict(id="srv-shop",repo="https://github.com/Example/Store",type="web_service",branch="main")
    deploys=[]
    def api(method,path,body=None):
        assert path.startswith("services/srv-shop")
        if method=="POST":
            assert body=={"commitId":sha}
            row=dict(id="dep-"+str(len(deploys)+1),status="build_in_progress",commit=dict(id=sha))
            deploys.insert(0,row)
            return row
        if path.endswith("srv-shop"):return service
        if "?limit=" in path:return [{"deploy":d} for d in deploys]
        return next(d for d in deploys if d["id"]==path.split("/")[-1])
    monkeypatch.setattr(jesus_render,"api",api)
    return lambda cmd:jesus_terminal.run(req,"shop",cmd),sha,service,deploys,api


def test_render_commit_binding_receipt_and_retry(render):
    cmd,sha,service,deploys,_=render
    assert sha in cmd("render deploy")
    with pytest.raises(HTTPException):cmd("render deploy "+"b"*40)
    service["repo"]="https://github.com/Other/Store"
    with pytest.raises(HTTPException):cmd("render deploy "+sha)
    service["repo"]="https://github.com/Example/Store"
    with ThreadPoolExecutor(2) as pool:
        receipts=list(pool.map(cmd,["render deploy "+sha]*2))
    assert all("dep-1" in s for s in receipts) and len(deploys)==1
    deploys[0]["status"]="build_failed"
    assert "render retry" in cmd("render deploy "+sha) and len(deploys)==1
    assert "dep-2" in cmd("render retry "+sha)
    deploys[0]["status"]="live"
    assert "live · dep-2" in cmd("render status")
    assert "live" in cmd("render deploy "+sha) and len(deploys)==2


def test_uncertain_render_submit_does_not_duplicate(render,monkeypatch):
    cmd,sha,_,deploys,api=render
    posts=[]
    def unavailable(method,path,**options):
        if method=="POST":
            posts.append(path)
            raise HTTPException(502,"No receipt")
        return api(method,path,**options)
    monkeypatch.setattr(jesus_render,"api",unavailable)
    with pytest.raises(HTTPException):cmd("render deploy "+sha)
    assert "unconfirmed" in cmd("render deploy "+sha) and len(posts)==1
    deploys.append(dict(id="dep-recovered",commit=dict(id=sha),status="live"))
    assert "live · dep-recovered" in cmd("render deploy "+sha) and len(posts)==1

def test_large_source_edits_preserve_unseen_text(req,project):
    command,upstream,git,_ = project
    content = "header\n" + "code line\n"*5000 + "change this line\n" + "tail\n"*2000
    rev = jesus_files.save(req,"shop","example.py",content,"")["revision"]
    first = jesus_files.excerpt(req,"shop","example.py")
    assert first["next_offset"] and "change this line" not in first["content"]
    start = content.index("change this line")
    assert jesus_files.excerpt(req,"shop","example.py",start)["content"].startswith("change this line")
    jesus_files.replace_fragment(req,"shop","example.py",rev,"change this line","corrected")
    with pytest.raises(HTTPException,match="changed"):
        jesus_files.replace_fragment(req,"shop","example.py",rev,"header","stale")
    command("git pull")
    command("git add example.py")
    sha = command('git commit -m "Scoped edit in large source"').split()[1]
    command("git push")
    assert git("show",sha+":example.py",cwd=upstream)==content.replace("change this line","corrected").strip()
