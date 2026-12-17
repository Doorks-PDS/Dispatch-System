from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from app.services.calendar_store import CalendarStore
from app.services import pds_document_routing as routing
from app.routers import pds_personal_paperwork as desk
from app.services.pds_moses_batch import chat_intent


def staff(key, name, role="office"):
    return dict(id=key, name=name, role=role, login_user_id="user-"+key)


@pytest.fixture
def office(tmp_path, monkeypatch):
    monkeypatch.setenv("DOORKS_DATA_DIR",str(tmp_path))
    store=CalendarStore(tmp_path)
    people=[staff("nick","Nicholas Serrano"),staff("dave","Dave Cresswell"),staff("jason","Jason Brewster","office_admin"),
            staff("field","Field Lead","lead"),staff("tech","Field Technician","tech"),
            staff("hybrid","Mixed Account","hybrid")]
    store.routing_staff=lambda:people
    monkeypatch.setattr("app.routers.pds_scheduling._people",lambda request:people)
    def request(key):
        person=next(p for p in people if p["id"]==key)
        return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(calendar_store=store)),
                               state=SimpleNamespace(auth_user={"id":person["login_user_id"],"name":person["name"]},auth_role=person["role"]),
                               session={"active_platform":"pds"})
    return store,people,request


def create(store,status="Complete/Quote",**extra):
    return store.create_job(dict(kind="dispatch",customer="Fixture",date="2026-12-07",status=status,**extra))


def test_document_assignment_and_concurrent_rotation(office):
    store,_,_=office
    with ThreadPoolExecutor(max_workers=6) as pool:
        jobs=list(pool.map(lambda _:create(store),range(12)))
    assert sorted(j["quote_assigned_to"] for j in jobs)==["Dave Cresswell"]*6+["Nicholas Serrano"]*6
    assert all(j["invoice_assigned_to"]=="Jason Brewster" for j in jobs)
    for status,expected in [("Complete",("", "Jason Brewster")),("Dispatch",("","")),("Quote",("Nicholas Serrano",""))]:
        job=create(store,status)
        assert (job["quote_assigned_to"],job["invoice_assigned_to"])==expected


def test_specialty_manual_assignment_and_claim_boundaries(office):
    store,_,req=office
    j=create(store)
    def form(door):
        return store.add_completion_form(j["id"],dict(technician_name="Field Lead",date="2026-12-07",door_type=door,
                                         tech_notes="Diagnosed door",time_in="08:00",time_out="09:00",form_kind="completion"))
    form("Roll Up")
    assert store.get_job(j["id"])["quote_assigned_to"]=="Dave Cresswell"
    assert store.get_job(j["id"])["invoice_assigned_to"]=="Jason Brewster"
    store.update_job(j["id"],{"quote_assigned_to":"Manual estimator"})
    form("Automatic Door")
    current = store.get_job(j["id"])
    assert current["quote_assigned_to"]=="Manual estimator"
    for key in ("field", "tech", "hybrid"):
        for kind in ("invoice", "estimate"):
            change = desk.DocumentWorkChange(kind=kind, previous_owner=routing.owner(current,kind),
                                            previous_status=current["status"], employee_id=key)
            with pytest.raises(HTTPException) as err:
                desk.change_document_work(j["id"],change,req("jason"))
            assert err.value.status_code==422
            with pytest.raises(HTTPException) as err:
                desk.change_document_work(j["id"],change,req(key))
            assert err.value.status_code==403
    assert store.get_job(j["id"]) == current


def test_edit_settings_revision_active_staff_and_disabled(office):
    store,people,req=office
    settings=desk.read_document_routing(req("jason"))["settings"]
    assert settings["specialties"]=={"Automatic Door":"nick","Roll Up":"dave"}
    def save(**kw):
        return desk.save_document_routing(desk.DocumentRoutingSettings(**{**settings,**kw}),req("jason"))
    for key in ("tech", "field", "hybrid"):
        for change in (dict(rotation=[key]),dict(specialties={"Glass":key}),dict(invoice_owner=key)):
            with pytest.raises(HTTPException) as err:save(**change)
            assert err.value.status_code==422
    assert save(rotation=["dave"],specialties={"Glass":"nick"})["settings"]["revision"]==1
    assert create(store,"Quote")["quote_assigned_to"]=="Dave Cresswell"
    with pytest.raises(HTTPException) as err:save()
    assert err.value.status_code==409
    with pytest.raises(HTTPException):desk.read_document_routing(req("field"))
    save(enabled=False,revision=1)
    assert create(store)["invoice_assigned_to"]==""


def test_personal_board_assigned_or_authored(office):
    _,people,req=office
    rows=[dict(kind="estimate",job_id="one"),dict(kind="invoice",job_id="one"),
          dict(kind="invoice",job_id="two",created_by_id="user-nick"),dict(kind="invoice",job_id="three",created_by_id="other",prepared_by="Nicholas Serrano")]
    result=routing.personal_board(req("nick"),{"rows":rows,"other_drafts":[]},people,
                                  {"one":{"quote_assigned_to":"Nicholas Serrano","invoice_assigned_to":"Jason Brewster"}})
    assert result["rows"]==[rows[0],rows[2]]
    for key in ("tech","field","hybrid"):
        request=req(key)
        restricted=[dict(kind="estimate", job_id="old", created_by_id=request.state.auth_user["id"])]
        with pytest.raises(HTTPException) as err:
            routing.personal_board(request, {"rows":restricted}, people, {"old":{"quote_assigned_to":key}})
        assert err.value.status_code==403
        assert chat_intent("show me my invoice drafts",request.state.auth_role) is None
    assert chat_intent("show me my invoice drafts","office")["navigation"][0]["target"]=="personal_draft_board"
    assert chat_intent("how do we rotate estimates?","office")["read_only"]


def test_office_owner_with_same_name_as_field_employee_keeps_exact_id(office):
    store, people, _ = office
    people.append(staff("duplicate", "Jason Brewster", "hybrid"))
    job=create(store,"Complete")
    assert job["invoice_assigned_to"] == "jason"
    assert desk.active_owner(job["invoice_assigned_to"],people) == "jason"
