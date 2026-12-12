from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.routers import calendar
from app.services import pds_mail_signature as signature
from app.services.crm_store import CRMStore
from app.services.address_store import AddressStore
from test_pds_conversation_615 import ctx


@pytest.fixture
def office(ctx):
    request, _ = ctx
    request.app.state.crm_store = CRMStore(request.app.state.project_root)
    request.app.state.address_store = AddressStore(request.app.state.project_root)
    return request


@pytest.mark.parametrize("kind,status", [("dispatch", "Dispatch"), ("sales_lead", "Sales Lead")])
def test_saved_ticket_registers_people_once_in_their_company(office, kind, status):
    crm = office.app.state.crm_store
    other = crm.intake_customer({"company_name": "Other Company"})
    crm.intake_contact(other, {"name": "Jordan"})
    payload = calendar.JobCreate(kind=kind, status=status, date="", intake_request_id=uuid4(),
        customer="First Customer", contact="Jordan", email="jordan@example.test",
        caller_name="Robin", address="Site address only")
    def submit(_):
        return calendar.create_job(office, payload, None)["job"]
    with ThreadPoolExecutor(2) as pool:
        first, replay = pool.map(submit, range(2))
    assert first["id"] == replay["id"]
    people = {c["name"]: c for c in crm.list_contacts(customer_id=first["customer_id"])}
    assert set(people) == {"Jordan", "Robin"}
    assert first["contact_id"] == people["Jordan"]["id"]
    assert first["caller_contact_id"] == people["Robin"]["id"]
    assert people["Jordan"]["email"] == "jordan@example.test"
    assert crm.list_contacts(customer_id=other["id"])[0]["id"] != first["contact_id"]
    assert not office.app.state.address_store.list(saved_only=True)


def test_contact_must_belong_to_customer_and_anonymous_site_is_allowed(office):
    crm = office.app.state.crm_store
    data = calendar.JobCreate(kind="dispatch", date="", intake_request_id=uuid4(), contact="New person")
    before = office.app.state.calendar_store.list_jobs()
    with pytest.raises(HTTPException, match="customer name"):
        calendar.create_job(office, data, None)
    assert not crm.list_contacts() and office.app.state.calendar_store.list_jobs() == before
    job = calendar.create_job(office, data.model_copy(update={"contact": "", "customer": "New Company"}), None)["job"]
    assert job["customer_id"] and not crm.list_contacts()


def test_ambiguous_names_stay_under_their_own_profile(office):
    crm = office.app.state.crm_store
    company = crm.intake_customer({"company_name": "Example Property"})
    for email in ("a@example.test", "b@example.test"):
        crm.intake_contact(company, {"name": "Pat", "email": email}, adding=True)
    with pytest.raises(ValueError, match="Several contacts"):
        crm.register_ticket_people({"customer": "Example Property", "contact": "New Person", "caller_name": "Pat"})
    fields = {"customer": " Example  Property ", "contact": "Pat", "email": "b@example.test", "caller_name": "pat"}
    crm.register_ticket_people(fields)
    assert fields["contact_id"] == fields["caller_contact_id"]
    assert len(crm.list_contacts()) == 2


def test_forwarder_reply_address_does_not_become_the_site_contacts_email(office):
    crm = office.app.state.crm_store
    fields = {"customer": "Example Customer", "email": "buyer@example.test", "contact": "Site Manager",
              "site_contact_email": "", "_intake_directory": crm, "pds_register": True, "kind": "dispatch"}
    job = office.app.state.calendar_store.create_job(fields, intake_id="center-fixture")
    person, = crm.list_contacts(customer_id=job["customer_id"])
    assert person["email"] == "" and job["email"] == "buyer@example.test"


def test_existing_html_and_department_signatures_survive_repeated_processing():
    base = {"from": "Moses <moses@prioritydoors.com>", "reply_to": "moses@prioritydoors.com",
            "cc": ["office@example.test"], "to": ["customer@example.test"]}
    msg = {**base, "text": "Work is scheduled.", "html": "<html><body><b>Work is scheduled.</b></body></html>"}
    signature.apply(msg)
    once = msg.copy()
    signature.apply(msg)
    assert once == msg
    assert msg["html"].count('data-pds-moses-disclosure') == 0
    assert msg["html"].endswith("</p></body></html>") and "<b>Work is scheduled.</b>" in msg["html"]
    assert all(msg[k] == base[k] for k in base)
    old = {**base, "from": "Office <office@example.test>", "text": "Your estimate is attached."}
    before = old.copy()
    signature.apply(old)
    assert old == before
    assert signature.signed_text("") == ""
