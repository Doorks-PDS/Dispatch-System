"""Count distinct, provider-accepted estimates against the scopes the office selected."""
import json
from pathlib import Path
import re


def plan_path(request, job_id):
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", str(job_id or "")):
        return None
    return Path(request.app.state.data_dir) / "estimate_tabs" / (job_id+".json")


def progress(request, job_id, plan=None, deliveries=None):
    if plan is None:
        path=plan_path(request, job_id)
        plan=json.loads(path.read_text()) if path and path.is_file() else {}
    rows=plan.get("rows", [])
    slots={row["id"]:row["id"] for row in rows}
    reviews={row.get("review_id") or row["id"]:row["id"] for row in rows if row.get("moses_review")}
    slots.update(reviews)
    active=[row["id"] for row in rows if row.get("included", True)]
    tracked=bool(plan.get("tracked") or len(rows)>1)
    issued={}
    if rows:
        store=request.app.state.documents_store
        records=store.list_indexed_documents() if hasattr(store,"list_indexed_documents") else store.list_documents()
        issued={slots[d["save_key"]]:d["number"] for d in records
                if d.get("job_id")==job_id and d.get("type")=="estimate" and d.get("save_key") in slots}
    if reviews:
        from app.routers.moses_drafts import _file, _read
        for review in _read(_file(request)):
            if review.get("id") in reviews and review.get("job_id")==job_id and review.get("linked_estimate_number"):
                issued[reviews[review["id"]]]=review["linked_estimate_number"]
    if issued and deliveries is None:
        from app.services.moses_pds_document_email import _file, _load
        deliveries=_load(_file(request))
    accepted={row["snapshot"]["number"] for row in deliveries or []
              if row.get("state")=="sent" and row.get("snapshot",{}).get("kind")=="estimate"
              and row["snapshot"].get("job_id")==job_id and row["snapshot"].get("number")}
    sent={key:number for key,number in issued.items() if number in accepted}
    saved_numbers = {issued[key] for key in active if key in issued}
    sent_numbers = saved_numbers & accepted
    return dict(tracked=tracked, required=len(active), saved=len(saved_numbers),
                sent=len(sent_numbers), sent_by_id=sent, issued=issued)


def pending(request, job_id):
    state=progress(request,job_id)
    return state["tracked"] and state["sent"]<state["required"]


def register_reviews(request,job_id,reviews):
    """Carry explicitly separated Moses scopes into the job's estimate count."""
    if len(reviews)<2:
        return
    from app.services.file_transaction import atomic_write_text,file_transaction
    path=plan_path(request,job_id)
    with file_transaction(path):
        plan=json.loads(path.read_text()) if path.exists() else {"revision":0,"rows":[]}
        rows=plan["rows"]
        existing={row.get("review_id") or row["id"] for row in rows if row.get("moses_review")}
        office_plan=any(not row.get("moses_review") for row in rows) and (plan.get("tracked") or len(rows)>1)
        if all(review["id"] in existing for review in reviews):
            return
        issued=progress(request,job_id,plan)["issued"] if any(not r.get("moses_review") for r in rows) else {}
        changed=False
        for review in reviews:
            if review["id"] in existing:
                continue
            source=review.get("source_form_id","")
            title=review.get("scope_title","")
            options=[r for r in rows if not r.get("moses_review") and not r.get("editor") and r["id"] not in issued
                     and r.get("included",True) and (not r.get("form_id") or r["form_id"]==source)]
            match=next((r for r in options if not r.get("text","").strip() or
                        r["text"].strip().casefold() in {title.casefold(), str(review.get("scope","")).strip().casefold()}),None)
            if match is None:
                if len(rows)>=50:
                    from fastapi import HTTPException
                    raise HTTPException(409,"Review the existing 50 estimate slots before adding a scope.")
                match={"id":review["id"],"included":not office_plan}
                rows.append(match)
            match.update(moses_review=True,review_id=review["id"],form_id=source,text=match.get("text") or title)
            changed=True
        if changed:
            plan.update(tracked=True,revision=plan["revision"]+1)
            atomic_write_text(path,json.dumps(plan))
