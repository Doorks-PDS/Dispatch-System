from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException, UploadFile

from app.routers import calendar, pds_job_log as api
from app.services import pds_job_log as log
from app.services.calendar_store import CalendarStore
from app.services.crm_store import CRMStore


@pytest.fixture
def office(tmp_path, monkeypatch):
    monkeypatch.setenv("DOORKS_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(log, "office_day", lambda: "2026-12-05")
    state = SimpleNamespace(calendar_store=CalendarStore(tmp_path), crm_store=CRMStore(tmp_path), require_key=lambda _: True)
    return SimpleNamespace(app=SimpleNamespace(state=state), session={"active_platform":"pds"},
        state=SimpleNamespace(auth_role="office", auth_user={"id":"office-a", "name":"Office A"}))


def seed(req, csv, commit=True, columns="{}"):
    return api.setup(req, UploadFile(filename="month.csv",file=BytesIO(csv.encode())), "2026-12", columns, commit)


def read(req, month="2026-12"):
    return api.monthly(req,month,"",0,75)


def intake(req, **kwargs):
    fields = dict(kind="dispatch", date="2027-01-12", customer="Example Property", intake_request_id=uuid4(),
                  created_by="spoof", caller_name="Dana", contact="Alex", job_notes="Repair closer")
    return calendar.create_job(req,calendar.JobCreate(**{**fields, **kwargs}),None)["job"]


def test_one_time_csv_continuation_rollover_and_directory(office, monkeypatch):
    crm = office.app.state.crm_store
    customer = crm.create_customer({"company_name":"Example Property"})
    caller, site = [crm.create_contact(dict(name=n, customer_id=customer["id"])) for n in ("Dana","Alex")]
    csv = "Job #,Company,Description,Entered by,Called in by,My column\n12-26-037,Old Co,Repair,Gwen,Sam,Keep this\n"
    preview=seed(office,csv,False)
    assert preview["add"] == 1 and read(office)["rows"] == []
    assert seed(office,csv)["setup"]["added"] == 1
    assert seed(office,csv)["setup"] == read(office)["setup"]
    old,=read(office)["rows"]
    assert old["extra"] == [["My column","Keep this"]] and not old.get("job_id")
    assert read(office)["next_number"] == "1226-38"
    with pytest.raises(HTTPException):
        intake(office,job_number="12-26-037")
    key=uuid4()
    job=intake(office,intake_request_id=key)
    assert intake(office,intake_request_id=key)["id"] == job["id"]
    row,old=read(office)["rows"]
    assert row["job_number"]=="1226-38" and row["job_id"]==job["id"]
    assert row["entered_by"]=="Office A" and row["customer_id"]==customer["id"]
    assert (row["contact_id"],row["caller_contact_id"])==(site["id"],caller["id"])
    with pytest.raises(HTTPException):
        seed(office,csv.replace("037","040"))
    db=office.app.state.calendar_store
    db.update_job(job["id"], {"job_notes":"Adjusted and tested"})
    with pytest.raises(ValueError, match="permanent"):
        db.delete_job(job["id"])
    row=read(office)["rows"][0]
    assert row["job_id"] == job["id"] and row["description"]=="Adjusted and tested"
    assert read(office)["next_number"]=="1226-39"
    monkeypatch.setattr(log,"office_day",lambda:"2027-01-01")
    assert intake(office)["job_number"]=="0127-1" and read(office,"2027-01")["total"]==1
    assert read(office)["total"]==2


def test_moses_distinguishes_caller_and_onsite_in_review_and_saved_ticket(office):
    from app.services import moses_reception_intake as intake_flow
    crm=office.app.state.crm_store
    customer=crm.create_customer({"company_name":"Example Property"})
    ids={name:crm.create_contact(dict(name=name,customer_id=customer["id"]))["id"] for name in ("Dana","Alex")}
    task={"kind":"reception_intake","id":str(uuid4()),"fields":{}}
    message="New dispatch. Customer: Example Property, caller: Dana, on-site contact: Alex, address: 21 Oak St, issue: Repair closer."
    review=intake_flow.advance(office,task,message,False)
    assert "Called in by Dana" in review and "Alex" in review
    intake_flow.advance(office,task,"yes",True)
    row,=read(office)["rows"]
    assert (row["caller_contact_id"],row["contact_id"],row["entered_by"])==(ids["Dana"],ids["Alex"],"Office A")


def test_concurrent_intake_replay_and_setup(office):
    csv="Job Number,Customer\n1226-18,A\n1226-18,A\n"
    with ThreadPoolExecutor(4) as pool:
        setups=list(pool.map(lambda _: seed(office,csv),range(4)))
    assert all(s["setup"]["added"]==1 for s in setups)
    key=uuid4()
    with ThreadPoolExecutor(6) as pool:
        results=list(pool.map(lambda k:intake(office,intake_request_id=k),[key,key]+[uuid4() for _ in range(6)]))
    assert len({r["id"] for r in results})==7
    assert {r["job_number"] for r in results}=={f"1226-{i}" for i in range(19,26)}
    assert read(office)["total"]==8


def test_worksheet_validation_and_office_access(office):
    raw="Ref,Account,Issue\n1,Sample,First\n3,Sample,Third\n"
    assert "job_number" not in seed(office,raw,False)["mapping"]
    assert seed(office,raw,False,'{"job_number":0}')["add"]==2
    for bad in ["Job #,Customer\n1126-1,X\n","Job #,Customer\n1226-1,X\n1226-1,Y\n"]:
        assert seed(office,bad,False)["errors"]
        with pytest.raises(HTTPException):
            seed(office,bad)
    assert read(office)["total"]==0
    office.state.auth_role="tech"
    for action in [lambda:read(office),lambda:seed(office,raw)]:
        with pytest.raises(HTTPException) as denied:
            action()
        assert denied.value.status_code==403
    office.state.auth_role="office"
    office.session["active_platform"]="sdc"
    with pytest.raises(HTTPException):
        read(office)
    office.session["active_platform"]="pds"
    intake(office,kind="sales_lead",status="Sales Lead")
    assert read(office)["total"]==0
