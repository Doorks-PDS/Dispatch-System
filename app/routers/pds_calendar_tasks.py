"""Dated, assignable office errands on the PDS calendar."""
import json
from calendar import monthrange
from datetime import date, timedelta
from datetime import date as CalendarDate
from pathlib import Path
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app.routers.pds_scheduling import _current_employee_id, _dispatcher, _identity, _person
from app.services.file_transaction import atomic_write_text, file_transaction
from app.services.pds_job_visibility import visible_job, visible_jobs
from app.services.pds_roles import can_view_prices

router = APIRouter(prefix="/tasks")


def path_for(request):
    return Path(request.app.state.data_dir) / "pds_calendar_tasks.json"


def read(path):
    if not path.exists():
        return {}
    try:
        rows = json.loads(path.read_text())
        if not isinstance(rows, dict):
            raise ValueError
        return rows
    except (OSError, ValueError) as exc:
        raise HTTPException(503, "Calendar tasks could not be loaded.") from exc


class TaskEdit(BaseModel):
    id: UUID
    date: CalendarDate | None
    title: str = Field(min_length=1, max_length=160)
    notes: str = Field(default="", max_length=1600)
    employee_id: str = ""
    revision: int = Field(default=0, ge=0)
    time: str = Field(default="", pattern=r"^(?:(?:[01]\d|2[0-3]):[0-5]\d)?$")
    stop_order: int | None = Field(default=None, ge=1, le=99)
    repeat_months: int = Field(default=0, ge=0, le=120)
    until: date | None = None
    repeat_days: int = Field(default=0, ge=0, le=365)
    po_number: str = Field(default="", max_length=60)
    job_number: str = Field(default="", max_length=60)


def occurrence(anchor, interval, index):
    """Always use the original day. A February adjustment must not shift March."""
    month = anchor.month - 1 + interval * index
    year = anchor.year + month // 12
    if year > 9999:
        return None
    month = month % 12 + 1
    return date(year, month, min(anchor.day, monthrange(year, month)[1]))


def open_dates(row, start=None, end=None):
    if not row.get("date"):
        if start is None and end is None:
            yield ""
        return
    anchor = date.fromisoformat(row["date"])
    interval = row.get("repeat_months", 0)
    until = date.fromisoformat(row["until"]) if row.get("until") else None
    index = 0
    if start and interval:
        index = max(0, ((start.year-anchor.year)*12 + start.month-anchor.month)//interval)
    days = row.get("repeat_days", 0)
    if days and start:
        index = max(0,(start-anchor).days//days)
    while True:
        if days and index*days > (date.max-anchor).days:
            break
        day = anchor + timedelta(days=index*days) if days else occurrence(anchor,interval,index)
        if day is None:
            break
        if (end and day > end) or (until and day > until):
            break
        if (not start or day >= start) and day.isoformat() not in row.get("completed_dates", {}):
            yield day.isoformat()
            if not start:
                break
        if not (interval or days):
            break
        index += 1


def view(row, day):
    public = {k:v for k,v in row.items() if k!="completed_dates"}
    public["date"] = row.get("date") or ""
    if row.get("repeat_months") or row.get("repeat_days"):
        public.update(series_start=row["date"], date=day)
    return public


@router.get("")
def listing(request: Request, mine: bool = False, date_from: date | None = None, date_to: date | None = None):
    user, role = _identity(request)
    all_staff = not mine and can_view_prices(request, role)
    employee = "" if all_staff else _current_employee_id(request,user)
    if bool(date_from) != bool(date_to) or (date_from and not 0 <= (date_to-date_from).days <= 366):
        raise HTTPException(422,"Select a calendar window of up to one year.")
    rows = [view(r,day) for r in read(path_for(request)).values()
            if not r.get("deleted") and not r["done"] and (all_staff or r["employee_id"] == employee)
            for day in open_dates(r,date_from,date_to)]
    return {"items": sorted(visible_jobs(request, rows),key=lambda r:(r["date"],r["title"],r["id"]))}


@router.post("")
def save(data: TaskEdit, request: Request):
    _dispatcher(request)
    person = _person(request,data.employee_id) if data.employee_id else {}
    title = data.title.strip()
    if not title:
        raise HTTPException(422,"Enter a task title.")
    path = path_for(request)
    key = str(data.id)
    with file_transaction(path):
        rows = read(path)
        old = rows.get(key,{})
        if old.get("deleted"):
            raise HTTPException(409, "This task was deleted.")
        supplied = data.model_fields_set
        interval = data.repeat_months if "repeat_months" in supplied else old.get("repeat_months", 0)
        days = data.repeat_days if "repeat_days" in supplied else old.get("repeat_days",0)
        if interval and days:
            raise HTTPException(422,"Choose one repeat interval.")
        repeats = interval or days
        until = data.until.isoformat() if data.until else None
        if repeats and "until" not in supplied:
            until = old.get("until")
        if repeats and not data.date:
            raise HTTPException(422,"Choose a start date for a recurring task.")
        day = data.date.isoformat() if data.date else ""
        if until and (not repeats or until < day):
            raise HTTPException(422,"The end date must be on or after the recurring task's start.")
        job_number = data.job_number.strip() if "job_number" in supplied else old.get("job_number", "")
        content = dict(id=key, title=title, date=day, notes=data.notes.strip(),
                       employee_id=data.employee_id, assignee=person.get("name",""))
        if old and "employee_id" not in supplied:
            content.update(employee_id=old.get("employee_id",""), assignee=old.get("assignee",""))
        if old and "notes" not in supplied:
            content["notes"]=old.get("notes","")
        if "time" in data.model_fields_set or old.get("time"):
            content["time"]=data.time if "time" in data.model_fields_set else old["time"]
            if content["time"] and not data.date:
                raise HTTPException(422, "Choose a date for the task time.")
        if "stop_order" in data.model_fields_set or "stop_order" in old:
            content["stop_order"] = data.stop_order if "stop_order" in data.model_fields_set else old["stop_order"]
        if days or old.get("repeat_days"):
            content.update(repeat_days=days, until=until)
        if interval or old.get("repeat_months"):
            content.update(repeat_months=interval, until=until)
        po_number = data.po_number.strip() if "po_number" in supplied else old.get("po_number","")
        if po_number:
            from app.routers.pds_purchase_orders import _paths, _read
            matches = [p for p in _read(_paths(request,create=False)[0],[]) if str(p.get("po_number","")).casefold() == po_number.casefold()]
            if len(matches) != 1:
                raise HTTPException(422,"Choose an existing PDS purchase order.")
            po = matches[0]
            linked = request.app.state.calendar_store.get_job(po["job_id"]) if po.get("job_id") else {}
            number = str((linked or {}).get("job_number") or po.get("work_order_number") or po.get("work_order") or "").strip()
            if job_number and number and number.casefold() != job_number.casefold():
                raise HTTPException(422,"The purchase order belongs to a different job.")
            job_number = job_number or number
            content.update(po_number=po["po_number"],po_id=po["id"])
        if old.get("slips"):
            if content.get("po_id") != old.get("po_id"):
                raise HTTPException(409,"The purchase order already has pickup paperwork on this task.")
            content["slips"] = old["slips"]
        if job_number or old.get("job_number"):
            content["job_number"]=job_number
            if old.get("job_id") and old.get("job_number")==content["job_number"]:
                content["job_id"]=old["job_id"]
            elif content["job_number"]:
                store=getattr(request.app.state,"calendar_store",None)
                matches=[j for j in store.list_jobs() if j.get("job_number")==content["job_number"]] if store else []
                if len(matches)==1:
                    content["job_id"]=matches[0]["id"]
        if old.get("completed_dates") and (old["date"] != content["date"] or not repeats):
            raise HTTPException(409,"Keep this series start date and use an end date to stop future reminders.")
        if old.get("done"):
            raise HTTPException(409,"This task was completed.")
        if old and all(old.get(k)==v for k,v in content.items()):
            return view(old, old["date"])
        if old.get("revision",0) != data.revision:
            raise HTTPException(409,"This task changed. Reopen it to edit.")
        rows[key] = dict(content, done=False, revision=data.revision+1)
        if old.get("completed_dates"):
            rows[key]["completed_dates"]=old["completed_dates"]
        atomic_write_text(path,json.dumps(rows))
        return view(rows[key],rows[key]["date"])


@router.post("/{key}/complete")
def complete(key: UUID, revision: int, request: Request, on: date | None = None):
    user, role = _identity(request)
    path = path_for(request)
    with file_transaction(path):
        rows = read(path)
        row = rows.get(str(key))
        if not row or row.get("deleted") or (not can_view_prices(request, role) and row["employee_id"] != _current_employee_id(request,user)):
            raise HTTPException(404,"Task unavailable.")
        if row.get("repeat_months") or row.get("repeat_days"):
            if not on:
                raise HTTPException(422,"Choose which occurrence to complete.")
            day=on.isoformat()
            if day in row.get("completed_dates",{}):
                return visible_job(request, dict(view(row,day),done=True))
            if row["revision"] != revision:
                raise HTTPException(409,"This series changed. Reopen the reminder.")
            if day not in open_dates(row,on,on):
                raise HTTPException(409,"This reminder is no longer scheduled on that date.")
            row.setdefault("completed_dates",{})[day]=user["id"]
            row["revision"]+=1
            atomic_write_text(path,json.dumps(rows))
            return visible_job(request, dict(view(row,day),done=True))
        if row["done"]:
            return visible_job(request, row)
        if row["revision"] != revision:
            raise HTTPException(409,"This task changed. Reopen it before completing it.")
        row.update(done=True, revision=revision+1, completed_by=user["id"])
        atomic_write_text(path,json.dumps(rows))
        return visible_job(request, row)


@router.post("/{key}/delete")
def delete_task(key: UUID, revision: int, request: Request):
    _dispatcher(request)
    user, _ = _identity(request)
    path = path_for(request)
    with file_transaction(path):
        rows = read(path)
        row = rows.get(str(key))
        if not row:
            raise HTTPException(404, "Task unavailable.")
        if not row.get("deleted"):
            if row["revision"] != revision or row["done"]:
                raise HTTPException(409, "This task changed. Reopen it before deleting.")
            row.update(deleted=True, done=True, revision=revision+1, deleted_by=user["id"])
            atomic_write_text(path, json.dumps(rows))
    return {"ok": True}
