"""Seven-day assistant turn measurements for the owner's improvement bin."""
import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from app.services.file_transaction import atomic_write_text,file_transaction


def record(request,payload,result,seconds):
    workspace=request.session.get("active_platform")
    directory=getattr(getattr(getattr(request,"app",None),"state",None),"data_dir",None)
    if workspace not in {"pds","sdc"} or not directory:
        return
    turn=payload.saved_turn or getattr(payload.task_context,"turn","")
    if not turn:
        return
    today=datetime.now(timezone.utc).date()
    path=Path(directory)/"assistant_teaching"/("timings-"+workspace+".json")
    digest=hashlib.sha256((str(request.state.auth_user.get("id"))+"/"+turn).encode()).hexdigest()
    with file_transaction(path):
        data=json.loads(path.read_text()) if path.exists() else {}
        data={k:v for k,v in data.items() if k>=(today-timedelta(days=6)).isoformat()}
        bucket=data.setdefault(today.isoformat(),{"turns":0,"slow":0,"questions":0,"recent":[]})
        if digest in bucket["recent"]:
            return
        bucket["turns"]+=1
        bucket["slow"]+=int(seconds>=10)
        bucket["questions"]+=int(bool(result.get("clarification")))
        bucket["recent"]=(bucket["recent"]+[digest])[-1024:]
        atomic_write_text(path,json.dumps(data))


def findings(directory,workspace):
    path=Path(directory)/"assistant_teaching"/("timings-"+workspace+".json")
    if not path.exists():
        return []
    cutoff=(datetime.now(timezone.utc).date()-timedelta(days=6)).isoformat()
    recent=[row for day,row in json.loads(path.read_text()).items() if day>=cutoff]
    total=sum(row["turns"] for row in recent)
    results=[]
    for key,title,fix in [("slow","Slow chat replies","Time the verification, lookup and model stages in a representative chat. Preserve the same verified answer while shortening its slowest stage."),
                          ("questions","Clarification frequency","Review representative ambiguous requests. Preserve deliberate confirmation and test whether the selected job or form already supplies the missing context.")]:
        count=sum(row[key] for row in recent)
        if count>=3 and 4*count>=total:
            observation="took at least 10 seconds" if key=="slow" else "opened a clarification card"
            results.append(dict(title=title,workspace=workspace.upper(),count=count,proposal=fix,
                                evidence=f"{count} of {total} measured turns {observation} over the last 7 days."))
    return results
