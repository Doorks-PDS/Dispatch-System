"""Dated form and field timecard reminders for PDS staff."""
from app.services.pds_roles import FIELD_ROLES
import json
from datetime import date, timedelta
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field
from app.routers.pds_scheduling import _identity, _current_employee_id, _person
from app.services.file_transaction import atomic_write_text, file_transaction
from app.services.pds_document_activity import _records, _when
from app.services.pds_sick_leave import office_today
from app.services.pds_visit_slot import primary_visit, scheduled_visits, visit_slot

router = APIRouter(prefix="/pds-scheduling/paperwork", tags=["pds-scheduling"])


from app.routers import pds_calendar_tasks as errands
router.include_router(errands.router)


def initialize(directory):
    path = Path(directory) / "pds_paperwork_reminders.json"
    with file_transaction(path):
        if not path.exists():
            start = office_today() - timedelta(days=1)
            while start.weekday() >= 5:
                start -= timedelta(days=1)
            atomic_write_text(path, json.dumps({"start": start.isoformat(), "skipped": []}))
    return path


def state(path):
    try:
        data = json.loads(path.read_text())
        date.fromisoformat(data["start"])
        if not isinstance(data["skipped"],list):
            raise ValueError("Invalid missed-visit list")
        return data
    except (ValueError, KeyError, TypeError) as exc:
        raise HTTPException(503, "Paperwork reminders could not be loaded.") from exc


def employee(request):
    user, _ = _identity(request)
    return user, _person(request, _current_employee_id(request,user))


def saved_form_kind(job, form):
    if form.get("form_kind"):
        return form["form_kind"]
    return "recommendation" if job.get("kind") == "sales_lead" else "completion"


def pending(request, user, person, ledger, today, snapshot=None):
    def records(name, path, label, key):
        if snapshot is None:
            return _records(path,label,key)
        if name not in snapshot:
            snapshot[name] = _records(path,label,key)
        return snapshot[name]
    if today.weekday() >= 5:
        return []
    start = date.fromisoformat(ledger["start"])
    joined = _when(user.get("created_at"))
    if joined:
        start = max(start, joined.date())
    stores = request.app.state
    jobs = records("jobs",stores.calendar_store.path,"PDS dispatches","jobs")
    ids = {v for v in (person.get('id'), person.get('login_user_id'), user.get('id')) if v}
    names = {str(v).strip().casefold() for v in (person.get('name'),user.get('name')) if v}
    completed = {}
    for job in jobs:
        if job.get("id"):
            completed[job["id"]] = {
                (f.get("date") or f.get("form_date"), saved_form_kind(job, f))
                for f in job.get("completion_forms") or [] if isinstance(f, dict)
                and (f.get('technician_id') in ids if f.get('technician_id') else
                     str(f.get('technician_name') or '').strip().casefold() in names)
            }
    skipped = {(r["job_id"],r["visit_id"],r["date"]) for r in ledger["skipped"] if r["employee_id"]==person["id"]}
    tasks = []
    for visit in scheduled_visits(jobs):
        day=visit.get("date") or ""
        key=(visit.get("id"),visit["visit_id"],day)
        form_kind = "recommendation" if visit.get("kind") == "sales_lead" else "completion"
        if (not start.isoformat()<=day<today.isoformat()
                or str(visit.get("source","")).upper().startswith("LEGACY")
                or str(visit.get("status","")).lower() in {"cancelled","canceled"}
                or not ids.intersection(primary_visit(visit)["employee_ids"])
                or (day, form_kind) in completed.get(visit.get("id"),set()) or key in skipped):
            continue
        try:
            date.fromisoformat(day)
        except ValueError:
            continue
        slot=visit_slot(visit)
        tasks.append(dict(kind="form",form_kind=form_kind,date=day,job_id=key[0],visit_id=key[1],number=visit.get("job_number",""),
                          address=visit.get("address",""),description=visit.get("description",""),
                          customer=visit.get("customer",""),slot=slot["visit_label"],
                          order=slot.get("visit_order") or 0))
    if (user.get("role") or person.get("role") or request.state.auth_role) not in FIELD_ROLES:
        return sorted(tasks, key=lambda t: (t["date"], t["order"], t["customer"]))
    # Older timecards and leave files identify the worker by name.
    names={str(n).casefold() for n in (person["name"],user.get("name")) if n}
    cards = {r.get("date") for r in records("cards",stores.timecards_store.path,"Timecards","items")
             if (r.get("employee_id") == person["id"] if r.get("employee_id")
                 else str(r.get("technician_name") or "").casefold() in names)}
    leave=[(r["start_date"],r.get("end_date") or r["start_date"])
          for r in records("leave",stores.timeoff_store.path,"Time off","items")
          if r.get("start_date") and (r.get("employee_id")==person["id"] if r.get("employee_id")
             else str(r.get("employee_name") or "").casefold() in names)
          and (r.get("status")=="approved" or (r.get("reason")=="sick" and r.get("status")=="pending"))]
    day=start
    while day<today:
        text=day.isoformat()
        if day.weekday()<5 and text not in cards and not any(a<=text<=b for a,b in leave):
            tasks.append(dict(kind="timecard",date=text,order=999))
        day+=timedelta(days=1)
    return sorted(tasks,key=lambda t:(t["date"],t["order"] or 0,t.get("customer","")))


@router.get("")
def reminders(request: Request):
    user, person=employee(request)
    path=initialize(request.app.state.data_dir)
    return {"items":pending(request,user,person,state(path),office_today())}


def document_work(job):
    status = job.get("status")
    if status in {"Quote", "Complete/Quote", "To Be Quoted"}:
        yield "estimate", job.get("quote_assigned_to")
    if status in {"To Be Invoiced", "Complete", "Complete/Quote"} and not job.get("invoice_number") and job.get("kind") != "sales_lead":
        yield "invoice", job.get("invoice_assigned_to", job.get("invoice_assignee") or job.get("office_assigned_to"))


def work_statuses():
    from app.services.calendar_store import STATUSES
    return [s for s in STATUSES if s not in {"Additional Work", "Complete/Additional Work", "Sales Lead"}]


class DocumentWorkChange(BaseModel):
    kind: Literal["estimate", "invoice"]
    previous_owner: str = Field(max_length=200)
    previous_status: str = Field(max_length=80)
    employee_id: str | None = Field(default=None, max_length=160)
    status: str | None = Field(default=None, max_length=80)


@router.post("/team/jobs/{job_id}")
def change_document_work(job_id: str, data: DocumentWorkChange, request: Request):
    from app.routers.pds_scheduling import _dispatcher, _people
    from app.services.job_history import editor_fields
    _dispatcher(request)
    changes = {}
    if data.employee_id is not None:
        people = _people(request)
        person = next((p for p in people if p["id"] == data.employee_id), None)
        if not person:
            raise HTTPException(422, "Choose a current employee.")
        unique_name = sum(p["name"].casefold() == person["name"].casefold() for p in people) == 1
        changes["quote_assigned_to" if data.kind == "estimate" else "invoice_assigned_to"] = person["name"] if unique_name else person["id"]
    if data.status is not None:
        if data.status not in work_statuses():
            raise HTTPException(422, "Choose a current job status.")
        changes["status"] = data.status
    if not changes:
        raise HTTPException(422, "Choose an owner or status.")
    store = request.app.state.calendar_store
    with file_transaction(store.path):
        job = store.get_job(job_id)
        if not job:
            raise HTTPException(404, "Job no longer exists.")
        owners = dict(document_work(job))
        if data.kind not in owners or job.get("status") != data.previous_status or (owners[data.kind] or "") != data.previous_owner:
            raise HTTPException(409, "This to-do changed. Reopen the list to review it.")
        store.update_job(job_id, {**changes, **editor_fields(request)})
    return {"ok": True}


@router.get("/team")
def team(request: Request):
    from app.routers.pds_scheduling import _dispatcher, _people
    _dispatcher(request)
    stores = request.app.state
    people = _people(request)
    roster = stores.users_store.list_users() if getattr(stores,"users_store",None) else []
    users = {str(user["id"]):user for user in roster}
    ledger = state(initialize(stores.data_dir))
    today = office_today()
    jobs = _records(stores.calendar_store.path,"PDS dispatches","jobs")
    snapshot = {"jobs":jobs}
    tasks = {p["id"]: pending(request, users.get(p.get("login_user_id"),{}), p, ledger, today, snapshot)
             for p in people}
    shared = []
    for job in jobs:
        status = job.get("status")
        for kind, assignee in document_work(job):
            key = str(assignee or "").strip().casefold()
            matches = [p for p in people if key and key in {p["id"].casefold(), p["name"].casefold(),
                       p["name"].split()[0].casefold(), "".join(w[0] for w in p["name"].split()).casefold()}]
            task = dict(kind=kind, job_id=job.get("id"), number=job.get("job_number"), customer=job.get("customer"),
                        status=status, owner=assignee or "", address=job.get("address"),
                        description=(job.get("description") or job.get("job_notes") or "")[:240],
                        reference=job.get("estimate_number" if kind == "estimate" else "invoice_number"))
            (tasks[matches[0]["id"]] if len(matches)==1 else shared).append(task)
    for row in errands.listing(request)["items"]:
        group=tasks.get(row["employee_id"],shared)
        group.append({**row,"kind":"task","customer":row["title"]})
    groups = [{"employee_id":p["id"],"name":p["name"],"tasks":tasks[p["id"]]} for p in people if tasks[p["id"]]]
    return {"date":today.isoformat(),"groups":sorted(groups,key=lambda row:row["name"]),"shared":shared,
            "owners":[{"id":p["id"],"name":p["name"]} for p in people], "statuses":work_statuses()}


class LeaveDictation(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


@router.post("/time-off-draft")
def time_off_draft(data: LeaveDictation, request: Request):
    from app.routers.pds_scheduling import _people
    from app.services.moses_personal_time import leave_form_fields
    user, role = _identity(request)
    names = [p["name"] for p in _people(request, include_unlinked=True)] if role in {"office", "office_admin"} else []
    result = leave_form_fields(data.text, names)
    if not names and role not in {"office", "office_admin"}:
        result["fields"]["employee"] = user.get("name") or user.get("username")
    return result


class Resolution(BaseModel):
    date: date
    job_id: str = ""
    visit_id: str = ""
    employee_id: str = ""


def participants(data, request):
    if not data.employee_id:
        user, person = employee(request)
        return user, user, person
    from app.routers.pds_scheduling import _dispatcher
    _dispatcher(request)
    actor, _ = _identity(request)
    person = _person(request, data.employee_id)
    roster = getattr(request.app.state, "users_store", None)
    account = next((u for u in (roster.list_users() if roster else [])
                    if u.get("id") == person.get("login_user_id")), {})
    return actor, account, person


@router.post("/did-not-visit")
def did_not_visit(data: Resolution, request: Request):
    actor, user, person = participants(data, request)
    path=initialize(request.app.state.data_dir)
    today=office_today()
    with file_transaction(path):
        ledger=state(path)
        row=dict(employee_id=person["id"],job_id=data.job_id,visit_id=data.visit_id,date=data.date.isoformat())
        if any(all(s.get(k)==v for k,v in row.items()) for s in ledger["skipped"]):
            return {"ok":True}
        if not any(t["kind"]=="form" and all(t[k]==row[k] for k in ("job_id","visit_id","date"))
                   for t in pending(request,user,person,ledger,today)):
            raise HTTPException(409,"This visit no longer needs a form.")
        ledger["skipped"].append({**row,"recorded_on":today.isoformat(),"recorded_by":actor["id"]})
        atomic_write_text(path,json.dumps(ledger))
    return {"ok":True}


@router.post("/out-sick")
def out_sick(data: Resolution, request: Request):
    actor, user, person = participants(data, request)
    if (user.get("role") or person.get("role") or request.state.auth_role) not in FIELD_ROLES:
        raise HTTPException(403, "Only field staff can resolve missing timecards.")
    stores=request.app.state
    path=initialize(stores.data_dir)
    day=data.date.isoformat()
    with file_transaction(stores.timecards_store.path), file_transaction(stores.timeoff_store.path):
        existing = _records(stores.timeoff_store.path,"Time off","items")
        if any(r.get("employee_id")==person["id"] and r.get("reason")=="sick"
               and r.get("status") in {"pending","approved"} and r.get("start_date")==day and r.get("end_date")==day for r in existing):
            return {"ok":True}
        if not any(t["kind"]=="timecard" and t["date"]==day for t in pending(request,user,person,state(path),office_today())):
            raise HTTPException(409,"There is no missing timecard for that date.")
        try:
            stores.timeoff_store.record_sick(person["id"],person["name"],day,day,actor["id"],approved=False)
        except ValueError as exc:
            raise HTTPException(409,str(exc)) from exc
    return {"ok":True}
