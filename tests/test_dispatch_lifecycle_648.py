"""Move one receptionist intake through dispatch, the crew schedule and field paperwork."""
from datetime import date
from itertools import product

import pytest

from app.services import moses_schedule_lookup, pds_conversation_tasks
from moses_conversation_matrix import Dialogue
from test_pds_conversation_615 import ctx

SITES = ["Oak Clinic", "West Market", "Valley Hotel", "Harbor School", "Hill Offices"]
CALLS = [
    "The storefront closer is leaking.", "The entrance drags on the threshold.",
    "The rear exit handle is loose.", "The automatic slider sticks open.",
    "The lobby pivot makes a grinding noise.", "The exit device needs adjustment.",
    "The sweep rubs the floor.", "The metal frame has a loose strike.",
    "The wood door will not latch.", "The operator arm is slipping.",
]
DECISIONS = ["complete", "cancel intake", "cancel crew", "cancel move", "cancel paperwork"]


@pytest.mark.parametrize("site,scope,stop,decision", list(product(SITES, CALLS, ["first","second","third","fourth"], DECISIONS)))
def test_reception_to_field(ctx, monkeypatch, site, scope, stop, decision):
    req, _ = ctx
    for module in (moses_schedule_lookup, pds_conversation_tasks):
        monkeypatch.setattr(module,"office_today",lambda:date(2026,12,2))
    state = req.app.state
    state.employees_store.list().append({"id":"al","name":"Alfredo Lemus","role":"tech"})
    store = state.calendar_store
    prior = store.list_jobs()
    chat = Dialogue(req, "")
    chat.turn(f"Create a new job for {site}.", "address")
    chat.turn("125 Demo Avenue", "service")
    chat.turn(scope, site)
    if decision == "cancel intake":
        chat.turn("Cancel.", "Canceled")
        assert store.list_jobs() == prior
        return
    chat.turn("Confirm.", "Created")
    job, = [row for row in store.list_jobs() if row["customer"] == site]
    assert job["address"] == "125 Demo Avenue" and scope.rstrip(".") in job["job_notes"]
    number = job["job_number"]
    fresh = lambda: store.get_job(job["id"])
    assert any(r["id"] == job["id"] for r in chat.turn("Show me the ready to schedule bin.")["matches"])
    chat.turn(f"Schedule Drew Hill and Alfredo Lemus for job #{number} tomorrow as their {stop} job.", number)
    if decision == "cancel crew":
        chat.turn("Cancel.", "Canceled")
        assert not fresh().get("assigned_employee_ids")
        return
    chat.turn("Confirm.", "Scheduled")
    assert set(fresh()["assigned_employee_ids"]) == {"d","al"}
    assert str(fresh()["stop_order"]) == str(["first","second","third","fourth"].index(stop)+1)
    assert all(r["id"] != job["id"] for r in chat.turn("List unscheduled jobs.")["matches"])
    chat.turn(f"Move job #{number} from tomorrow to Friday.", number)
    if decision == "cancel move":
        chat.turn("Cancel.", "Canceled")
        assert fresh()["date"] == "2026-12-03"
        return
    chat.turn("Confirm.")
    assert fresh()["date"] == "2026-12-04" and set(fresh()["assigned_employee_ids"]) == {"d","al"}
    req.state.auth_role="tech"
    req.state.auth_user={"id":"u-d","name":"Drew Hill"}
    field=Dialogue(req,job["id"])
    field.turn(f"Start a completion form for job #{number}.","door")
    field.turn("Storefront door.","time")
    field.turn("8 AM to 10 AM.","do on site")
    field.turn("Adjusted the hardware and tested the entrance.","part")
    field.turn("None.",number)
    if decision == "cancel paperwork":
        field.turn("Cancel.","Canceled")
        assert not fresh()["completion_forms"]
        return
    field.turn("Confirm.","filed")
    field.turn("Confirm.")
    saved, = fresh()["completion_forms"]
    assert saved["time_in"]=="08:00" and saved["time_out"]=="10:00"
    assert "tested the entrance" in saved["tech_notes"]
