from datetime import date
import pytest
from fastapi import HTTPException
from app.routers import calendar, timeoff
from app.services import pds_job_pages
from app.services.timeoff_store import TimeOffStore
from test_pds_conversation_615 import ctx


def test_large_month_and_full_day_pages_include_dated_return_visits(ctx):
    request, sample = ctx
    store = request.app.state.calendar_store
    request.app.state.require_key = lambda _: "office"
    day = date(2027, 2, 16)
    jobs = [dict(sample, status="Scheduled", id=str(i), customer=f"Building {i}", date=day.isoformat()) for i in range(5105)]
    jobs.append(dict(sample, status="Scheduled", id="older", date="2001-01-01", schedule_visits=[
        dict(id="return", date=day.isoformat(), time="09:00", employee_ids=[], order="1")]))
    store._save(dict(store._base_schema(), jobs=jobs))
    month = calendar.month_overview(request, date(2027,2,1), date(2027,3,6), None)["days"]
    assert set(month) == {day.isoformat()}
    assert month[day.isoformat()]["total"] == 5106
    assert len(month[day.isoformat()]["preview"]) == 12
    assert "office_notes" not in month[day.isoformat()]["preview"][0]
    result = [calendar.calendar_day(request, day, i, None) for i in range(1,53)]
    assert len({(r["id"],r["visit_id"]) for page in result for r in page["jobs"]}) == 5106
    assert len(result[0]["jobs"]) == 100 and len(result[-1]["jobs"]) == 6
    assert any(r["visit_id"]=="return" for r in result[0]["jobs"])
    assert calendar.calendar_day(request, date(2001,1,1), 1, None)["total"] == 1
    index = pds_job_pages.calendar_days(request)
    assert pds_job_pages.calendar_days(request) is index
    store.update_job("0", {"date":"2029-01-15"})
    assert calendar.calendar_day(request, day, 1, None)["total"] == 5105
    assert calendar.calendar_day(request, date(2029,1,15), 1, None)["jobs"][0]["id"]=="0"


def test_window_validates_dates_and_requires_existing_access(ctx):
    request, _ = ctx
    calls = []
    request.app.state.require_key = calls.append
    for route in [calendar.month_overview, timeoff.calendar_timeoff]:
        for end in [date(2027,1,1), date(2027,6,1)]:
            with pytest.raises(HTTPException) as exc:
                route(request,date(2027,2,1),end,None)
            assert exc.value.status_code == 422
    assert calls
    def denied(_):
        raise HTTPException(401)
    request.app.state.require_key = denied
    for route, args in [(calendar.month_overview,(date.today(),date.today())),(calendar.calendar_day,(date.today(),1))]:
        with pytest.raises(HTTPException) as exc:
            route(request,*args,None)
        assert exc.value.status_code == 401


def test_approved_absences_use_date_overlap_before_any_limit_and_respect_owner(ctx,tmp_path):
    request, _ = ctx
    store = TimeOffStore(tmp_path)
    request.app.state.timeoff_store = store
    user = request.state.auth_user["name"]
    past = dict(start_date="2010-01-01",end_date="2010-01-31",status="approved",employee_name=user)
    rows = [dict(past,id=str(i),start_date="2031-01-01",end_date="2031-02-10") for i in range(5010)]
    rows += [dict(past,id="self"),dict(past,id="other",employee_name="Another tech"),dict(past,id="pending",status="pending")]
    store._save({"items":rows})
    day = date(2010,1,20)
    assert {r["id"] for r in timeoff.calendar_timeoff(request,day,day,None)["items"]} == {"self","other"}
    request.state.auth_role="tech"
    assert [r["id"] for r in timeoff.calendar_timeoff(request,day,day,None)["items"]] == ["self"]
