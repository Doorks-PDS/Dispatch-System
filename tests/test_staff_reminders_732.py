from datetime import date, datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from app.routers import pds_staff_reminders as reminders, pds_calendar_tasks as tasks
from app.services.pds_reminder_chat import timing


def request(path):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(data_dir=path)),
                           state=SimpleNamespace(auth_user={"id":"field","name":"Fixture"},auth_role="tech"),
                           session={"active_platform":"pds"})


def test_monthly_ack_skips_overdue_occurrences_and_retains_month_end(tmp_path,monkeypatch):
    req=request(tmp_path)
    current=datetime(2026,1,31,17,tzinfo=timezone.utc)
    monkeypatch.setattr(reminders,"now",lambda:current)
    data=reminders.NewReminder(id=uuid4(),title="Send report",day=date(2026,1,31),clock="08:00",frequency="monthly")
    entry=reminders.make(req,data)
    assert reminders.make(req,data)==entry
    later=reminders.respond(data.id,reminders.Decision(action="day",revision=1),req)
    assert later["status"]=="Snoozed"
    with pytest.raises(HTTPException) as exc:
        reminders.respond(data.id,reminders.Decision(action="acknowledge",revision=1),req)
    assert exc.value.status_code==409
    current=datetime(2026,3,8,18,tzinfo=timezone.utc)
    result=reminders.respond(data.id,reminders.Decision(action="acknowledge",revision=2),req)
    assert result["due"]=="2026-03-31T15:00:00+00:00"
    assert len(result["history"])==3


def test_weekday_and_midnight_boundary():
    fields={}
    text=timing("email AP every weekday tomorrow at 8 a.m.",fields,datetime(2026,12,9,5,tzinfo=timezone.utc))
    assert text=="email AP" and fields=={"frequency":"weekdays","day":"2026-12-09","clock":"08:00"}
    week={"anchor":"2026-12-11T16:00:00+00:00","scheduled":"2026-12-11T16:00:00+00:00","frequency":"weekdays"}
    assert reminders.next_occurrence(week,datetime(2026,12,11,17,tzinfo=timezone.utc))=="2026-12-14T16:00:00+00:00"
    with pytest.raises(ValueError):
        reminders.local_clock(date(2027,3,14),reminders.time(2,30))


def test_recurring_pickup_has_independent_completion_dates():
    start=date(2026,12,1)
    row={"date":str(start),"repeat_days":7,"until":"2026-12-22","completed_dates":{"2026-12-08":"field"}}
    assert list(tasks.open_dates(row,start,date(2026,12,31)))==["2026-12-01","2026-12-15","2026-12-22"]
    assert tasks.view(row,"2026-12-15")["series_start"]==str(start)
