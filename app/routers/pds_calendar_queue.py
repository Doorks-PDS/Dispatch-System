"""Unplaced PDS dispatch work for the office month calendar."""
import json
import logging
from collections import defaultdict
from datetime import date, datetime
from zoneinfo import ZoneInfo
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app.routers import pds_calendar_tasks as tasks, pds_purchase_orders as purchase_orders
from app.routers.pds_scheduling import _dispatcher
from app.services.file_transaction import atomic_write_text, file_transaction
from app.services.job_history import editor_fields
from app.services.pds_visit_slot import open_work_bucket
from app.services.pds_sick_leave import office_today
from app.services.pds_open_work_value import enrich, rank

router = APIRouter(prefix="/pds-scheduling/calendar-queue", tags=["pds-scheduling"])


def queue_age(stamp, today):
    try:
        start = datetime.fromisoformat(str(stamp))
        if start.tzinfo:
            start = start.astimezone(ZoneInfo("America/Los_Angeles"))
        return max(0, (today - start.date()).days)
    except ValueError:
        return None


def queue_items(request):
    _dispatcher(request)
    rows, sources = [], []
    current_day = office_today()
    jobs = request.app.state.calendar_store.list_jobs()
    for job in jobs:
        bucket = open_work_bucket(job)
        if bucket:
            sources.append(job)
            entered = job.get("open_work_since") or job.get("created_at")
            if not job.get("open_work_since"):
                for change in job.get("status_history") or []:
                    if isinstance(change, dict) and change.get("from") not in {"Dispatch","New","Sales Lead","Parts on Order"} and change.get("to") in {"Dispatch","New","Sales Lead","Parts on Order"}:
                        entered = change.get("changed_at") or entered
            rows.append(dict(age_days=queue_age(entered, current_day), open_since=entered, bucket=bucket, created_at=job.get("created_at"), id=job["id"], kind=job.get("kind","dispatch"), title=job.get("customer") or "Unnamed customer",
                             number=job.get("job_number", ""), address=job.get("address", ""),
                             contact=job.get("contact") or job.get("contact_name") or "", description=(job.get("description") or job.get("job_notes") or "")[:500],
                             status=job.get("status"), estimate=job.get("estimate_number") or job.get("sent_quote_number") or "",
                             sent_estimate=job.get("sent_quote_number") or "", invoice=job.get("invoice_number") or "",
                             customer_po=job.get("po_number") or "", previous=job.get("date", ""), revision=0))
    from app.services.pds_ticket_phones import card_phone_fields
    callbacks = card_phone_fields(request, sources)
    for row in rows:
        row.update(callbacks.get(row["id"], {}))
    today = current_day.isoformat()
    for task in tasks.read(tasks.path_for(request)).values():
        if task.get("done") or task.get("deleted"):
            continue
        day = next(tasks.open_dates(task), None)
        if day is None or day >= today:
            continue
        rows.append(dict(bucket="task", age_days=max(0,(current_day-date.fromisoformat(day)).days-1) if day else queue_age(task.get("created_at"),current_day), created_at=task.get("created_at"), id=task["id"], kind="task",
                         title=task["title"], number=task.get("job_number", ""), address="", previous=day,
                         revision=task["revision"], task=tasks.view(task,day)))
    enrich(request, jobs, rows)
    return sorted(rows, key=rank)


def searchable_text(row):
    base = " ".join(str(row.get(key) or "") for key in
                    ("title", "number", "address", "estimate", "sent_estimate", "invoice", "customer_po", "kind", "contact", "phone", "cell_phone")).casefold().replace("_", " ")
    return " ".join([base, *[n.casefold() for n in row.get("supplier_pos", [])]])


@router.get("")
def listing(request: Request, q: str = Query("", max_length=150),
            kind: Literal["dispatch", "sales_lead", "parts_on_order", "task"] | None = None,
            offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100)):
    words = q.casefold().lstrip("#").split()
    rows = []
    candidates = queue_items(request)
    orders_by_job = defaultdict(list)
    if kind != "task":
        records_path, _ = purchase_orders._paths(request, create=False)
        try:
            records = purchase_orders._read(records_path, [])
            from app.services.pds_shipment_tracking import attach_to_jobs
            attach_to_jobs(request, candidates, records)
            for order in records if isinstance(records, list) else []:
                if not isinstance(order, dict):
                    continue
                job_id, number = order.get("job_id"), order.get("po_number")
                if isinstance(job_id, str) and isinstance(number, str) and number and number not in orders_by_job[job_id]:
                    orders_by_job[job_id].append(number)
        except (OSError, ValueError):
            logging.getLogger(__name__).warning("Supplier PO references unavailable for the calendar queue")
    for row in candidates:
        if row["kind"] != "task":
            row["supplier_pos"] = orders_by_job.get(row["id"], [])
        if kind and row["bucket"] != kind:
            continue
        text = searchable_text(row)
        if all(word in text for word in words):
            rows.append(row)
    return {"total": len(rows), "items": rows[offset:offset+limit]}


class Placement(BaseModel):
    kind: Literal["dispatch","sales_lead","task"]
    expected_status: str | None = None
    day: date
    expected_ticket: tuple[str, str, str] | None = None
    previous: str = Field(default="", max_length=10)
    revision: int = Field(default=0,ge=0)


@router.put("/{record_id}")
def place(record_id: str, data: Placement, request: Request):
    _dispatcher(request)
    day = data.day.isoformat()
    if data.kind == "task":
        path = tasks.path_for(request)
        with file_transaction(path):
            rows = tasks.read(path)
            row = rows.get(record_id)
            if not row or row.get("deleted") or row.get("done"):
                raise HTTPException(409,"This task is no longer open.")
            if not (row.get("repeat_months") or row.get("repeat_days")) and row.get("date")==day and row["revision"]==data.revision+1:
                return {"day":day}
            if ((row.get("date") or "") != data.previous or (row.get("repeat_months") or row.get("repeat_days")) or row["revision"] != data.revision
                    or data.previous >= office_today().isoformat()):
                raise HTTPException(409,"This task changed. Refresh the queue.")
            row.update(date=day,revision=row["revision"]+1)
            atomic_write_text(path,json.dumps(rows))
    else:
        try:
            request.app.state.calendar_store.place_queue_ticket(record_id, data.previous, day, editor_fields(request), data.kind, data.expected_ticket, data.expected_status)
        except KeyError as exc:
            raise HTTPException(404,"Ticket no longer available.") from exc
        except ValueError as exc:
            raise HTTPException(409,str(exc)) from exc
    return {"day":day}

@router.post("/{record_id}/reopen")
def reopen(record_id: str, request: Request):
    _dispatcher(request)
    try:
        return request.app.state.calendar_store.reopen_parts_ticket(record_id, editor_fields(request))
    except (KeyError, ValueError) as exc:
        raise HTTPException(409, "This ticket changed. Refresh Open work.") from exc


class Unplace(BaseModel):
    previous: date
    status: str
    updated_at: str = ""


@router.post("/{record_id}/unplace")
def move_to_open_work(record_id: str, data: Unplace, request: Request):
    _dispatcher(request)
    try:
        job = request.app.state.calendar_store.move_to_open_work(
            record_id, data.previous.isoformat(), data.status, data.updated_at, editor_fields(request))
    except KeyError as exc:
        raise HTTPException(404, "Ticket no longer available.") from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"job":job}
