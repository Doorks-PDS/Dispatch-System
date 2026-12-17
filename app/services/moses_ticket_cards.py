"""Allowlisted ticket fields for the PDS chat UI; no ticket writes or navigation."""
from app.services.pds_visit_slot import open_work_bucket

BUCKETS = {"parts_on_order":"Parts on Order", "sales_lead":"Sales lead", "dispatch":"Dispatch", "task":"Task"}


def job_card(job, visit, names):
    bucket = open_work_bucket(job) if visit["id"]=="primary" else ""
    card = {k:str(job.get(k) or "") for k in ("id","customer","job_number","address","status")}
    card.update({k:str(job[k]) for k in ("contact","phone","cell_phone") if job.get(k)})
    card.update(visit_id=visit["id"], source="Open Work" if bucket else "Scheduled",
                status=BUCKETS.get(bucket) or card["status"],
                date="" if bucket else visit["date"], crew=[] if bucket else [names.get(i,i) for i in visit["employee_ids"]],
                visit_label="" if bucket else " · ".join(filter(None,[("Stop "+visit["order"]) if visit["order"] else "",visit["time"]])),
                description=str(job.get("description") or job.get("job_notes") or "")[:300])
    forms=[f for f in job.get("completion_forms") or [] if isinstance(f,dict)]
    if forms:
        form=max(reversed(forms),key=lambda f:str(f.get("date") or f.get("created_at") or ""))
        card["last_completion"]=" · ".join(filter(None,[str(form.get("date") or form.get("created_at") or "")[:10],
                                     str(form.get("work_performed") or form.get("tech_notes") or "")[:180]]))
    return card


def queue_card(row):
    return dict(id=row["id"],kind=row["kind"],customer=row["title"],job_number=row["number"],address=row["address"],
                source="Open Work",status=BUCKETS.get(row.get("bucket")) or row.get("status"),
                description=row.get("description",""),
                **{k:row[k] for k in ("contact","phone","cell_phone") if row.get(k)})


def present(task, prompt, cards):
    task["ticket_view"]={"prompt":prompt,"cards":cards}
