"""Persistent owner research indexed by project, repeated evidence and related topics."""
import hashlib
import json
import re
from pathlib import Path

from fastapi import HTTPException

from app.services.assistant_teaching import handle
from app.services.file_transaction import atomic_write_text,file_transaction
from app.services.jesus_studio import projects, require_studio

STOP={"which","there","about","after","should","would","could","their","these","those","before",
      "please","again","jesus","using","with","that","when","from","this","have","into","then"}


def location(request,project):
    require_studio(request)
    repo=projects().get(project)
    if not repo:
        raise HTTPException(422,"Choose a configured project.")
    identity=request.state.auth_user["id"]+"/"+repo.lower()
    return Path(request.app.state.data_dir)/"jesus_research"/(hashlib.sha256(identity.encode()).hexdigest()+".json")


def read(path):
    return json.loads(path.read_text()) if path.exists() else {}


def terms(text):
    return set(re.findall(r"[a-z]{4,}",text.lower()))-STOP


def pin(request,project,observation,source,test):
    path=location(request,project)
    values=[v.strip() for v in (observation,source,test)]
    if any(not v or len(v)>550 for v in values):
        raise HTTPException(422,"Supply a short observation, source or fixture, and a way to test it.")
    key=hashlib.sha256(" ".join(values[0].casefold().split()).encode()).hexdigest()[:12]
    with file_transaction(path):
        data=read(path)
        row=data.setdefault(key,{"observation":values[0],"evidence":[]})
        pair={"source":values[1],"test":values[2]}
        if pair not in row["evidence"]:row["evidence"].append(pair)
        atomic_write_text(path,json.dumps(data))
    return f"Saved research pin {key} in {project}. "+summary(request,project,key)


def summary(request,project,query=""):
    data=read(location(request,project))
    if query in data:
        row=data[query]; topic=terms(row["observation"])
        related=[k for k,r in data.items() if k!=query and len(topic & terms(r["observation"]))>=2]
        from app.services.jesus_radar import assessment
        results="\n"+assessment(row["trials"]) if row.get("trials") else ""
        return row["observation"]+results+"\n"+"\n".join("Source: "+e["source"]+"\nTest: "+e["test"] for e in row["evidence"][-5:])+("\nRelated pins: "+", ".join(related[:5]) if related else "")
    relevant=sorted(data,key=lambda k:len(terms(query)&terms(data[k]["observation"])),reverse=True) if query else list(reversed(data))
    return "\n".join(k+" · "+data[k]["observation"] for k in relevant[:12] if not query or terms(query)&terms(data[k]["observation"])) or "No matching research pins."


def proposal(request,project,key):
    row=read(location(request,project)).get(key)
    if not row:
        raise HTTPException(404,"Pin unavailable in this project.")
    evidence=row["evidence"][-1]
    brief=f"Investigate research pin {key}. {row['observation']}\nSource: {evidence['source']}\nRegression test: {evidence['test']}"
    if row.get("trials"):
        from app.services.jesus_radar import assessment
        brief+="\nRecorded trial: "+assessment(row["trials"])
    if len(brief)>1200:
        raise HTTPException(422,"Summarize this evidence into a shorter build request.")
    return handle(request,"Propose code change: "+brief,project=project)
