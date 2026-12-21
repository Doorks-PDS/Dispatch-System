from datetime import date
from types import SimpleNamespace

import pytest
from fastapi import HTTPException, Response
from app.routers import data, pds_office_reports as reports
from app.services import pds_job_pages as pages, pds_quick_read as summary
from app.services.legacy_store import LegacyStore
from test_pds_conversation_615 import ctx, Conversation


def listing(request, tmp_path):
    archive = LegacyStore(tmp_path)
    request.app.state.legacy_store = archive
    return request.app.state.calendar_store, archive


def test_pages_search_and_changed_files(ctx, tmp_path):
    request, job = ctx
    calendar, archive = listing(request, tmp_path)
    archive.records = [dict(id=f"old-{i}", source="LEGACY", date="2025-11-30", job_number=f"A-{i:05}",
                            contact="Daniel", customer=f"Properties {i:04}", address="1 Elm Street",
                            work_performed="Replaced actuator" if i==245 else "Tested closer") for i in range(250)]
    before=calendar.listing_revision()
    for _ in range(3):
        calendar.list_jobs()
    assert calendar.listing_revision()==before
    first=pages.history_page(request, "", 1)
    second=pages.history_page(request, "", 2)
    third=pages.history_page(request, "", 3)
    assert first["total"]==251 and first["pages"]==3 and len(first["jobs"])==len(second["jobs"])==100
    ids=[j["id"] for page in (first,second,third) for j in page["jobs"]]
    assert len(set(ids))==251 and "completion_forms" not in first["jobs"][0]
    assert [j["id"] for j in pages.history_page(request, "actuator", 1)["jobs"]]==["old-245"]
    assert data.archived_ticket(request, "old-245", False, None)["job"]["work_performed"]=="Replaced actuator"
    assert data.archived_ticket(request, "old-245", True, None)["sections"][0]["text"]=="Replaced actuator"
    same=pages.current_snapshot(request)
    assert pages.current_snapshot(request) is same
    calendar.update_job(job["id"], {"status":"Complete", "description":"Reset test relay"})
    assert pages.current_snapshot(request) is not same
    assert pages.history_page(request, "reset relay", 1)["total"]==1
    archive.records = []
    archive.generation += 1
    assert pages.history_page(request,"",19)["page"]==1
    assert pages.board_page(request,"Complete",1)["counts"]["Complete"]==1


def test_changed_calendar_read_by_other_instance(ctx, tmp_path):
    from app.services.calendar_store import CalendarStore
    request, job=ctx
    calendar, _=listing(request,tmp_path)
    first=pages.current_snapshot(request)
    CalendarStore(tmp_path).update_job(job["id"],{"contact":"New site manager"})
    rows=pages.current_snapshot(request)[1]
    assert rows[0]["contact"]=="New site manager" and first[1][0].get("contact")!="New site manager"


def test_rollup_report_uses_pin_and_form_month(ctx,monkeypatch):
    request,job=ctx
    request.app.state.timecards_store=SimpleNamespace(list=lambda **kwargs: [])
    request.app.state.calendar_store.add_completion_form(job["id"], dict(form_date="2026-12-01",technician_name="Field A",
        door_type="Roll Up",tech_notes="Adjusted guide",time_in="08:00",time_out="10:00"))
    with pytest.raises(HTTPException) as denied:
        reports.rollup_month(request, Response(), "2026-12")
    assert denied.value.status_code==403
    with pytest.raises(HTTPException):
        data.rollup_data(None,request,None)
    from report_pin_fixture import unlock_reports
    unlock_reports(request, monkeypatch)
    response=Response()
    assert len(reports.rollup_month(request,response,"2026-12")["jobs"])==1
    assert response.headers["Cache-Control"]=="no-store"
    assert not reports.rollup_month(request,Response(),"2027-01")["jobs"]
    reports.lock(request)
    with pytest.raises(HTTPException):
        reports.rollup_month(request, Response(), "2026-12")


def test_quick_read_structured_evidence():
    ticket=dict(id="a",contact="Alex",phone="555-0100",attachments=[dict(filename="opening.jpg")],
                completion_forms=[dict(id="f",technician_name="Eric",date="2026-12-03",time_in="08:15",time_out="10:00",
                  time_onsite_hours=1.75,parts_used="1x M32 maglock",attachments=[dict(filename="east door.png"),dict(filename="work.pdf")])],
                recommendation_forms=[dict(tech_notes="Replace top pivot.",parts_required="1x top pivot")])
    sections={s["label"]:s for s in summary.quick_read(ticket,photo_links=True)}
    assert sections["Time on site"]["text"]=="2026-12-03 · Eric · 08:15 – 10:00 · 1.75 hr"
    assert sections["Parts used"]["text"]=="1x M32 maglock" and sections["Parts recommended or required"]["text"]=="1x top pivot"
    assert sections["Recommendation"]["text"]=="Replace top pivot." and "Alex" in sections["Site contact"]["text"]
    assert sections["Photos on file"]["text"]=="2 saved images"
    assert sections["Photos on file"]["images"][1]["url"]=="/calendar/jobs/a/completion/f/attachments/east%20door.png?inline=true"


def test_moses_ticket_questions_follow_verified_job(ctx, tmp_path):
    request, job=ctx
    listing(request,tmp_path)
    store=request.app.state.calendar_store
    store.update_job(job["id"],dict(contact="Jamie Ramirez",status="Complete"))
    store.add_completion_form(job["id"],dict(form_date="2026-11-30",technician_name="Field B",door_type="Storefront Door",time_in="08:00",time_out="09:30",
                                             parts_used="2x hinges",tech_notes="Shimmed opening."))
    chat=Conversation(request)
    assert "Jamie Ramirez" in chat.send("Quick read job "+job["job_number"])
    assert "Field B" in chat.send("Who was there?")
    assert "08:00" in chat.send("And how long were they there?")
    assert "2x hinges" in chat.send("What parts did they use?")
    assert "no photos" in chat.send("Any photos?").lower()
    store.delete_job(job["id"])
    assert "Field B" not in chat.send("Who was there?")


def test_model_can_select_multiple_saved_sentences_without_inventing_fields(monkeypatch):
    from unittest.mock import Mock
    response=Mock()
    response.json.return_value={"output":[{"content":[{"type":"output_text","text":'{"Field notes":[1,2,2,99],"invented":[0]}'}]}]}
    monkeypatch.setattr(summary.httpx,"post",lambda *args,**kwargs:response)
    monkeypatch.setenv("OPENAI_API_KEY","local-fixture")
    rows=summary.quick_read({"completion_forms":[{"tech_notes":"Checked in. Replaced the closer. Tested the opening."}]})
    assert rows==[{"label":"Field notes","text":"Replaced the closer. Tested the opening."}]
