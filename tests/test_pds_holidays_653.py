from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from uuid import uuid4
import pytest
from fastapi import HTTPException

from app.services import pds_timecard_staff as staff
from app.services.timecards_store import TimeCardsStore
from app.routers import timeoff

@pytest.fixture
def setup(tmp_path,monkeypatch):
    monkeypatch.setenv("DOORKS_DATA_DIR",str(tmp_path))
    store=TimeCardsStore(tmp_path)
    roster=[dict(id=r,name=r.title()+" Worker",role=r) for r in ("tech","lead","hybrid")]
    monkeypatch.setattr(staff,"field_staff",lambda req:roster)
    monkeypatch.setattr(staff,"resolve",lambda req:next(p for p in roster if p["id"]==req.state.auth_user["id"]))
    def post(role="office",ids=None,hours=8,days=None,key=None,rev="",platform="pds"):
        req=SimpleNamespace(session={"active_platform":platform},state=SimpleNamespace(auth_role=role,auth_user={"id":role,"name":role}),
            app=SimpleNamespace(state=SimpleNamespace(timecards_store=store)))
        payload=timeoff.HolidayBatch(employee_ids=ids or [role],hours=hours,dates=days or ["2026-12-25"],operation_id=key or uuid4(),revision=rev)
        return timeoff.holiday_batch(req,payload)
    def confirm(**args):
        proposed=post(**args)
        return post(**dict(args,key=proposed["batch_id"],rev=proposed["revision"]))
    return store,post,confirm

@pytest.mark.parametrize("field",["tech","lead","hybrid"])
@pytest.mark.parametrize("first",["office","self"])
def test_precedence_and_retries(setup,field,first):
    store,post,confirm=setup
    if first=="self":
        assert confirm(role=field,hours=4)["new_cards"]==1
    office=confirm(role="office_admin",ids=[field])
    after=confirm(role=field,hours=4)
    rows=store.list()
    assert len(rows)==1 and rows[0]["holiday_hours"]==8 and rows[0]["holiday_owner"]=="office"
    assert after["rows"][0]["action"]=="covered" and after["net_hours"]==0
    assert office["net_hours"]==(4 if first=="self" else 8)
    assert post(role=field,hours=4,key=after["batch_id"],rev=after["revision"])==after
    with pytest.raises(HTTPException):store.delete(rows[0]["id"],field_actor=True)
    with pytest.raises(HTTPException):store.update(rows[0]["id"],{"holiday_hours":4},field_actor=True)

def test_group_dates_legacy_work_and_ordinary_card(setup):
    store,post,confirm=setup
    worker=dict(technician_name="Tech Worker",date="2026-12-25")
    original=store.create(dict(worker,start_time="08:00",end_time="11:00",is_holiday=True,holiday_hours=4,notes="Repair"))
    args=dict(ids=["tech","lead","hybrid"],days=["2026-12-25","2026-12-28"],hours=8)
    planned=post(**args)
    assert planned["new_cards"]==5 and not planned["posted"]
    assert len(store.list())==1
    receipt=confirm(**args)
    assert receipt["net_hours"]==44 and sum(c["holiday_hours"] for c in store.list())==48
    updated=store.get(original["id"])
    assert updated["start_time"]=="08:00" and updated["end_time"]=="11:00" and updated["notes"]=="Repair"
    covered=store.create(dict(worker,employee_id="tech",is_holiday=True,holiday_hours=4))
    assert covered["id"]==original["id"]
    shift=store.create(dict(worker,employee_id="tech",start_time="15:00",end_time="16:00",is_holiday=True,holiday_hours=4))
    assert shift["holiday_hours"]==0 and shift["end_time"]=="16:00"
    assert sum(c["holiday_hours"] for c in store.list())==48

def test_stale_and_simultaneous_confirmations(setup):
    store,post,confirm=setup
    proposed=post(ids=["tech","lead"]);confirm(role="tech",hours=4)
    with pytest.raises(HTTPException) as err:
        post(ids=["tech","lead"],key=proposed["batch_id"],rev=proposed["revision"])
    assert err.value.status_code==409 and len(store.list())==1
    p=post(ids=["tech","lead"])
    def retry(_):return post(ids=["tech","lead"],key=p["batch_id"],rev=p["revision"])
    with ThreadPoolExecutor(4) as ex:results=list(ex.map(retry,range(4)))
    assert all(v==results[0] for v in results) and len(store.list())==2

@pytest.mark.parametrize("role,ids,platform",[("tech",["lead"],"pds"),("lead",["hybrid"],"pds"),("office",["inactive"],"pds"),("office",["tech"],"sdc")])
def test_scope(setup,role,ids,platform):
    store,post,_=setup
    with pytest.raises(HTTPException):post(role=role,ids=ids,platform=platform)
    assert store.list()==[]


def test_holiday_note_only_prefills(setup,monkeypatch):
    store,_,_=setup
    request=SimpleNamespace(session={"active_platform":"pds"},state=SimpleNamespace(auth_role="tech",auth_user={"id":"tech"}))
    from app.services import pds_conversation_tasks
    monkeypatch.setattr(pds_conversation_tasks,"language_fields",lambda *args:{})
    result=timeoff.holiday_draft(request,timeoff.HolidayNote(text="Christmas Eve, 2026-12-24, four hours per person"))
    assert result["draft"]=={"label":"Christmas Eve","start":"2026-12-24","end":"2026-12-24","hours":4}
    monkeypatch.setattr(pds_conversation_tasks,"language_fields",lambda *args:{"start":"yesterday","hours":"NaN","employees":["other"],"label":"Company holiday"})
    assert timeoff.holiday_draft(request,timeoff.HolidayNote(text="office holiday"))=={"draft":{"label":"Company holiday"}}
    assert store.list()==[]
