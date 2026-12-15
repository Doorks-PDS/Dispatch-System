"""Packing-slip inbox and reviewed delivery handoff to PDS receiving."""
import hashlib
import json
import os
import re
from pathlib import Path

from fastapi import HTTPException
from app.routers import pds_purchase_orders as po, pds_scheduling as staff
from app.services import moses_chat_files as files, moses_receiving_actions as actions
from app.services.doorks_po_lock import po_write_lock
from app.services.file_transaction import atomic_write_text, file_transaction
from app.services.job_history import editor_fields
from app.services.moses_pds_intake import PO, REF, QTY
from app.services.pds_conversation_tasks import ask, review


def inbox(request):
    return Path(request.app.state.data_dir)/"moses_receiving"/"pds"/"slip_inbox.json"


def rows(request):
    path=inbox(request)
    return json.loads(path.read_text()) if path.exists() else {}


def po_key(text):
    match=PO.fullmatch(text.strip())
    return str(int(match[1])) if match else text.strip().casefold()


def po_lines(order):
    raw=order.get("line_items")
    if not raw:
        return []
    try:
        lines=json.loads(raw) if isinstance(raw,str) else raw
        if not isinstance(lines,list) or any(not isinstance(v,dict) for v in lines):
            raise ValueError()
        return lines
    except (TypeError,ValueError):
        raise HTTPException(409,"Review the saved PO lines in Receiving.")


def checked_lines(request,order,d,events):
    lines=po_lines(order)
    slip=d.get("lines") or []
    if not lines:
        return {}
    if not slip and len(lines)==1:
        return {"0":d["qty"]}
    if not slip or abs(sum(r["shipped"] for r in slip)-d["qty"])>0.000001:
        raise HTTPException(409,"This slip needs a line-by-line check in Receiving.")
    received={}
    for entry in slip:
        identity=entry["part"].strip().casefold()
        hits=[str(i) for i,line in enumerate(lines) if identity and identity in
              {str(line.get(k) or "").strip().casefold() for k in ("sku","part_number","item","description")}]
        if len(hits)!=1:
            raise HTTPException(409,"A packing-slip item does not match one PO line. Review the original and the order in Receiving.")
        key=hits[0]
        received[key]=received.get(key,0)+entry["shipped"]
    prior=rows(request)
    totals=dict(received)
    for event in events:
        if event.get("po_id")!=order["id"]:
            continue
        if len(lines)==1:
            breakdown={"0":float(event["quantity"])}
        else:
            record=prior.get(str(event.get("notes") or "").removeprefix("Moses delivery "),{})
            breakdown=record.get("line_counts",{})
            if not breakdown or record.get("order_lines")!=lines:
                raise HTTPException(409,"Earlier receipts need a line-by-line check in Receiving.")
        for key,qty in breakdown.items():
            totals[key]=totals.get(key,0)+qty
    if any(qty>float(lines[int(k)]["quantity"])+0.000001 for k,qty in totals.items()):
        raise HTTPException(409,"The shipped quantity exceeds the balance on an individual PO line.")
    return received


def plan(request,d):
    orders=po._read(po._receive_context(request,"pds"),[])
    matching=[o for o in orders if po_key(str(o.get("po_number") or ""))==po_key(d["po"])]
    if len(matching)!=1:
        raise HTTPException(409,"I could not match one purchase order. Check its PO number.")
    order=matching[0]
    if str(order.get("status","")).casefold() in {"draft","archived","rejected","cancelled","canceled"}:
        raise HTTPException(409,"This order is not open for receiving. Review its status.")
    summary=actions.review(request,order["id"],d["qty"])
    printed_supplier=re.sub(r"[^a-z0-9]","",str(d.get("supplier") or "").lower())
    po_supplier=re.sub(r"[^a-z0-9]","",str(summary.get("supplier") or "").lower())
    if printed_supplier and po_supplier and printed_supplier!=po_supplier:
        raise HTTPException(409,"The supplier printed on the slip differs from the PO. Review the original in Receiving.")
    if summary["over_receipt"]:
        raise HTTPException(409,"That quantity exceeds the purchase order’s outstanding balance.")
    events=po._receive_events(request,"pds")
    breakdown=checked_lines(request,order,d,events)
    if any(e.get("po_id")==order["id"] and str(e.get("reference","")).casefold()==d["reference"].casefold() for e in events):
        raise HTTPException(409,"This slip was already recorded for this PO.")
    try:
        job=po._verified_order_job(request,order)
    except HTTPException:
        job=None
    ready=bool(job and job.get("status")=="Parts on Order" and summary["quantity_matches_outstanding"])
    if ready:
        for other in orders:
            if other.get("id")==order["id"] or str(other.get("status","")).casefold() in {"cancelled","canceled","rejected"}:
                continue
            num=str(other.get("work_order_number") or other.get("work_order") or "").strip()
            if other.get("job_id")!=job["id"] and (not num or num!=str(job.get("job_number") or "")):
                continue
            posted=sum(float(e["quantity"]) for e in events if e.get("po_id")==other.get("id"))
            try:
                complete=po._receive_qty(other)>0 and abs(posted-po._receive_qty(other))<0.000001
            except HTTPException:
                complete=False
            if not complete or str(other.get("status","")).casefold()!="received":
                ready=False
                break
    return {"order":order["id"],"po":order["po_number"],"supplier":summary["supplier"],
            "line_counts":breakdown,"order_lines":po_lines(order),"description":str(order.get("description") or "")[:200],
            "ordered":summary["ordered_quantity"],"remaining":summary["outstanding_quantity"],
            "job":job["id"] if job else "", "number":job.get("job_number","") if job else "",
            "ready":ready,"evidence":hashlib.sha256(json.dumps(order,sort_keys=True).encode()).hexdigest()}


def submit(request,t,d):
    path=inbox(request)
    if d.get("file"):
        _,dest=files.read(request,d["file"],t["thread"])
        (dest/"submitted").touch()
    with file_transaction(path):
        items=rows(request)
        key=t.get("inbox") or t["id"]
        duplicate=next((k for k,entry in items.items() if entry.get("state")=="awaiting review"
            and po_key(entry["fields"]["po"])==po_key(d["po"])
            and entry["fields"]["reference"].casefold()==d["reference"].casefold()
            and entry["fields"]==d),None)
        if duplicate:
            return duplicate
        if key not in items:
            items[key]={"fields":dict(d),"actor":str(request.state.auth_user.get("name") or request.state.auth_user["id"]),"state":"awaiting review"}
            atomic_write_text(path,json.dumps(items))
    return key


def post(request,t,d):
    path=inbox(request)
    key=t.get("inbox") or t["id"]
    with po_write_lock(request,"pds"),file_transaction(path):
        items=rows(request)
        item=items.get(key,{})
        if item.get("state")=="received":
            return item["answer"]
        old=t["plan"]
        # A process interruption after recording can be recovered without replaying the receipt.
        memo="Moses delivery "+key
        existing=next((e for e in po._receive_events(request,"pds") if e.get("notes")==memo and e.get("po_id")==old["order"]),None)
        if not existing:
            now=plan(request,d)
            if old!=now:
                raise HTTPException(409,"The order or linked job changed. Review the slip again.")
            pending=next((r for r in actions.pending(request)["proposals"] if r.get("notes")==memo and r.get("state")=="pending"),None)
            proposal=pending or actions.propose(request,now["order"],d["qty"],d["reference"],memo)["proposal"]
            actions.decide(request,proposal["id"],True)
        message=f"Recorded {d['qty']:g} units on {old['po']} · slip {d['reference']}."
        store=request.app.state.calendar_store
        if old["job"]:
            with file_transaction(store.path):
                job=store.get_job(old["job"])
                if job and d.get("file"):
                    meta,dest=files.read(request,d["file"],office_review=True)
                    files.attach_job(request,job,meta,dest)
                from app.services.pds_operations_settings import read
                if old["ready"] and job and job.get("status")=="Dispatch" and job.get("calendar_queue_reopened"):
                    message+=f" Job #{old['number']} is ready to dispatch."
                    t["schedule_number"]=old["number"]
                elif old["ready"] and job and job.get("status")=="Parts on Order" and read(request)["rules"]["release_received_jobs"] and still_ready(request,job):
                    store.update_job(job["id"],dict(status="Dispatch",**editor_fields(request)))
                    message+=f" Job #{old['number']} is ready to dispatch."
                    t["schedule_number"]=old["number"]
                elif job and job.get("status")=="Parts on Order":
                    message+=f" Job #{old['number']} stays in Parts on Order."
        items[key]={**item,"fields":dict(d),"line_counts":old["line_counts"],"order_lines":old["order_lines"],"state":"received","answer":message}
        atomic_write_text(path,json.dumps(items))
        return message


def still_ready(request,job):
    orders=po._read(po._receive_context(request,"pds"),[])
    events=po._receive_events(request,"pds")
    linked=[]
    for order in orders:
        number=str(order.get("work_order_number") or order.get("work_order") or "").strip()
        if order.get("job_id")!=job["id"] and (not number or number!=str(job.get("job_number") or "")):
            continue
        if str(order.get("status","")).casefold() in {"cancelled","canceled","rejected"}:
            continue
        try:
            linked.append(po._verified_order_job(request,order)["id"]==job["id"] and order.get("status")=="Received" and
                abs(sum(float(e["quantity"]) for e in events if e.get("po_id")==order.get("id"))-po._receive_qty(order))<0.000001)
        except (HTTPException,TypeError):
            return False
    return bool(linked) and all(linked)


def advance(request,t,m,commit):
    _,role=staff._identity(request)
    d=t["fields"]
    if t["kind"]=="deliveries":
        staff._admin(request)
        waiting={k:v for k,v in rows(request).items() if v["state"]=="awaiting review"}
        code=re.search(r"\b([a-f0-9]{8,32})\b",m,re.I)
        matches=[k for k in waiting if code and k.startswith(code[1].lower())]
        if len(matches)!=1:
            t["finished"]=True
            if not waiting:
                return "The delivery inbox is empty."
            t["choices"]=[{"label":v["fields"]["po"]+" · "+v["fields"]["reference"],"text":"Review delivery "+k} for k,v in list(waiting.items())[:12]]
            return f"{len(waiting)} deliveries await office review. Select a slip."
        t.update(kind="delivery",inbox=matches[0],fields=dict(waiting[matches[0]]["fields"]))
        d=t["fields"]
    can_post=role=="office_admin" and os.getenv("MOSES_RECEIVING_ACTIONS_ENABLED","").lower().strip()=="true"
    if commit:
        if t.get("plan"):
            if not can_post:
                raise HTTPException(403,"An authorized office administrator must record this receipt.")
            # Re-check the same slip as reviewed before allowing the PO journal write.
            if d.get("file") and not t.get("inbox"):
                _,dest=files.read(request,d["file"],t["thread"])
                (dest/"submitted").touch()
            return post(request,t,d)
        submit(request,t,d)
        return f"Submitted slip {d['reference']} for office review. The office can ask Moses to review deliveries."
    if t.get("file") and t["file"]!=d.get("file"):
        meta,dest=files.read(request,t["file"],t["thread"])
        parsed=files.slip_fields(meta,dest)
        for k in ("po","reference","lines","qty","supplier"):
            d.pop(k,None)
        d.update(parsed,file=t["file"])
        if d.get("lines"):
            d["qty"]=sum(row["shipped"] for row in d["lines"])
    for pattern,key in ((PO,"po"),(REF,"reference"),(QTY,"qty")):
        hit=pattern.search(m)
        if key=="qty":
            hit=next((candidate for candidate in pattern.finditer(m) if not re.match(
                r"\s+(?:boxes|box|packages?|pallets?|cartons?)\b",m[candidate.end():],re.I)),None)
        if key=="reference" and hit and PO.fullmatch(hit[1]):
            hit=None
        if hit:
            d[key]=("PO-"+hit[1] if key=="po" else hit[1] if key=="reference" else float(hit[1] or hit[2]))
    if not all(d.get(k) for k in ("po","reference","qty")):
        missing=[label for k,label in (("po","PO number"),("reference","slip number"),("qty","quantity received")) if not d.get(k)]
        prefix=("I need "+", ".join(missing)+".") if d.get("file") else "Attach a packing-slip photo or PDF, or type "+", ".join(missing)+"."
        return ask(t,"slip",prefix+" For example, “PO-00042, slip S123, received 2.”")
    summary=f"{d['po']} · slip {d['reference']} · {d['qty']:g} units physically received"
    if d.get("lines"):
        summary+="\n"+"\n".join(f"{r['part']} · {r['shipped']:g}" for r in d["lines"])
    if d.get("file"):
        t["evidence"]=d["file"]
    if can_post:
        try:
            t["plan"]=plan(request,d)
        except HTTPException as exc:
            t.pop("plan",None)
            if t.get("inbox"):
                raise
            if exc.status_code not in {404,409}:
                raise
            return review(t,summary+"\n"+str(exc.detail)+" Send this slip to the office inbox for review?")
        p=t["plan"]
        summary+=f"\n{p['supplier']} · {p['remaining']:g} outstanding before this receipt."
        ordered_items=", ".join(str(line.get("item") or line.get("description") or "") for line in p["order_lines"])
        if ordered_items or p["description"]:
            summary+="\nPO items · "+(ordered_items or p["description"])
        if p["ready"]:
            summary+=f" This will release job #{p['number']} to Dispatch."
        return review(t,summary+"\nConfirm the items and physical count to record the receipt.")
    if t.get("inbox"):
        t["finished"]=True
        return summary+"\nThis slip is in the inbox. Office receiving actions must be enabled to record it in chat."
    return review(t,summary+"\nSubmit to the office receiving inbox?")
