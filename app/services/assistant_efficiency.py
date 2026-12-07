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
        bucket["recoveries"]=bucket.get("recoveries",0)+int(bool(result.get("dialogue_recovery")))
        topic=result.get("recovery_topic")
        if topic in {"ticket","project","details"} and result.get("dialogue_recovery"):
            topics=bucket.setdefault("recovery_topics",{})
            topics[topic]=topics.get(topic,0)+1
        if result.get("tool_loop"):
            bucket["tool_loops"]=bucket.get("tool_loops",0)+1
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
    repairs=sum(row.get("recoveries",0) for row in recent)
    if repairs>=2:
        topics={name:sum(row.get("recovery_topics",{}).get(name,0) for row in recent)
                for name in ("ticket","project","details")}
        detail=max(topics,key=topics.get)
        examples={"ticket":("identifying the visit","Replay a spoken job number followed by a corrected site address. Check the ticket on the resulting form."),
                  "project":("choosing a project","Interrupt a build handoff and then name the repository. Check the complete original brief reaches that project."),
                  "details":("collecting a missing field","Interrupt a form, then correct one detail. Check that the other confirmed fields survive.")}
        label,test=examples[detail]
        evidence=f"{repairs} turns needed a different question in the last seven days."
        if topics[detail]:
            evidence+=f" {topics[detail]} involved {label}."
        results.append(dict(title="Repeated clarification",workspace=workspace.upper(),count=repairs,evidence=evidence,
            proposal=(test if topics[detail] else "Replay an ambiguous request on both versions.")+
                     " Compare turns to completion and the final saved record."))
    tool_loops=sum(row.get("tool_loops",0) for row in recent)
    if tool_loops>=2:
        results.append(dict(title="Repeated tool lookup",workspace=workspace.upper(),count=tool_loops,
            evidence=f"{tool_loops} turns stopped after identical lookup results.",
            proposal="Replay the failing lookup. Compare switching bins, searching a reviewed public source, and asking for one distinguishing detail. Verify the final answer and count tool calls."))
    return results
