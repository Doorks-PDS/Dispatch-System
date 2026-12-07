import csv
import io
from datetime import date
from decimal import Decimal

import pytest
from fastapi import HTTPException

from app.services import pds_payroll as pay
from app.services.pds_daily_hours import allocate
from app.services.shared_settings_store import SharedSettingsStore


def card(**changes):
    return dict({"id": "a", "date": "2026-12-07", "technician_name": "Taylor", "start_time": "08:00",
                 "end_time": "21:00", "supervisor_approved": True, "double_time_mode":"ca_daily"}, **changes)


first = dict(lunch_taken=True, lunch_start="12:00", lunch_end="12:30")
second = dict(second_meal="taken", second_meal_start="17:00", second_meal_end="17:30")


@pytest.mark.parametrize("extra,worked,dt,note,review", [
    ({}, 13, 1, "Second meal unrecorded", True),
    (first, 12.5, .5, "Second meal unrecorded", True),
    ({**first, **second}, 12, 0, "Second meal recorded", False),
    ({**first, "end_time":"20:30", "second_meal":"waived"}, 12, 0, "waiver reported", False),
    ({**first, "second_meal":"waived"}, 12.5, .5, "waiver needs review", True),
    ({"end_time":"20:00", "second_meal":"waived"}, 12, 0, "waiver needs review", True),
    ({"end_time":"18:00"}, 10, 0, "", False),
    ({**first,"end_time":"18:31"}, 10.02, 0, "Second meal unrecorded", True),
    ({**first, **second, "second_meal_end":"17:20"}, 12.17, .17, "under 30 min", True),
    ({**first, **second, "second_meal_start":"19:00","second_meal_end":"19:30"}, 12, 0, "late", True),
    ({**first,"second_meal":"paid"}, 12.5, .5, "on duty", True),
    ({**first,"second_meal":"missed"}, 12.5, .5, "missed", True),
])
def test_meal_and_double_time(extra, worked, dt, note, review):
    row, = allocate([card(**extra)])
    assert row["workday_hours"] == worked
    assert row["double_time_hours"] == dt
    assert note in row["meal_note"] and row["meal_review"] is review


def test_split_day_and_manual_override():
    rows = allocate([card(id="b", start_time="14:00"), card(end_time="14:00")])
    assert [r["double_time_hours"] for r in rows] == [0,1]
    assert rows[1]["second_meal_due"]
    r, = allocate([card(double_time_mode="manual", double_time_hours=0)])
    assert r["double_time_hours"] == 0 and r["suggested_double_time_hours"] == 1
    r, = allocate([card(double_time_hours=2, double_time_mode=None)])
    assert r["double_time_hours"] == 2
    r, = allocate([card(**first,second_meal="taken",second_meal_start="12:15",second_meal_end="12:45")])
    assert r["hours_review"] and r["worked_hours"] == 12.5


def settings():
    return {"rollup_profiles": {"Taylor":{"wage":20,"wage_history":[{"effective_month":"2027-01","wage":25}]}},
            "pto_bank":{"Taylor":9},"payroll_history":{"Taylor":{"accrual":[{"date":"2026-12-01","value":2.5}]}}}


def calc(cards, data=None, leave=(), start="2026-12-01", end="2027-01-15", today="2026-12-20"):
    return pay.person_report("Taylor", cards, leave, [], data if data is not None else settings(), start, end, today)


def test_rates_gross_pending_pto_and_csv_reconcile():
    cards=[card(**first),card(id="jan",date="2027-01-02",end_time="16:00",supervisor_approved=False),
           card(id="pto",date="2026-12-08",start_time="",end_time="",use_pto=True,pto_hours=4)]
    row=calc(cards,leave=[dict(start_date="2026-12-08",status="approved",use_pto=True,pto_hours=4)])
    t=row["totals"]
    assert (t["regular"],t["ot"],t["dt"],t["pto"])==(16,4,Decimal(".5"),4)
    assert t["gross"]==580 and t["pending"]==1
    assert t["accrued"]==5 and t["used"]==4 and t["balance"]==10
    second_employee=calc([card(end_time="16:00")])
    second_employee["name"]="Riley, K."
    people=[row,second_employee]
    result=dict(people=people,start="2026-12-01",end="2027-01-15",totals=pay.total(p["totals"] for p in people))
    def rows(employee=None):
        return list(csv.DictReader(io.StringIO(pay.export(result, employee).lstrip("\ufeff"))))
    crew=rows()
    assert [r["Line"] for r in crew]==["Employee total","Employee total","Company total"]
    assert crew[1]["Employee"]=="Riley, K." and Decimal(crew[-1]["Gross pay"])==740
    individual=rows("Taylor")
    assert individual[-1]["Line"]=="Employee total" and individual[-1]["Gross pay"]==crew[0]["Gross pay"]
    assert sum(Decimal(r["Gross pay"]) for r in individual if r["Line"]=="Day")==580
    assert next(r for r in individual if r["Line"]=="Timecard")["Start"]=="08:00"


def test_wage_history_conflicts_and_repeatable_accrual(tmp_path, monkeypatch):
    monkeypatch.setattr(pay,"office_today",lambda:date(2026,12,7))
    store=SharedSettingsStore(tmp_path)
    store.update_all({"rollup_profiles":{"Taylor":{"wage":20}}})
    initial=pay.revision(store.get_all(),"Taylor")
    actor={"id":"office-1","name":"Taylor Office"}
    with pytest.raises(HTTPException):
        pay.change_setting(store,"Taylor","wage","2027-01-01",Decimal(28),initial,actor=actor)
    pay.change_setting(store,"Taylor","wage","2027-01-01",Decimal(28),initial,actor=actor,reason="Annual raise")
    with pytest.raises(HTTPException) as exc:
        pay.change_setting(store,"Taylor","wage","2027-01-01",Decimal(29),initial)
    assert exc.value.status_code==409
    store=SharedSettingsStore(tmp_path)
    data=store.get_all()
    audit,=data["payroll_history"]["Taylor"]["wage_changes"]
    assert (audit["previous_wage"],audit["wage"],audit["reason"],audit["actor_id"],audit["source"])==(20,28,"Annual raise","office-1","payroll")
    assert pay.hourly(data["rollup_profiles"]["Taylor"],"2026-12-07")==20
    assert pay.hourly(data["rollup_profiles"]["Taylor"],"2027-01-01")==28
    pay.change_setting(store,"Taylor","accrual","2026-12-01",Decimal(3),pay.revision(data,"Taylor"))
    paid=store.get_all()
    assert calc([],paid)["totals"]["accrued"]==6==calc([],paid)["totals"]["accrued"]
    assert calc([],paid,today="2026-12-07")["totals"]["accrued"]==3


def test_missing_wage_and_workweek_review_cross_report_boundary():
    cards=[card(date=f"2026-12-{n:02}",end_time="16:00") for n in range(1,8)]
    row=calc(cards,{},start="2026-12-07",end="2026-12-07")
    assert row["totals"]["week_review"]==1 and row["totals"]["unpriced"]==1
    result={"start":"2026-12-07","end":"2026-12-07","people":[row],"totals":row["totals"]}
    csvrow=next(csv.DictReader(io.StringIO(pay.export(result).lstrip("\ufeff"))))
    assert csvrow["Gross pay"]=="" and csvrow["Days missing wage"]=="1"


def test_report_reads_do_not_rewrite_legacy_records(tmp_path):
    import json
    from types import SimpleNamespace
    from fastapi import Response
    from app.routers.pds_office_reports import rollup_month
    from app.services.calendar_store import CalendarStore
    from app.services.timecards_store import TimeCardsStore
    from app.services.timeoff_store import TimeOffStore
    calendar=CalendarStore(tmp_path)
    cards=TimeCardsStore(tmp_path)
    leave=TimeOffStore(tmp_path)
    settings=SharedSettingsStore(tmp_path)
    original=card(double_time_mode=None,double_time_hours=0)
    original.pop("double_time_mode")
    cards.path.write_text(json.dumps({"items":[original],"custom":"sentinel"}))
    settings.path.write_text(json.dumps({"rollup_profiles":{"Taylor":{"wage":20,"custom":"old"}},"custom":"keep"}))
    paths=[calendar.path,cards.path,leave.path,settings.path]
    initial=[p.read_bytes() for p in paths]
    state=SimpleNamespace(shared_settings_store=settings,calendar_store=calendar,timecards_store=cards,timeoff_store=leave,
                          employees_store=SimpleNamespace(list=lambda:[]))
    req=SimpleNamespace(app=SimpleNamespace(state=state),session={"active_platform":"pds","pds_office_report_user":"u"},
                        state=SimpleNamespace(auth_role="office",auth_user={"id":"u"}))
    rollup_month(req,Response(),"2026-12")
    report=pay.report(req,date(2026,12,1),date(2026,12,15))
    pay.export(report)
    source=report["people"][0]["days"][0]["cards"][0]
    assert source["double_time_hours"]==0 and source["suggested_double_time_hours"]==1
    assert [p.read_bytes() for p in paths] == initial


def test_approved_pto_request_persists_and_does_not_pay_twice_across_periods(tmp_path):
    from app.services.timeoff_store import TimeOffStore
    store=TimeOffStore(tmp_path)
    request=store.create_item({"employee_name":"Taylor","start_date":"2026-12-15","end_date":"2026-12-16",
                               "status":"pending","use_pto":True,"pto_hours":8})
    assert calc([],leave=[request],end="2026-12-15")["totals"]["pto"] == 0
    approved=store.update_item(request["id"],{"status":"approved"})
    assert approved["use_pto"] and approved["pto_hours"]==8
    paid=card(date="2026-12-16",start_time="",end_time="",use_pto=True,pto_hours=8)
    assert calc([paid],leave=[approved],end="2026-12-15")["totals"]["pto"]==0
    assert calc([paid],leave=[approved],start="2026-12-16")["totals"]["pto"]==8
