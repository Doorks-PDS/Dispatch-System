"""Personal PDS reminders and the office assignment log."""
import json
from calendar import monthrange
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app.routers import pds_calendar_tasks as tasks
from app.routers.pds_scheduling import _identity, _people, _person, _current_employee_id
from app.services.file_transaction import atomic_write_text, file_transaction

router = APIRouter(prefix="/reminders")
PACIFIC = ZoneInfo("America/Los_Angeles")
OFFICE = {"office", "office_admin"}
Frequency = Literal["once", "daily", "weekdays", "weekly", "monthly"]


def now():
    return datetime.now(timezone.utc)


def stamp(value):
    return value.astimezone(timezone.utc).isoformat(timespec="seconds")


def local_clock(day, clock):
    wall = datetime.combine(day, clock.replace(tzinfo=None))
    local = wall.replace(tzinfo=PACIFIC)
    if local.astimezone(timezone.utc).astimezone(PACIFIC).replace(tzinfo=None) != wall:
        raise ValueError("That time falls in the spring clock change. Choose another time.")
    return local


class NewReminder(BaseModel):
    id: UUID
    title: str = Field(min_length=1, max_length=700)
    recipient: str = Field(default="", max_length=100)
    day: date | None = None
    clock: time | None = None
    frequency: Frequency = "once"


class Decision(BaseModel):
    action: Literal["acknowledge", "hour", "day"]
    revision: int = Field(ge=1)


def path_for(request):
    return Path(request.app.state.data_dir) / "pds_staff_reminders.json"


def public(row, moment):
    due = not row["closed"] and row["due"] <= stamp(moment)
    last = row["history"][-1]["action"]
    status = "Acknowledged" if row["closed"] else "Due" if due else "Snoozed" if last in ("hour", "day") else "Scheduled"
    return {**row, "status": status}


def next_occurrence(row, moment):
    origin = datetime.fromisoformat(row["anchor"]).astimezone(PACIFIC)
    today = moment.astimezone(PACIFIC).date()
    day = max(today, datetime.fromisoformat(row["scheduled"]).astimezone(PACIFIC).date() + timedelta(days=1))
    while True:
        delta = (day - origin.date()).days
        mode = row["frequency"]
        matches = (mode == "daily" or mode == "weekdays" and day.weekday() < 5
                   or mode == "weekly" and delta % 7 == 0
                   or mode == "monthly" and day.day == min(origin.day, monthrange(day.year, day.month)[1]))
        if matches:
            # The clock change moves a nonexistent wall time forward one hour.
            candidate = datetime.combine(day, origin.time(), PACIFIC).astimezone(timezone.utc)
            if candidate > moment:
                return stamp(candidate)
        day += timedelta(days=1)


def make(request, data, references=()):
    user, role = _identity(request)
    uid = str(user["id"])
    assignee = user.get("name") or user.get("username") or uid
    recipient = uid
    if data.recipient:
        if role not in OFFICE and data.recipient != _current_employee_id(request, user):
            raise HTTPException(403, "Office access is required to assign another employee.")
        person = _person(request, data.recipient)
        recipient, assignee = person["login_user_id"], person["name"]
    if bool(data.day) != bool(data.clock):
        raise HTTPException(422, "Choose both a date and a Pacific time.")
    moment = now()
    try:
        first = local_clock(data.day, data.clock) if data.day else moment
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if data.frequency == "weekdays" and first.astimezone(PACIFIC).weekday() >= 5:
        first = first.astimezone(PACIFIC)
        first += timedelta(days=7-first.weekday())
    title = data.title.strip()
    if not title:
        raise HTTPException(422, "Enter a reminder.")
    key = str(data.id)
    path = path_for(request)
    with file_transaction(path):
        rows = tasks.read(path)
        old = rows.get(key)
        if old:
            if old["creator_id"] == uid and (old["title"],old["recipient_id"],old["frequency"],old.get("requested")) == (title,recipient,data.frequency,str(data.day or "")+" "+str(data.clock or "")):
                return public(old, moment)
            raise HTTPException(409, "This reminder ID is in use.")
        row = dict(id=key, title=title, recipient_id=recipient, assignee=assignee, creator_id=uid,
                   creator=user.get("name") or user.get("username") or uid,
                   frequency=data.frequency, requested=str(data.day or "")+" "+str(data.clock or ""),
                   due=stamp(first), anchor=stamp(first), scheduled=stamp(first), closed=False,
                   revision=1, references=list(references),
                   history=[dict(action="created", at=stamp(moment), actor=uid, due=stamp(first))])
        rows[key] = row
        atomic_write_text(path, json.dumps(rows))
    return public(row, moment)


@router.post("")
def create(data: NewReminder, request: Request):
    return make(request, data)


@router.get("/due")
def due(request: Request):
    user, _ = _identity(request)
    moment = stamp(now())
    items = [r for r in tasks.read(path_for(request)).values()
             if r["recipient_id"] == str(user["id"]) and not r["closed"] and r["due"] <= moment]
    return {"items": sorted(items, key=lambda r: (r["due"], r["id"]))}


@router.get("")
def assignments(request: Request):
    user, role = _identity(request)
    office = role in OFFICE
    staff = _people(request) if office else []
    employee = "" if office else _current_employee_id(request,user)
    moment = now()
    items = [public(r, moment) for r in tasks.read(path_for(request)).values()
             if office or r["recipient_id"] == str(user["id"])]
    errands = [r for r in tasks.read(tasks.path_for(request)).values()
               if not r.get("deleted") and (office or r["employee_id"] == employee)]
    for task in errands:
        if not task["done"] and (task.get("repeat_months") or task.get("repeat_days")):
            task["next_date"] = next(tasks.open_dates(task), "")
    return {"office": office, "staff": [{"id": p["id"], "name": p["name"]} for p in staff],
            "items": sorted(items, key=lambda r: (r["closed"], r["due"])), "tasks": errands}


@router.post("/{key}/respond")
def respond(key: UUID, data: Decision, request: Request):
    user, _ = _identity(request)
    path = path_for(request)
    moment = now()
    with file_transaction(path):
        rows = tasks.read(path)
        row = rows.get(str(key))
        if not row or row["recipient_id"] != str(user["id"]):
            raise HTTPException(404, "Reminder unavailable.")
        if row["revision"] != data.revision:
            raise HTTPException(409, "This reminder changed on another screen.")
        if row["closed"] or row["due"] > stamp(moment):
            raise HTTPException(409, "This reminder is no longer due.")
        if data.action == "acknowledge":
            if row["frequency"] == "once":
                row["closed"] = True
            else:
                row["due"] = row["scheduled"] = next_occurrence(row, moment)
        else:
            later = moment + timedelta(hours=1) if data.action == "hour" else moment.astimezone(PACIFIC) + timedelta(days=1)
            row["due"] = stamp(later)
        row["revision"] += 1
        row["history"].append(dict(action=data.action, at=stamp(moment), actor=str(user["id"]), due=row["due"]))
        atomic_write_text(path, json.dumps(rows))
    return public(row, moment)
