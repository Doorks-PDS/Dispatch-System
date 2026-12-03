from datetime import date
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from app.routers import data, pds_calendar_tasks as tasks
from app.services import pds_desktop_references as refs, pds_desktop_items as items
from app.services import pds_desktop_directory as directory, pds_desktop_numbers as numbers
from app.services import pds_desktop_posting as posting, pds_qbwc as desktop, pds_quickbooks_bridge as qb
from app.services import pds_quickbooks_numbering as numbering
from test_moses_dispatch_time_632 import office
from test_moses_schedule_lookup_620 import dispatch
from test_pds_conversation_615 import ctx


def test_quarterly_calendar_and_personal_reminders(office):
    req,_,_=office
    task = tasks.TaskEdit(id=uuid4(),title="Quarterly automatic door PM",date=date(2026,12,1),
                          employee_id="steven",repeat_months=3,job_number="1226-2",until=date(2027,6,1))
    tasks.save(task,req)
    def days(start,end):
        return [r["date"] for r in tasks.listing(req,date_from=date.fromisoformat(start),date_to=date.fromisoformat(end))["items"]]
    assert days("2026-12-01","2027-06-30")==["2026-12-01","2027-03-01","2027-06-01"]
    assert days("2027-02-01","2027-02-28")==[]
    req.state.auth_role="tech"; req.state.auth_user={"id":"steven","name":"Steven Carpenter"}
    assert tasks.listing(req,mine=True)["items"][0]["date"]=="2026-12-01"
    with pytest.raises(HTTPException):tasks.complete(task.id,1,req,date(2027,3,2))
    done=tasks.complete(task.id,1,req,date(2026,12,1))
    assert tasks.complete(task.id,1,req,date(2026,12,1))==done
    assert tasks.listing(req,mine=True)["items"][0]["date"]=="2027-03-01"
    assert days("2026-12-01","2027-06-30")==["2027-03-01","2027-06-01"]
    req.state.auth_role="office_admin"
    with pytest.raises(HTTPException):tasks.save(task.model_copy(update={"title":"Changed","revision":1}),req)
    tasks.save(task.model_copy(update={"until":date(2026,12,31),"revision":2}),req)
    assert not days("2027-01-01","2027-06-30")


def test_month_end_and_leap_year():
    row={"date":"2028-01-31","repeat_months":1}
    assert list(tasks.open_dates(row,date(2028,2,1),date(2028,3,31)))==["2028-02-29","2028-03-31"]
    assert list(tasks.open_dates(row,date(2056,2,1),date(2056,3,31)))==["2056-02-29","2056-03-31"]


def test_saved_references_and_preupgrade_receipts(tmp_path,monkeypatch):
    monkeypatch.setenv("PDS_QUICKBOOKS_EDITION","desktop")
    monkeypatch.setenv("RENDER_EXTERNAL_URL","https://office.example.test")
    docs=[dict(type="invoice",number="JS00210",job_id="a")]
    req=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(data_dir=tmp_path,documents_store=SimpleNamespace(list_documents=lambda:docs))),
                        state=SimpleNamespace(auth_user={"id":"office"},auth_role="office"),session={"active_platform":"pds"})
    record=dict(file="D:/Company.QBW",username="pds",company="PDS",verified_at="test",origin=desktop._origin())
    scope=directory.company_scope(record)
    record["item_catalog"]=dict(scope=scope,run="current")
    desktop._store(desktop._path(req),record)
    with directory.connection(req) as db:
        db.execute("INSERT INTO desktop_items VALUES (?,?,?,?,?,?,?,?,?,?,?)",("current","iid","Closer:New","closer:new","new","MP-99","mp-99","line","","",""))
    def receipt(kind,ref):
        return dict(scope=scope,state="created",kind=kind,txn="txn"+kind,reference=ref,values={"lines":[dict(local_id="part",item="Closer:Old")]},ids={"item:Closer:Old":"iid"})
    inv=receipt("invoice","000789")
    order=receipt("supplier_po","17871");order["values"]["job_id"]="b"
    qb._save(posting.journal(req),{"version":1,"items":{"invoice:JS00210":inv,"supplier_po:PO-00005":order,
        "invoice:JS00008":dict(inv,state="uncertain"),"invoice:JS00009":dict(inv,scope="other")}})
    jobs=[dict(source="CURRENT",id="a"),dict(source="CURRENT",id="b"),dict(source="LEGACY",id="a")]
    refs.annotate_jobs(req,jobs)
    assert data._filter_jobs(jobs,q="000789")==[jobs[0]]
    assert data._filter_jobs(jobs,q="QB PO 17871")==[jobs[1]]
    assert "qb_documents" not in jobs[2]
    assert numbers.annotate([dict(type="invoice",number="JS00210")],"invoice",req)[0]["quickbooks_returned_number"]=="000789"
    part=refs.catalog_aliases(req,[{"id":"part","part_number":"LOCAL"}])["part"]
    assert {r["kind"] for r in part}=={"invoice","supplier_po"}
    assert all((r["name"],r["part_number"],r["posted_name"])==("Closer:New","MP-99","Closer:Old") for r in part)
    qb._save(numbering._links_path(req),{"version":1,"items":{"invoice:JS00210":dict(quickbooks_number="000789",quickbooks_company_id=scope,source_hash="x")}})
    invoice=numbers.annotate([dict(type="invoice",number="JS00210")],"invoice",req)[0]
    assert invoice["quickbooks_number"]=="000789" and "quickbooks_returned_number" not in invoice
    for role,workspace in [("tech","pds"),("office","sdc")]:
        req.state.auth_role=role;req.session["active_platform"]=workspace
        assert refs.document_aliases(req)=={} and refs.catalog_aliases(req,[])=={}


def test_legacy_item_code_must_identify_one_local_part(tmp_path,monkeypatch):
    monkeypatch.setattr(refs,"profile",lambda request:{"company":"trial"})
    monkeypatch.setattr(refs,"receipts",lambda *args:{"invoice:JS00001":{
        "kind":"invoice","received_at":"today","ids":{"item:Hardware:Closer":"item-id"},
        "values":{"lines":[dict(code="DC1",item="Hardware:Closer")]}}})
    parts=[dict(id="first",part_number="DC1"),dict(id="second",part_number="DC1")]
    assert not refs.catalog_aliases(None,parts)
    assert refs.catalog_aliases(None,parts[:1])["first"][0]["name"]=="Hardware:Closer"


def test_existing_recurring_task_preserves_fields_an_older_client_omits(office):
    req, job, _ = office
    first = date(2026, 12, 1)
    task_id = uuid4()
    original = tasks.TaskEdit(id=task_id, date=first, title="Quarterly PM", notes="Bring closer",
                              job_number=job["job_number"], employee_id="steven", stop_order=1,
                              repeat_months=3, until=date(2027, 9, 1))
    record = tasks.save(original, req)
    revised = tasks.TaskEdit(id=task_id, revision=record["revision"], date=first, title="Inspect main door")
    result = tasks.save(revised, req)
    for field in ("repeat_months", "until", "employee_id", "job_number", "job_id", "stop_order", "notes"):
        assert result[field] == record[field]
    assert tasks.save(revised, req) == result
    assert [r["date"] for r in tasks.listing(req, date_from=date(2027, 1, 1), date_to=date(2027, 6, 30))["items"]] == ["2027-03-01","2027-06-01"]
    clear = tasks.TaskEdit(id=task_id, revision=result["revision"], date=first, title=result["title"],
                           job_number="", stop_order=None, repeat_months=0, employee_id="", notes="")
    once = tasks.save(clear, req)
    assert not once.get("job_id") and not once["repeat_months"] and not once["until"] and not once["employee_id"]
