"""Office-only ticket correspondence. A reference never creates work or rewrites a posted record."""
import json
from collections import Counter
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from app.services import pds_center_access, pds_inquiry_jobs as jobs

router = APIRouter()


def office(req, response):
    actor = pds_center_access.require(req)
    if actor.get("role", "office_admin") != "office_admin":
        raise HTTPException(403, "Office Admin access required.")
    response.headers["Cache-Control"] = "private, no-store"
    return actor


def active(row):
    return (row.get("state") not in ("Trash","Spam") and row.get("kind") != "Spam"
            and row.get("inbox_folder") not in ("Spam", "Trash")
            and not row.get("reply_example") and (row.get("platform") or "pds") == "pds")


def reference(row):
    if row.get("ticket_detached"):
        return ""
    return row.get("ticket_override") or row.get("reply_job_id") or ""


def tickets(req):
    store = req.app.state.calendar_store
    raw = store.report_jobs() if hasattr(store,"report_jobs") else store.list_jobs()
    records = [j for j in raw if jobs.eligible(j)]
    counts = Counter(j["id"] for j in records)
    return {j["id"]: j for j in records if counts[j["id"]] == 1}


def records(path):
    """Only local keys are used. Never resolve a PO or ledger row by customer or typed number."""
    if not path.is_file():
        return {}
    rows = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(rows,list) or any(not isinstance(r,dict) for r in rows):
        raise ValueError("Invalid records")
    counts = Counter(r.get("id") for r in rows)
    return {r["id"]:r for r in rows if r.get("id") and counts[r["id"]]==1
            and (r.get("platform") or "pds") == "pds"
            and not any(r.get(k) for k in ("deleted", "deleted_at", "archived_at", "archived", "voided_at"))
            and jobs.norm(r.get("status")) not in ("deleted","void","voided","cancelled","canceled","archived","trash")}


class Sources:
    """Resolve saved references in one pass per request, including old inbox history."""
    def __init__(self, req):
        self.root = Path(req.app.state.data_dir)
        self.cache = {}
        self.incomplete = False

    def get(self, path, key):
        if not key:
            return {}
        if path not in self.cache:
            try:
                self.cache[path] = records(self.root / path)
            except (TypeError, ValueError, OSError):
                self.cache[path] = {}
                self.incomplete = True
        return self.cache[path].get(key, {})

    def po_job(self, order_id):
        return self.get("pds_purchase_orders/records.json", order_id).get("job_id")

    def links(self, row):
        # The jump back to an email exposes only information already visible in Moses Center.
        # No invoice amounts, account fields or attachments are copied to the calendar.
        links = {}
        def add(ident, reason):
            if ident and ident not in links:
                links[ident] = reason
        add(row.get("job_id"), "Linked work")
        if row.get("packing_source") and row.get("order_id"):
            po=self.get("pds_purchase_orders/records.json",row["packing_source"])
            if row["order_id"]==row["packing_source"] and po.get("po_number")==row.get("po_number") and po.get("job_id")==row.get("packing_job"):
                add(po.get("job_id"),"Packing slip")
        else:
            add(self.po_job(row.get("order_id")), "Purchase order")
        for field,path,label in (("bill_id","accounting_ledger/pds/bills.json","Supplier bill"),
                                  ("expense_id","receipts/receipts.json","Receipt")):
            record = self.get(path,row.get(field))
            direct = record.get("job_id")
            po = self.po_job(record.get("po_id"))
            if direct and po and direct != po:
                continue
            add(direct or po,label)
        if row.get("packing_source") and row.get("ticket_override"):
            po = self.get("pds_purchase_orders/records.json",row["packing_source"])
            if (po.get("job_id")==reference(row) and po.get("po_number")==row.get("po_number")
                    and row.get("order_id") in (None,"",row["packing_source"])):
                add(reference(row),"Packing slip")
        else:
            add(reference(row), "Office link" if row.get("ticket_override") else "Reply ticket")
        return links


def load_case(db, ident):
    hit = db.execute("SELECT data FROM cases WHERE id=?", (ident,)).fetchone()
    if not hit:
        raise HTTPException(404,"Message unavailable.")
    row = json.loads(hit[0])
    if row.get("id") != ident or not active(row):
        raise HTTPException(404,"Message unavailable.")
    return row


def detail(req, row, listing):
    refs = Sources(req)
    linked = refs.links(row)
    choices = []
    for key, label in linked.items():
        if key in listing:
            choices.append(dict(jobs.ticket_details(listing[key]), link_label=label))
    return dict(tickets=choices,version=row["version"],has_reference=bool(reference(row)),
                missing=len(choices)<len(linked),incomplete=refs.incomplete,
                reply_warning=bool(row.get("reply_id") and row.get("ticket_reference_changed")))


@router.get("/ticket-mails/{job_id}")
def ticket_mail(req:Request, response:Response, job_id:str):
    from app.routers.pds_moses_center import database
    office(req,response)
    if job_id not in tickets(req):
        raise HTTPException(404,"Ticket unavailable.")
    sources = Sources(req)
    entries = []
    # Fetch a small projection, never thread text, draft text, notes or binary attachments.
    fields = ("id","subject","kind","state","channel","created","sender","original_sender","inbox_folder",
              "platform","reply_example","job_id","order_id","bill_id","expense_id","reply_job_id",
              "ticket_override","ticket_detached","reply_id","packing_source","po_number","packing_slip_id","packing_job")
    columns = ",".join("json_extract(data,'$."+field+"')" for field in fields)
    sql = ("SELECT id,"+columns+" FROM cases WHERE json_extract(data,'$.job_id')=? OR "
           "json_extract(data,'$.reply_job_id')=? OR json_extract(data,'$.ticket_override')=? OR "
           "COALESCE(json_extract(data,'$.order_id'),'')!='' OR COALESCE(json_extract(data,'$.bill_id'),'')!='' OR "
           "COALESCE(json_extract(data,'$.expense_id'),'')!='' ORDER BY rowid DESC")
    with database(req) as db:
        for values in db.execute(sql,(job_id,job_id,job_id)):
            row = dict(zip(fields,values[1:]))
            if row["id"]!=values[0]:
                continue
            if not active(row):
                continue
            via = sources.links(row).get(job_id)
            if via:
                entries.append(dict(id=row["id"],subject=row["subject"],sender=row["original_sender"] or row["sender"],
                                    channel=row["channel"] or "Email",kind="Packing slip" if row["packing_slip_id"] or row["packing_source"] else row["kind"],
                                    created=row["created"],via=via,reply=bool(row["reply_id"]),
                                    state="Reviewed" if row["inbox_folder"]=="Reviewed" else row["state"]))
    return dict(items=entries,total=len(entries),incomplete=sources.incomplete)


@router.get("/ticket-mails/{job_id}/{ident}")
def source(req:Request, response:Response, job_id:str, ident:str):
    from app.routers.pds_moses_center import database, read_case, review_brief
    office(req,response)
    with database(req) as db:
        row = load_case(db,ident)
    if job_id not in Sources(req).links(row) or job_id not in tickets(req):
        raise HTTPException(409,"This link changed. Refresh the ticket.")
    staff = getattr(req.app.state,"users_store",None)
    owners = sorted({u.get("name") or u.get("username") for u in staff.list_users() if u.get("active")
                     and u.get("role") in ("office","office_admin") and (u.get("name") or u.get("username"))}) if staff else []
    item = read_case(req,row)
    review_brief(req,[item])
    return dict(item=item,owners=owners)


@router.get("/cases/{ident}/ticket-link")
def association(req:Request,response:Response,ident:str):
    from app.routers.pds_moses_center import database
    office(req,response)
    with database(req) as db:
        row=load_case(db,ident)
    return detail(req,row,tickets(req))


class Selection(BaseModel):
    model_config=ConfigDict(extra="forbid")
    version:int=Field(ge=1,strict=True)
    job_id:str=Field(default="",max_length=150)
    stamp:str=Field(default="",pattern=r"^(?:[a-f0-9]{64})?$")
    detach:bool=Field(default=False,strict=True)


@router.post("/cases/{ident}/ticket-link")
def change(req:Request,response:Response,ident:str,payload:Selection):
    from app.routers.pds_moses_center import database, now
    actor=office(req,response)
    if payload.detach == bool(payload.job_id) or payload.detach == bool(payload.stamp):
        raise HTTPException(422,"Choose one saved ticket or remove a reference.")
    with database(req) as db:
        db.execute("BEGIN IMMEDIATE")
        row=load_case(db,ident)
        if row["version"] != payload.version:
            raise HTTPException(409,"This message changed. Reopen it before linking.")
        listing=tickets(req)
        old=reference(row)
        if row.get("reply_id") and row.get("reply_owner") and str(row["reply_owner"])!=str(actor["id"]):
            raise HTTPException(409,"The reply owner must review any change to this reference.")
        if payload.detach:
            if not old:
                raise HTTPException(409,"There is no separate reference to remove.")
            row.pop("ticket_override",None)
            row["ticket_detached"]=True
            action="Removed ticket reference"
        else:
            job=listing.get(payload.job_id)
            if not job or jobs.ticket_details(job)["stamp"]!=payload.stamp:
                raise HTTPException(409,"This ticket changed. Check the current address and scope before linking.")
            if old==payload.job_id or payload.job_id==row.get("job_id"):
                return detail(req,row,listing)
            row["ticket_override"]=payload.job_id
            row.pop("ticket_detached",None)
            action="Linked message to "+("sales lead " if job.get("kind")=="sales_lead" else "job ")+str(job["job_number"])
        row.pop("packing_source",None)
        if row.get("reply_id"):
            row["ticket_reference_changed"]=True
        row["version"]+=1
        row.setdefault("history",[]).append(dict(at=now(),actor=actor.get("name") or actor["id"],action=action,
                                                 previous_ticket=old,ticket=payload.job_id))
        db.execute("UPDATE cases SET data=? WHERE id=?",(json.dumps(row),ident))
    return detail(req,row,listing)
