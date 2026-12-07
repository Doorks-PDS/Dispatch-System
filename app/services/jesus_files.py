"""Private project drafts. File names are keys and never become host paths."""
import hashlib
import json
import re
from pathlib import Path

from fastapi import HTTPException

from app.services.file_transaction import atomic_write_text, file_transaction
from app.services.jesus_studio import projects


MAX_FILE_BYTES = 4 * 1024 * 1024
CHAT_FILE_BYTES = 24000


def available(request):
    from app.services.jesus_threads import root
    from app.services.assistant_teaching import owner, REPO
    root(request)
    can_review = owner(request)
    return {"projects": projects() if can_review else {"doorks": REPO}, "can_review": can_review}


def project_store(request, project):
    repo = available(request)["projects"].get(project)
    if not repo:
        raise HTTPException(404, "Project unavailable.")
    identity = request.state.auth_user["id"] + "/" + repo.casefold()
    key = hashlib.sha256(identity.encode()).hexdigest()
    return Path(request.app.state.data_dir) / "jesus_projects" / (key + ".json")


def valid_name(name):
    if len(name) > 200 or not all(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_. -]{0,79}", part)
                                  for part in name.split("/")):
        raise HTTPException(422, "Use a relative project file name, such as src/calendar.js.")


def load(path):
    return json.loads(path.read_text()) if path.exists() else {}


def files(request, project, name=None):
    path = project_store(request, project)
    stored = load(path)
    if name is None:
        return {"files": sorted(stored)}
    valid_name(name)
    if name not in stored:
        raise HTTPException(404, "File unavailable.")
    return stored[name]


def save(request, project, name, content, previous):
    path = project_store(request, project)
    valid_name(name)
    if len(content.encode()) > MAX_FILE_BYTES:
        raise HTTPException(422, "Project files must be text up to 4 MiB.")
    with file_transaction(path):
        stored = load(path)
        if stored.get(name, {}).get("revision", "") != previous:
            raise HTTPException(409, "A newer copy exists. Reopen it before saving.")
        if name not in stored and len(stored) >= 200:
            raise HTTPException(409, "This project has reached 200 draft files.")
        revision = hashlib.sha256(content.encode()).hexdigest()
        stored[name] = dict(content=content, revision=revision)
        atomic_write_text(path, json.dumps(stored))
    return {"revision": revision}

def excerpt(request, project, name, offset=0):
    item = files(request,project,name)
    text = item["content"]
    if not 0 <= offset <= len(text):
        raise HTTPException(422,"Choose a character offset within the file.")
    end = min(len(text),offset+CHAT_FILE_BYTES)
    return dict(content=text[offset:end],revision=item["revision"],offset=offset,
                next_offset=end if end<len(text) else None,total_characters=len(text))


def replace_fragment(request, project, name, revision, old, new):
    row = files(request,project,name)
    if row["revision"]!=revision:
        raise HTTPException(409,"The file changed. Read the current revision before editing.")
    if not old or row["content"].count(old)!=1:
        raise HTTPException(409,"Choose a unique excerpt from the current revision.")
    return save(request,project,name,row["content"].replace(old,new,1),revision)
