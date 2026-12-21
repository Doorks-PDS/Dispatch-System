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
            "pto_bank":{"Taylor":9},"payroll_history":{"Taylor":{"opening_balance":[{"date":"2026-11-30","value":9}],"accrual":[{"date":"2026-12-01","value":2.5}]}}}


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
    pay.change_setting(store,"Taylor","opening_balance","2026-11-30",Decimal(0),pay.revision(store.get_all(),"Taylor"),actor=actor,reason="Verified closing balance")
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


def test_report_reads_do_not_rewrite_legacy_records(tmp_path,monkeypatch):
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
                          employees_store=SimpleNamespace(list=lambda:[]),
                          users_store=SimpleNamespace(list_users=lambda:[dict(id="t", name="Taylor", role="tech")]))
    req=SimpleNamespace(app=SimpleNamespace(state=state),session={"active_platform":"pds"},
                        state=SimpleNamespace(auth_role="office",auth_user={"id":"u"}))
    from report_pin_fixture import unlock_reports
    state.data_dir=tmp_path
    unlock_reports(req, monkeypatch)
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



def test_field_roster_scopes_pay_pto_and_csv():
    from types import SimpleNamespace as Store
    users = [dict(id=role, role=role, name=role.title()) for role in ("tech", "lead", "hybrid", "office", "office_admin")]
    users.extend([dict(id="former", role="tech", name="Former", active=False),
                  dict(id="departed", role="lead", name="Departed")])
    employees = [dict(id="e1", login_user_id="tech", name="Tech", role="tech"),
                 dict(id="e2", name="Unlinked", role="tech"), dict(id="e3", name="Departed", role="lead", status="terminated")]
    data = {"rollup_profiles":{"TECH":{"wage":20}, "Former":{"wage":200}},
            "pto_bank":{"tEcH":3, "Lead":10, "Office":100}, "pto_accrual_rates":{"TECH":2},
            "payroll_history":{"History only":{}}, "ot_bank":{"Former":2}}
    day = "2026-12-07"
    def paid(**fields):
        return card(date=day, start_time="", end_time="", use_pto=True, pto_hours=2, **fields)
    cards = [paid(employee_id="e1"), paid(employee_id="tech"), paid(technician_name=" TECH ")]
    cards.extend(paid(employee_id=key, technician_name="Tech") for key in ("former","office","unknown"))
    cards.extend(paid(technician_name=key) for key in ("","Departed","Unlinked","History only"))
    leave = [dict(employee_name="Office", status="approved", start_date=day, use_pto=True, pto_hours=4)]
    jobs = [dict(date=day, completion_forms=[dict(tech="Former", door_type="Roll Up", hours=3)])]
    state = Store(users_store=Store(list_users=lambda:users), employees_store=Store(list=lambda:employees),
                  shared_settings_store=Store(get_all=lambda:data), calendar_store=Store(report_jobs=lambda:jobs),
                  timecards_store=Store(payroll_items=lambda:cards), timeoff_store=Store(list_items=lambda **kwargs:leave))
    request = Store(app=Store(state=state))
    result = pay.report(request, date(2026,12,1), date(2026,12,15))
    assert [p["name"] for p in result["people"]] == ["Hybrid","Lead","Office","Office_Admin","Tech"]
    tech = result["people"][-1]
    assert tech["totals"]["gross"] == 120 and tech["totals"]["used"] == 6
    assert tech["totals"]["balance"] == 3 and tech["totals"]["pto_shortfall"] == 0
    assert tech["accrual"] == 2 and tech["accrual_needs_date"] and tech["totals"]["accrued"] == 0
    assert result["totals"]["gross"] == 120 and result["totals"]["balance"] == 113 and result["totals"]["rollup"] == 0
    rows = list(csv.DictReader(io.StringIO(pay.export(result).lstrip("\ufeff"))))
    assert [r["Employee"] for r in rows] == ["Hybrid","Lead","Office","Office_Admin","Tech","PDS"]
    assert rows[-1]["PTO balance hours"] == "113" and rows[-1]["PTO shortfall hours"] == "0"
    with pytest.raises(HTTPException) as exc:
        pay.export(result, "Former")
    assert exc.value.status_code == 404
    users.clear()
    empty = pay.report(request, date(2026,12,1), date(2026,12,15))
    assert empty["people"] == [] and empty["totals"]["gross"] == 0


def test_old_profile_spelling_keeps_shared_wage_audit(tmp_path):
    store = SharedSettingsStore(tmp_path)
    store.update_all({"rollup_profiles":{"TAYLOR":{"wage":20}}, "pto_bank":{"taylor":6}})
    prior = pay.revision(store.get_all(), "Taylor")
    pay.change_setting(store, "Taylor", "wage", "2027-01-01", Decimal(22), prior,
                       reason="Raise", actor={"id":"office"})
    data = store.get_all()
    assert list(data["rollup_profiles"]) == list(data["payroll_history"]) == ["TAYLOR"]
    assert data["pto_bank"] == {"taylor":6}
    assert calc([], data)["rate"] == 22


def test_pto_shortfall_preserves_usage_and_later_credits():
    used = card(date="2026-12-07", use_pto=True, pto_hours=8, start_time="", end_time="")
    data = {"pto_bank":{"Taylor":1}, "payroll_history":{"Taylor":{"opening_balance":[{"date":"2026-11-30","value":1}],"accrual":[{"date":"2026-12-01","value":4}]}}}
    first = calc([used], data, end="2026-12-14")
    assert [e["balance"] for e in first["events"]] == [5, 0]
    assert first["totals"]["balance"] == 0 and first["totals"]["pto_shortfall"] == 3 and first["totals"]["used"] == 8
    next_period = calc([used], data, start="2026-12-15", end="2026-12-31")
    assert next_period["totals"]["balance"] == 1 and next_period["totals"]["pto_shortfall"] == 0
    assert next_period["totals"]["accrued"] == 4 and next_period["totals"]["used"] == 0
    assert next_period["pto_bank_detail"] == {"opening_recorded":True,"opening_date":"2026-11-30","earned":8,"adjustments":0,"used":8}
    data["payroll_history"]["Taylor"]["pto_adjustment"] = [{"date":"2026-12-18","value":2}]
    adjusted = calc([used],data,start="2026-12-15",end="2026-12-31")
    bank = adjusted["pto_bank_detail"]
    assert adjusted["opening"] + bank["earned"] + bank["adjustments"] - bank["used"] == adjusted["totals"]["balance"] == 3


def test_office_salary_uses_effective_periods_and_does_not_pay_pto_twice(tmp_path):
    store = SharedSettingsStore(tmp_path)
    actor = {"id": "office", "name": "Payroll QA"}
    def change(day, rate, kind="salary"):
        pay.change_setting(store, "Desk", kind, day, Decimal(rate), pay.revision(store.get_all(), "Desk"),
                           actor=actor, reason="Reviewed starting terms")
    change("2026-11-30", "12", "opening_balance")
    change("2026-12-01", "2", "accrual")
    change("2026-12-16", "1500.01")
    change("2027-01-01", "1600")
    change("2027-01-01", "1650")
    leave = [{"status": "approved", "use_pto": True, "pto_hours": 8, "start_date": "2026-12-18"}]
    def calculate(start, end):
        return pay.person_report("Desk", [], leave, [], store.get_all(), start, end, "2027-02-01", office=True)
    december = calculate("2026-12-01", "2026-12-31")
    assert december["totals"]["balance"] == 8 and december["totals"]["pto_pay"] == 0
    assert december["totals"]["gross"] == december["totals"]["salary_pay"] == Decimal("1500.01")
    assert calculate("2026-12-01", "2026-12-15")["totals"]["gross"] == 0
    assert calculate("2027-01-01", "2027-01-31")["totals"]["gross"] == 3300
    parts = [calculate("2026-12-16", "2026-12-20"), calculate("2026-12-21", "2026-12-31")]
    assert sum(p["totals"]["gross"] for p in parts) == december["totals"]["gross"]
    with pytest.raises(HTTPException):
        change("2027-02-02", "1750")
    assert december["settings"]["salary"][-1]["actor_id"] == actor["id"]
    export = pay.export(dict(start="2026-12-01", end="2026-12-31", people=[december]), "Desk")
    rows = list(csv.DictReader(io.StringIO(export.lstrip("\ufeff"))))
    assert sum(Decimal(r["Salary pay"]) for r in rows if r["Line"]=="Salary") == Decimal(rows[-1]["Gross pay"])
