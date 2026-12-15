"""Supplier deliveries explicitly reviewed together with a customer estimate approval."""
import json
from fastapi import HTTPException
from app.services import moses_po_delivery as mail, pds_operations_settings
from app.routers import pds_purchase_orders as orders


def preview(req,job_id,estimate):
    if not job_id or not pds_operations_settings.read(req)["rules"]["offer_po_send"]:
        return []
    path,_=orders._paths(req,create=False)
    result=[]
    for item in orders._read(path,[]):
        if item.get("job_id")!=job_id or item.get("status") not in ("Draft","Submitted"):
            continue
        try:
            rows=json.loads(item.get("line_items") or "[]")
            origins=[json.loads(row["estimate_source"]) for row in rows]
            if not origins or not all(isinstance(o,list) and len(o) in (3,4) and o[:-1] in ([job_id,estimate],["sales",job_id,estimate]) for o in origins):
                continue
            snap=mail._snapshot(req,"pds",item["id"])
            if snap.get("desktop_number_pending"):
                continue
        except (ValueError,TypeError,KeyError,HTTPException):
            continue
        result.append({k:snap[k] for k in ("record_id","number","to","cc","vendor","lines","total","ship_to")}|
                      {"fingerprint":mail._fingerprint(snap)})
    return result


def deliver(req,entry):
    from app.services.file_transaction import file_transaction
    path=mail._path(req,"pds")
    with file_transaction(path):
        sent=next((r for r in mail._read(path) if r.get("record_id")==entry["record_id"] and
            r.get("fingerprint")==entry["fingerprint"] and r.get("state")=="sent"),None)
    if sent:
        return "Sent"
    proposal=mail.propose(req,"pds",entry["record_id"],expected_fingerprint=entry["fingerprint"])["proposal"]
    result=mail.decide(req,"pds",proposal["id"],True)
    if not result.get("sent"):
        raise HTTPException(409,"Review the delivery in purchase order email history.")
    return "Sent"
