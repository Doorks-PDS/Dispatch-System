"""Unplaced PDS dispatch work for the office month calendar."""
import json
from datetime import date
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app.routers import pds_calendar_tasks as tasks
from app.routers.pds_scheduling import _dispatcher
from app.services.file_transaction import atomic_write_text, file_transaction
from app.services.job_history import editor_fields
from app.services.pds_visit_slot import awaits_calendar_date

router = APIRouter(prefix="/pds-scheduling/calendar-queue", tags=["pds-scheduling"])


def queue_items(request):
    _dispatcher(request)
    rows = []
    for job in request.app.state.calendar_store.list_jobs():
        if awaits_calendar_date(job):
            rows.append(dict(id=job["id"], kind=job.get("kind","dispatch"), title=job.get("customer") or "Unnamed customer",
                             number=job.get("job_number", ""), address=job.get("address", ""),
                             status=job.get("status"), estimate=job.get("estimate_number") or job.get("sent_quote_number") or "",
                             sent_estimate=job.get("sent_quote_number") or "", invoice=job.get("invoice_number") or "",
                             customer_po=job.get("po_number") or "", previous=job.get("date", ""), revision=0))
    for task in tasks.read(tasks.path_for(request)).values():
        if not (task.get("date") or task.get("repeat_months") or task.get("done") or task.get("deleted")):
            rows.append(dict(id=task["id"], kind="task", title=task["title"], number=task.get("job_number", ""),
                             address="", previous="", revision=task["revision"], task=tasks.view(task,"")))
    return sorted(rows, key=lambda r:(r["previous"] or "9999", r["title"].casefold(), r["id"]))


def searchable_text(row):
    return " ".join(str(row.get(key) or "") for key in
                    ("title", "number", "address", "estimate", "sent_estimate", "invoice", "customer_po", "kind")).casefold().replace("_", " ")


@router.get("")
def listing(request: Request, q: str = Query("", max_length=150),
            kind: Literal["dispatch", "sales_lead", "task"] | None = None,
            offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100)):
    words = q.casefold().lstrip("#").split()
    rows = []
    for row in queue_items(request):
        if kind and row["kind"] != kind:
            continue
        text = searchable_text(row)
        if all(word in text for word in words):
            rows.append(row)
    return {"total": len(rows), "items": rows[offset:offset+limit]}


class Placement(BaseModel):
    kind: Literal["dispatch","sales_lead","task"]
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
            if not row.get("repeat_months") and row.get("date")==day and row["revision"]==data.revision+1:
                return {"day":day}
            if row.get("date") or row.get("repeat_months") or row["revision"]!=data.revision:
                raise HTTPException(409,"This task changed. Refresh the queue.")
            row.update(date=day,revision=row["revision"]+1)
            atomic_write_text(path,json.dumps(rows))
    else:
        try:
            request.app.state.calendar_store.place_queue_ticket(record_id, data.previous, day, editor_fields(request), data.kind, data.expected_ticket)
        except KeyError as exc:
            raise HTTPException(404,"Ticket no longer available.") from exc
        except ValueError as exc:
            raise HTTPException(409,str(exc)) from exc
    return {"day":day}
