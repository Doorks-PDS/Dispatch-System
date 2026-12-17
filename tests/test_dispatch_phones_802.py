"""PDS dispatch cards retain independent callback lines and only resolve exact identities."""
from uuid import uuid4
import pytest

from app.routers import calendar
from app.services import moses_schedule_lookup
from app.services.crm_store import CRMStore
from app.services.job_history import display_jobs
from app.services.moses_pds_twilio import _verified_job_phone
from test_pds_conversation_615 import ctx


@pytest.fixture
def office(ctx):
    request, _ = ctx
    request.app.state.crm_store = CRMStore(request.app.state.project_root)
    return request


LAND = "619-555-0100"
CELL = "619-555-0199"


@pytest.mark.parametrize("contact,phone,cell", [
    ("", "", CELL), ("", LAND, ""), ("", LAND, CELL),
    ("Lee", LAND, ""), ("Lee", "", CELL), ("Lee", LAND, CELL)
])
def test_intake_save_reload_and_edit_keeps_both(office, contact, phone, cell):
    payload = calendar.JobCreate(kind="dispatch", date="", customer="Sample Co", contact=contact,
                                 intake_request_id=uuid4(), phone=phone, cell_phone=cell)
    job = calendar.create_job(office, payload, None)["job"]
    assert calendar.create_job(office, payload, None)["job"]["id"] == job["id"]
    assert (job["phone"], job.get("cell_phone", "")) == (phone, cell)
    if contact:
        [person] = office.app.state.crm_store.list_contacts(customer_id=job["customer_id"])
        assert (person["phone_number"], person["cell_phone"]) == (phone, cell)
    calendar.update_job(office, job["id"], calendar.JobUpdate(office_notes="Edited"), None)
    new = calendar.get_job(office, job["id"], None)["job"]
    assert (new["phone"], new.get("cell_phone", "")) == (phone, cell)
    if cell:
        assert _verified_job_phone(new, cell).endswith("5550199")
        calendar.update_job(office, job["id"], calendar.JobUpdate(cell_phone=""), None)
        assert not calendar.get_job(office, job["id"], None)["job"].get("cell_phone")


def test_unambiguous_readonly_fallback_and_legacy_single_cell(office):
    crm = office.app.state.crm_store
    customer = crm.create_customer(dict(company_name="North", phone_number=LAND, cell_phone=CELL))
    person = crm.create_contact(dict(name="Lee", customer_id=customer["id"], phone_number=LAND, cell_phone=CELL))
    other = crm.create_customer(dict(company_name="North East"))
    crm.create_contact(dict(name="Lee", customer_id=other["id"], phone_number="NOT OURS"))
    job = dict(customer="North", contact="Lee", phone="+1 (619) 555-0199")
    jobs = [job, dict(customer="North"), dict(customer="North", contact="Lee", phone="555-9999"),
            dict(customer="North", contact="Lee", contact_id="stale"),
            dict(customer="North", contact="Lee", customer_id=other["id"]), dict(customer="North", contact="L")]
    previous = crm.contacts_path.read_bytes()
    a, b, c, *uncertain = display_jobs(office, jobs)
    assert (a["phone"], a["cell_phone"]) == (LAND, CELL)
    assert (b["phone"], b["cell_phone"]) == (LAND, CELL)
    assert (c["phone"], c["cell_phone"]) == ("555-9999", CELL)
    assert all(not x.get("cell_phone") and not x.get("phone") for x in uncertain)
    assert "cell_phone" not in job and job["phone"].startswith("+1")
    assert crm.contacts_path.read_bytes() == previous
    crm.create_contact(dict(name="Lee", customer_id=customer["id"], cell_phone="WRONG"))
    assert not display_jobs(office, [job])[0].get("cell_phone")
    linked = display_jobs(office, [dict(job, contact_id=person["id"])])[0]
    assert linked["cell_phone"] == CELL
    office.session["active_platform"] = "sdc"
    assert not display_jobs(office, [dict(job, contact_id=person["id"])])[0].get("cell_phone")


def test_field_cards_and_moses_schedule_are_scoped(office):
    crm = office.app.state.crm_store
    customer = crm.create_customer(dict(company_name="Example Co", cell_phone=CELL, phone_number=LAND))
    crm.create_contact(dict(customer_id=customer["id"], name="Unknown", cell_phone="PRIVATE"))
    office.state.auth_role = "tech"
    office.state.auth_user = {"id": "u-d", "name": "Field"}
    jobs = calendar.list_jobs(office, date="2026-11-30", status=None, q=None, limit=20, date_from=None,
                              date_to=None, include_visits=False, x_api_key=None)["jobs"]
    [card] = moses_schedule_lookup.visits(office, "2026-11-30", {"person": "d"})
    assert (card["phone"], card["cell_phone"]) == (jobs[0]["phone"], jobs[0]["cell_phone"]) == (LAND, CELL)
    assert "PRIVATE" not in str(card) and not {"contact_id", "customer_id"}.intersection(card)


def test_expanded_open_work_and_moses_ticket_keep_both_numbers(office):
    from app.routers import pds_calendar_queue
    from app.services.moses_ticket_cards import queue_card
    job = calendar.create_job(office, calendar.JobCreate(kind="dispatch", customer="Sample Co", date="",
                              phone=LAND, cell_phone=CELL, intake_request_id=uuid4()), None)["job"]
    [row] = pds_calendar_queue.listing(office, CELL, "dispatch", 0, 20)["items"]
    assert row["id"] == job["id"]
    card = queue_card(row)
    assert (card["phone"], card["cell_phone"]) == (LAND, CELL)
