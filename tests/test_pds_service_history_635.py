import asyncio
from datetime import date
from types import SimpleNamespace
from io import BytesIO

import pytest
from fastapi import HTTPException, UploadFile
from PIL import Image

from app.routers import accounting, data, door_logs, receipts, doorks_assistant as chat
from app.services import pds_service_history as history, moses_schedule_lookup, pds_receipt_lines
from app.services.door_logs_store import DoorLogsStore
from test_pds_conversation_615 import ctx, Conversation


@pytest.fixture
def records(ctx, monkeypatch):
    req,j=ctx
    store=req.app.state.calendar_store
    monkeypatch.setattr(history,"office_today",lambda:date(2026,12,2))
    monkeypatch.setattr(moses_schedule_lookup,"office_today",lambda:date(2026,12,2))
    j=store.update_job(j["id"],{"customer":"Alexandria Properties","address":"10075 Barnes Canyon Rd","date":"2025-12-07","description":"Perform annual drop testing.","status":"Done","invoice_number":"JS102",
        "completion_forms":[{"id":"f","form_kind":"completion","date":"2025-12-07","tech_notes":"Drop tested six fire doors and adjusted the east guide."}]})
    new=store.create_job({"customer":"Alexandria Properties","job_number":"1126-83","date":"2026-11-20","address":j["address"],"job_notes":"Replace a closer."})
    req.app.state.legacy_store=SimpleNamespace(all=lambda:[{"id":"archive","customer":"Alexandria Properties","address":"80 School Street","job_number":"1124-13","date":"11/20/2024","work_performed":"Drop tested two rolling doors."}])
    req.app.state.documents_store=SimpleNamespace(list_documents=lambda:[
        {"filename":"RE003.pdf","type":"estimate","number":"RE003","date":"2025-11-25","job_id":j["id"],"tax_rate":0,"items":[{"description":"Annual drop testing","qty":6,"rate":100}],"work":"Drop test six doors."},
        {"filename":"RE999.pdf","type":"estimate","number":"RE999","date":"2025-12-01","job_id":j["id"],"tax_rate":0,"items":[{"description":"Replace closer","qty":1,"rate":250}],"work":"Replace a closer."}])
    return req,j,new


def test_keyword_search_and_linked_estimate(records):
    req,j,new=records
    assert data._filter_jobs([new,j],"drop testing Barnes Canyon Road")==[j]
    c=Conversation(req)
    text=c.send("What was the estimate for the last time we did drop testing at the Alexandria property?")
    assert "RE003" in text and "$600.00" in text and "six fire doors" in text and "RE999" not in text,text
    assert "1124-13" in text and "No linked estimate total" in text
    ans=c.send("When was the last time we were at 10075 Barnes Canyon Road?")
    assert "Dec 07, 2025" in ans and "Nov 20, 2026" not in ans
    assert "six fire doors" in c.send("How many doors did we test there?")
    assert "RE003" in c.send("What was the estimate for that job?")


def test_warranty_preview_and_cancel_then_save_retry(records):
    req,j,_=records
    c=Conversation(req)
    c.send("What did we do last time at 10075 Barnes Canyon Road?")
    command="Schedule a warranty return for that job today. Note: The east door isn't working."
    assert "unassigned return visit" in c.send(command)
    assert not req.app.state.calendar_store.get_job(j["id"]).get("schedule_visits")
    assert "Canceled" in c.send("cancel")
    c.send(command)
    msg=c.payload("yes")
    saved=chat.chat(msg,req)
    assert "Warranty return recorded" in saved["answer"],saved
    assert chat.chat(msg,req)==saved
    fresh=req.app.state.calendar_store.get_job(j["id"])
    assert fresh["date"]==j["date"] and fresh["status"]==j["status"] and fresh["invoice_number"]=="JS102"
    assert fresh["description"].startswith(j["description"]) and fresh["description"].count("Warranty callback")==1
    assert [v["date"] for v in fresh["schedule_visits"]]==["2026-12-02"]
    assert any(r["id"]==j["id"] for r in req.app.state.calendar_store.query_jobs(date="2026-12-02",include_visits=True))


def test_warranty_conflict_and_private_history(records):
    req,j,new=records
    c=Conversation(req)
    assert "Reply yes" in c.send("Schedule a warranty callback for job #1126-77 today. Note: Door binding")
    req.app.state.calendar_store.update_job(j["id"],{"description":"Office correction."})
    assert "changed" in c.send("yes")
    assert not req.app.state.calendar_store.get_job(j["id"]).get("schedule_visits")
    req.state.auth_role="tech"
    req.state.auth_user={"id":"u-d","name":"Drew Hill","role":"tech"}
    c=Conversation(req)
    text=c.send("Show recent jobs for Alexandria Properties")
    assert "1126-77" in text and "1124-13" not in text and "1126-83" not in text
    assert data.history_ticket(j["id"],req)["id"]==j["id"]
    with pytest.raises(HTTPException):
        data.history_ticket(new["id"],req)
    assert "office access" in c.send("Schedule a warranty callback for job #1126-77 today. Note: Door is binding")


def test_statement_links_and_receipt_allocations(ctx):
    req,_=ctx
    req.session["accounting_pin_user"]=req.state.auth_user["id"]
    line={"date":"2026-12-02","vendor":"Hardware","amount":42.5,"category":"Supplies","card_last4":"1234"}
    line=accounting.sanitize("statements",{"transactions":[line]})["transactions"][0]
    receipt={"id":"r","date":"2026-11-30","amount":42.5,"card_last4":"1234","category":"Supplies"}
    assert pds_receipt_lines.matchable(line,receipt)
    matched={**line,"matched_receipt_id":"r"}
    accounting.write(accounting.paths(req),"statements",[{"id":"s","transactions":[matched]}])
    with pytest.raises(HTTPException):
        receipts.check_statement_links(req,{**receipt,"amount":10})
    with pytest.raises(HTTPException):
        receipts.check_statement_links(req,receipt,deleting=True)
    with pytest.raises(HTTPException):
        accounting.validate_links(req,accounting.read(accounting.paths(req),"statements"),{"id":"s2","transactions":[matched]})
    assert pds_receipt_lines.lines([{"description":"Meal","amount":"20.51","category":"Meals"},{"description":"Discount","amount":"-1"}],42.50)[0]["category"]=="Meals"
    with pytest.raises(HTTPException):
        pds_receipt_lines.lines([{"description":"Wrong subtotal","amount":50}],42.50)
    async def body():return {"expected":matched,"changes":{"matched_receipt_id":"","category":"Hardware"}}
    req.json=body
    assert asyncio.run(accounting.change_charge("s",0,req))["charge"]["category"]=="Hardware"
    with pytest.raises(HTTPException):
        asyncio.run(accounting.change_charge("s",0,req))
    assert not accounting.receipt_links(req)["links"]
    req.session.pop("accounting_pin_user")
    with pytest.raises(HTTPException):
        accounting.receipt_links(req)


def test_door_history_and_private_photo(ctx):
    req,_=ctx
    s=req.app.state.door_logs_store=DoorLogsStore(req.app.state.project_root)
    opening=s.create({"customer":"Test","door_location":"East lobby","serial_number":"231"})
    lid=opening["id"]
    for when,key,summary in (("2026-11-29","a","New closer"),("2025-10-08","b","Old visit"),("2025-10-08","b","Corrected notes")):
        door_logs.append_history(lid,{"date":when,"source_key":key,"summary":summary},req)
    current=s.load()[0]
    assert current["work_performed"]=="New closer" and len(current["history"])==2
    buf=BytesIO();Image.new("RGB",(3,4)).save(buf,"PNG")
    for _ in range(2):
        row=asyncio.run(door_logs.add_photo(lid,req,UploadFile(BytesIO(buf.getvalue()),filename="East.png")))
    assert len(row["photos"])==1
    photo=row["photos"][0]["id"]
    assert door_logs.view_photo(lid,photo,req).path.read_bytes()==buf.getvalue()
    req.session["active_platform"]="sdc"
    with pytest.raises(HTTPException):
        door_logs.view_photo(lid,photo,req)



def test_team_panel_uses_employee_role_and_real_backlog(ctx, monkeypatch):
    from app.routers import pds_personal_paperwork as paperwork
    from app.services.timecards_store import TimeCardsStore
    req,j=ctx
    s=req.app.state
    s.timecards_store=TimeCardsStore(s.data_dir)
    monkeypatch.setattr(paperwork,"office_today",lambda:date(2026,12,1))
    s.calendar_store.update_job(j["id"],{"assigned_employee_ids":["j","d"],"status":"Quote","quote_assigned_to":"Jason Office"})
    from test_pds_document_followup_721 import accept_handoff
    accept_handoff(s.calendar_store, j["id"], "invoice")
    groups={g["name"]:g["tasks"] for g in paperwork.team(req)["groups"]}
    assert {t["kind"] for t in groups["Jason Office"]}=={"form","estimate"}
    assert {t["kind"] for t in groups["Drew Hill"]}=={"form","timecard"}
    s.calendar_store.update_job(j["id"], {"quote_assigned_to": ""})
    office = next(group for group in paperwork.team(req)["groups"] if group["employee_id"] == "__office_estimate_review")
    assert any(t["kind"] == "estimate" and t["job_id"] == j["id"] for t in office["tasks"])
    for role in ("tech","lead","hybrid"):
        req.state.auth_role=role
        with pytest.raises(HTTPException):
            paperwork.team(req)


def test_history_refines_and_handles_approximate_dates(records):
    req,j,_=records
    c=Conversation(req,j["id"])
    assert "Dec 07, 2025" in c.send("When was the last time we were at this address?")
    text=c.send("Show recent visits for Alexandria Properties about a year ago or so")
    assert text.startswith("Dec 07, 2025"),text
    assert "Which current job number" in c.send("Schedule a warranty callback for that job today. Note: East guide loose.")
    text=c.send("job #1126-77")
    assert "Reply yes" in text and "East guide loose" in text,text
