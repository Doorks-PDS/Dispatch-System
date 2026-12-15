"""Restore only unchanged appointments from an approved weekly schedule."""
import hashlib
import json
from app.services import pds_job_log as job_log
from fastapi import HTTPException

AUDIT={"status_history","week_planner_history","updated_at","last_modified_by","last_modified_by_name"}
def signature(job):
    return hashlib.sha256(json.dumps({k:v for k,v in job.items() if k!="week_planner_history"},sort_keys=True).encode()).hexdigest()


def remember(before,job,row):
    changed={k for k in before.keys()|job.keys() if k not in AUDIT and before.get(k)!=job.get(k)}
    return dict(job=job["id"],label=row["label"],day=row["day"],expected=signature(job),
                restore={k:before[k] for k in changed if k in before},remove=[k for k in changed if k not in before])


def batches(data):
    return [{k:v for k,v in entry.items() if k!="visits"}|{"visits":[{k:v[k] for k in ("job","label","day")} for v in entry["visits"]]}
            for entry in reversed(data.get("approved_weeks",[]))]


def undo(store,data,ident,editor,today):
    from app.services.calendar_store import _now_iso,_touch_job
    entry=next((b for b in data.get("approved_weeks",[]) if b["id"]==ident),None)
    if not entry:
        raise HTTPException(404,"Schedule approval unavailable.")
    if entry.get("restored_at"):
        return {"restored":len(entry["visits"])}
    jobs={j["id"]:j for j in data["jobs"]}
    for v in entry["visits"]:
        job=jobs.get(v["job"])
        if not job or signature(job)!=v["expected"] or job.get("date","")<today.isoformat() or job.get("status")!="Scheduled":
            raise HTTPException(409,"A visit has changed or its date has passed. Review the current calendar.")
    for v in entry["visits"]:
        job=jobs[v["job"]]
        job.update(v["restore"])
        for key in v["remove"]:
            job.pop(key,None)
        store._append_status_history(job,"Scheduled",job["status"])
        _touch_job(job,editor)
        log=data.get("job_log",{})
        record=log.get(job_log.entry_key(log,job))
        if record and record.get("job_id")==job["id"]:
            record.update(job_log.live_snapshot(record,job))
    entry.update(restored_at=_now_iso(),restored_by=editor.get("last_modified_by_name",""))
    store._save(data)
    return {"restored":len(entry["visits"])}
