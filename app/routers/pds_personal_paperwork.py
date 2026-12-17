"""Dated form and field timecard reminders for PDS staff."""
from app.services.pds_roles import FIELD_ROLES, can_view_prices
from app.services.pds_document_routing import eligible
import json
from contextlib import asynccontextmanager
from datetime import date, timedelta
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field
from app.routers.pds_scheduling import _identity, _current_employee_id, _person, active_people
from app.services.file_transaction import atomic_write_text, file_transaction
from app.services.pds_document_activity import _records, _when
from app.services.pds_sick_leave import office_today
from app.services.pds_visit_slot import visit_slot
from app.services import pds_visit_paperwork as forms

@asynccontextmanager
async def lifespan(app):
    store = getattr(app.state, "calendar_store", None)
    if store is not None:
        store.routing_staff = lambda: active_people(app.state)
    yield


router = APIRouter(prefix="/pds-scheduling/paperwork", tags=["pds-scheduling"], lifespan=lifespan)


from app.routers import pds_calendar_tasks as errands
from app.routers import pds_staff_reminders, pds_task_pickups
router.include_router(errands.router)
router.include_router(pds_task_pickups.router)
router.include_router(pds_staff_reminders.router)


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


def pending(request, user, person, ledger, today, snapshot=None):
    def records(name, path, label, key):
        if snapshot is None:
            return _records(path,label,key)
        if name not in snapshot:
            snapshot[name] = _records(path,label,key)
        return snapshot[name]
    start = date.fromisoformat(ledger["start"])
    joined = _when(user.get("created_at"))
    if joined:
        start = max(start, joined.date())
    stores = request.app.state
    jobs = records("jobs",stores.calendar_store.path,"PDS dispatches","jobs")
    ids, names = forms.identities(user, person)
    skipped = {(r["job_id"],r["visit_id"],r["date"]) for r in ledger["skipped"] if r["employee_id"] in ids}
    tasks = []
    index = snapshot if snapshot is not None else {}
    if "visits_by_employee" not in index:
        by_employee = {}
        for job in jobs:
            if not job.get("id") or str(job.get("source","")).upper().startswith("LEGACY") or str(job.get("status","")).casefold() in {"cancelled","canceled"}:
                continue
            for visit in (*forms.assigned_visits(job), *job.get("paperwork_visits", [])):
                if visit["date"] >= today.isoformat():
                    continue
                for employee_id in visit["employee_ids"]:
                    by_employee.setdefault(employee_id, []).append((job, visit))
        index["visits_by_employee"] = by_employee
    seen = set()
    for employee_id in ids:
        for job, visit in index["visits_by_employee"].get(employee_id, []):
            day = visit["date"]
            kind = forms.required_kind(job, visit["visit_id"], day, ids)
            key = (job["id"], visit["visit_id"], day)
            if (*key, kind) in seen or key in skipped or forms.has_form(job, day, kind, ids, names):
                continue
            seen.add((*key, kind))
            slot = visit_slot({"published_visit_time":visit["time"], "published_stop_order":visit["order"]})
            tasks.append(dict(kind="form",form_kind=kind,date=day,job_id=key[0],visit_id=key[1],number=job.get("job_number",""),
                              address=job.get("address",""),description=job.get("description",""),
                              customer=job.get("customer",""),slot=slot["visit_label"],order=slot.get("visit_order") or 0))
    if (user.get("role") or person.get("role") or request.state.auth_role) not in FIELD_ROLES:
        return sorted(tasks, key=lambda t: (t["date"], t["order"], t["customer"]))
    # Older timecards and leave files identify the worker by name.
    names={str(n).casefold() for n in (person["name"],user.get("name")) if n}
    cards = {r.get("date") for r in records("cards",stores.timecards_store.path,"Timecards","items")
             if (r.get("employee_id") in ids if r.get("employee_id")
                 else str(r.get("technician_name") or "").casefold() in names)}
    leave=[(r["start_date"],r.get("end_date") or r["start_date"])
          for r in records("leave",stores.timeoff_store.path,"Time off","items")
          if r.get("start_date") and (r.get("employee_id") in ids if r.get("employee_id")
             else str(r.get("employee_name") or "").casefold() in names)
          and (r.get("status")=="approved" or (r.get("reason")=="sick" and r.get("status")=="pending"))]
    # On weekends the last workday is still within its filing window.
    cutoff = today - timedelta(days=max(0, today.weekday() - 4))
    day=start
    while day<cutoff:
        text=day.isoformat()
        if day.weekday()<5 and text not in cards and not any(a<=text<=b for a,b in leave):
            tasks.append(dict(kind="timecard",date=text,order=999))
        day+=timedelta(days=1)
    return sorted(tasks,key=lambda t:(t["date"],t["order"] or 0,t.get("customer","")))


@router.get("")
def reminders(request: Request):
    user, person=employee(request)
    path=initialize(request.app.state.data_dir)
    from app.services.pds_job_visibility import visible_jobs
    return {"items":visible_jobs(request,pending(request,user,person,state(path),office_today()))}


class QuoteQuickEdit(BaseModel):
    previous_status: str = Field(max_length=80)
    previous_owner: str = Field(max_length=240)
    previous_number: str = Field(max_length=240)
    previous_invoice_owner: str | None = Field(default=None, max_length=240)
    invoice_employee_id: str | None = Field(default=None, max_length=160)
    previous_sent_number: str | None = Field(default=None, max_length=240)
    sent_quote_number: str | None = Field(default=None, max_length=240)
    employee_id: str | None = Field(default=None, max_length=160)
    estimate_number: str | None = Field(default=None, max_length=240)
    status: str | None = Field(default=None, max_length=80)


def _document_office(request):
    _identity(request)
    if not can_view_prices(request):
        raise HTTPException(403, "PDS office access required for document assignments.")


@router.post("/jobs/{job_id}/quote")
def edit_quote(job_id: str, data: QuoteQuickEdit, request: Request):
    from app.routers.pds_scheduling import _people
    from app.services.job_history import editor_fields
    _document_office(request)
    changes = {}
    roster = _people(request) if data.employee_id or data.invoice_employee_id else []
    def assignee(identifier):
        if not identifier:
            return ""
        person = next((p for p in eligible(roster) if p.get("id") == identifier), None)
        if not person:
            raise HTTPException(422,"Choose a current office employee.")
        return person["name"] if sum(p["name"].casefold() == person["name"].casefold() for p in roster) == 1 else person["id"]
    if data.employee_id is not None:
        changes["quote_assigned_to"] = assignee(data.employee_id)
    if data.invoice_employee_id is not None:
        changes["invoice_assigned_to"] = assignee(data.invoice_employee_id)
    if data.sent_quote_number is not None:
        changes["sent_quote_number"] = data.sent_quote_number.strip()
    if data.estimate_number is not None:
        changes["estimate_number"] = data.estimate_number.strip()
    if data.status is not None:
        if data.status not in work_statuses():
            raise HTTPException(422, "Choose a current job status.")
        changes["status"] = data.status
    store = request.app.state.calendar_store
    with file_transaction(store.path):
        job = store.get_job(job_id)
        if not job:
            raise HTTPException(404, "Job no longer exists.")
        if data.invoice_employee_id is not None:
            from app.services.pds_quote_followup import invoice_owner
            if job.get("status") != "Complete/Quote" or data.previous_invoice_owner != invoice_owner(job):
                raise HTTPException(409,"Invoice assignment changed. Reopen the ticket.")
        if data.sent_quote_number is not None and data.previous_sent_number != (job.get("sent_quote_number") or ""):
            raise HTTPException(409, "The sent quote changed. Reopen the ticket.")
        if (job.get("status") not in {"Quote", "Complete/Quote", "To Be Quoted"} or
                (job.get("status"), job.get("quote_assigned_to") or "", job.get("estimate_number") or "") !=
                (data.previous_status, data.previous_owner, data.previous_number)):
            raise HTTPException(409, "The quote changed. Reopen the ticket.")
        if changes:
            store.update_job(job_id, {**changes, **editor_fields(request)})
    return {"ok": True}


def active_owner(value, people):
    key = str(value or "").strip().casefold()
    if not key:
        return None
    exact = [p for p in people if key in {p["id"].casefold(), str(p.get("login_user_id") or "").casefold(),
                                          p["name"].casefold()}]
    matches = exact or [p for p in people if key in {p["name"].split()[0].casefold(),
                        "".join(word[0] for word in p["name"].split()).casefold()}]
    return matches[0]["id"] if len(matches) == 1 else None


@router.get("/document-review")
def document_review(request: Request, personal: bool=False):
    from app.services.pds_job_pages import current_snapshot, review_jobs
    _document_office(request)
    _, _, groups = current_snapshot(request)
    from app.routers.pds_scheduling import _people
    people = _people(request)
    jobs = review_jobs(request, groups)
    for job in jobs:
        job["quote_owner_id"] = active_owner(job.get("quote_assigned_to"), people)
        job["invoice_owner_id"] = active_owner(job.get("invoice_assigned_to"), people)
    if personal:
        person = _current_employee_id(request,request.state.auth_user)
        jobs=[job for job in jobs if person in (job["invoice_owner_id"],job["quote_owner_id"])]
    return {"jobs": jobs}


def document_work(job, review=None):
    from app.services.pds_quote_followup import invoice_owner, pending_documents
    pending = pending_documents(job) if review is None else review
    if "estimate" in pending:
        yield "estimate", job.get("quote_assigned_to")
    if "invoice" in pending and job.get("kind") != "sales_lead":
        yield "invoice", invoice_owner(job)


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
    from app.routers.pds_scheduling import _people
    from app.services.job_history import editor_fields
    _document_office(request)
    changes = {}
    if data.employee_id is not None:
        people = _people(request)
        person = next((p for p in eligible(people) if p["id"] == data.employee_id), None)
        if not person:
            raise HTTPException(422, "Choose a current office employee.")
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
        from app.services.pds_job_pages import review_jobs
        current = review_jobs(request, {job["status"]: [job]})
        owners = dict(document_work(job, current[0]["review_documents"] if current else ()))
        if data.kind not in owners or job.get("status") != data.previous_status or (owners[data.kind] or "") != data.previous_owner:
            raise HTTPException(409, "This to-do changed. Reopen the list to review it.")
        store.update_job(job_id, {**changes, **editor_fields(request)})
    return {"ok": True}


@router.get("/team")
def team(request: Request):
    from app.routers.pds_scheduling import _people
    _document_office(request)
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
    from app.services.pds_job_pages import review_jobs
    from collections import defaultdict
    by_status = defaultdict(list)
    for job in jobs:
        by_status[job.get("status")].append(job)
    review = {job["id"]: job["review_documents"] for job in review_jobs(request, by_status)}
    document_owners = eligible(people)
    owner_ids = {p["id"] for p in document_owners}
    shared = []
    office = {"estimate": [], "invoice": []}
    for job in jobs:
        status = job.get("status")
        for kind, assignee in document_work(job, review.get(job.get("id"), ())):
            owner_id = active_owner(assignee, people)
            task = dict(kind=kind, job_id=job.get("id"), number=job.get("job_number"), customer=job.get("customer"),
                        status=status, owner=assignee or "", address=job.get("address"),
                        description=(job.get("description") or job.get("job_notes") or "")[:240],
                        reference=job.get("estimate_number" if kind == "estimate" else "invoice_number"))
            if owner_id in owner_ids:
                tasks[owner_id].append(task)
            else:
                office[kind].append(task)
    for row in errands.listing(request)["items"]:
        group=tasks.get(row["employee_id"],shared)
        group.append({**row,"kind":"task","customer":row["title"]})
    groups = [{"employee_id":p["id"],"name":p["name"],"tasks":tasks[p["id"]]} for p in people if tasks[p["id"]]]
    groups.sort(key=lambda group: group["name"].casefold())
    from app.routers import pds_purchase_orders
    order_path, _ = pds_purchase_orders._paths(request, create=False)
    order_tasks = [dict(kind="purchase_order", po_id=po["id"], number=po.get("po_number"),
                        customer=po.get("vendor") or po.get("customer"), date=po.get("date"), job_id=po.get("job_id"))
                   for po in pds_purchase_orders._read(order_path, []) if po.get("status") == "Draft" and po.get("id")]
    if order_tasks:
        groups.append({"employee_id":"__purchase_order_review", "name":"Purchase orders to review", "tasks":order_tasks})
    for kind, items in office.items():
        if items:
            groups.append({"employee_id":f"__office_{kind}_review", "name":f"Office {kind}s to review", "tasks":items})
    return {"date":today.isoformat(),"groups":groups,"shared":shared,
            "owners":[{"id":p["id"],"name":p["name"]} for p in document_owners], "statuses":work_statuses()}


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
class DocumentRoutingSettings(BaseModel):
    enabled: bool
    invoice_owner: str = Field(max_length=160)
    specialties: dict[str, str]
    rotation: list[str] = Field(max_length=100)
    revision: int = Field(ge=0)


@router.get("/document-routing")
def read_document_routing(request: Request):
    from app.routers.pds_scheduling import _admin, _people
    from app.services import pds_document_routing as routing
    from app.services.calendar_store import DOOR_TYPES
    _admin(request)
    _document_office(request)
    people = routing.eligible(_people(request))
    store = request.app.state.calendar_store
    with file_transaction(store.path):
        settings = store._load().get("document_routing") or routing.defaults(people)
    return {"settings":settings, "doors":DOOR_TYPES,
            "staff":[{k:p[k] for k in ("id","name","role")} for p in people]}


@router.put("/document-routing")
def save_document_routing(payload: DocumentRoutingSettings, request: Request):
    from app.routers.pds_scheduling import _admin, _people
    from app.services import pds_document_routing as routing
    from app.services.calendar_store import DOOR_TYPES
    _admin(request)
    _document_office(request)
    people = routing.eligible(_people(request))
    allowed = {p["id"] for p in people}
    targets = set(payload.rotation) | set(payload.specialties.values())
    if payload.invoice_owner:
        targets.add(payload.invoice_owner)
    if targets - allowed or set(payload.specialties) - set(DOOR_TYPES) or len(set(payload.rotation)) != len(payload.rotation):
        raise HTTPException(422,"Choose a current office employee for each assignment.")
    store = request.app.state.calendar_store
    with file_transaction(store.path):
        data = store._load()
        if (data.get("document_routing") or {}).get("revision",0) != payload.revision:
            raise HTTPException(409,"Assignment settings changed. Reopen them before saving.")
        settings = {**payload.model_dump(), "revision":payload.revision+1}
        data["document_routing"] = settings
        store._save(data)
    return {"settings":settings}


@router.post("/document-routing/apply")
def assign_open_documents(request: Request):
    from app.routers.pds_scheduling import _people
    from app.services import pds_document_routing as routing
    from app.services.pds_job_pages import current_snapshot, review_jobs
    _document_office(request)
    store = request.app.state.calendar_store
    people = _people(request)
    _, _, groups = current_snapshot(request)
    work = {r["id"]:r for r in review_jobs(request, groups)}
    changed = 0
    with file_transaction(store.path):
        data = store._load()
        for job in data["jobs"]:
            pending = work.get(job.get("id"))
            if not pending or pending["status"] != job.get("status"):
                continue
            if routing.route(data, job, people, pending["review_documents"]):
                changed += 1
        if changed:
            store._save(data)
    return {"assigned":changed}
