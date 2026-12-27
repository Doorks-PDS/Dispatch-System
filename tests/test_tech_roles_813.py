"""Role consolidation, stable field records and unpriced paperwork."""
from concurrent.futures import ThreadPoolExecutor
import json
from types import SimpleNamespace as NS

from fastapi import HTTPException
import pytest

from app.routers import auth, pds_scheduling as roster
from app.services import pds_crew_profiles as crews
from app.services import pds_roles as roles
from app.services.employees_store import EmployeesStore
from app.services.user_store import UsersStore
from test_field_finance_797 import site


def seed(path, tags, employees=False):
    rows = []
    for idx, tag in enumerate(tags):
        row = dict(id=("emp-" if employees else "") + str(idx), name=f"Worker {idx}", role=tag,
                   active=idx != 2, old_history={"role":tag, "count":3}, updated_at="unchanged")
        if employees:
            row.update(login_user_id=str(idx), scheduling_profile={"ratings": {"Overall experience": 7}})
        else:
            row.update(username=f"worker{idx}", password_hash="existing", pin_hash="existing-pin",
                       session_revision="do-not-change", resume_revision="do-not-change")
        rows.append(row)
    directory = dict(version=7, extra={"keep": True}, items=rows)
    path.write_text(json.dumps(directory))
    return directory


def test_atomic_role_migration_preserves_each_person_and_their_records(tmp_path, monkeypatch):
    monkeypatch.setenv("DOORKS_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("PDS_CREW_DEFAULTS", raising=False)
    # Different labels across the login directory and linked employees.
    users = seed(tmp_path/"users.json", ["lead", "tech", "hybrid", "office", "office_admin", "tech"])
    staff = seed(tmp_path/"employees.json", ["tech", "hybrid", "Lead Tech", "office", "office_admin", "tech"], True)
    calendar = tmp_path/"calendar.json"
    history = json.dumps({"jobs":[{"assigned_employee_ids":["emp-0","emp-1"], "created_by_role":"lead"}]})
    calendar.write_text(history)
    assert auth.ROLES == ("office_admin", "office", "tech")
    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(lambda cls: cls(tmp_path), [UsersStore, EmployeesStore] * 10))
    stores = NS(users_store=UsersStore(tmp_path), employees_store=EmployeesStore(tmp_path))
    for directory, original in ((stores.users_store, users), (stores.employees_store, staff)):
        persisted = json.loads(directory.path.read_text())
        assert json.loads(directory.backup_path.read_text()) == original
        assert [r["role"] for r in persisted["items"]] == ["tech","tech","tech","office","office_admin","tech"]
        # Reconstruct the old roles using only the private journal. Every other
        # key, credential, link, active flag, timestamp and history must match.
        prior = persisted.pop("field_role_history_813")
        assert len(prior) == 2
        for change in prior:
            next(r for r in persisted["items"] if r["id"] == change["id"])["role"] = change["role"]
        assert persisted == original
    mtimes = [s.path.stat().st_mtime_ns for s in (stores.users_store, stores.employees_store)]
    people = roster.active_people(stores)
    assert [(p["id"], p["role"]) for p in people] == [
        ("emp-0","tech"),("emp-1","tech"),("emp-3","office"),("emp-4","office_admin"),("emp-5","tech")]
    assert all("field_role_history_813" not in p for p in people + stores.users_store.list_users())
    assert [s.path.stat().st_mtime_ns for s in (stores.users_store, stores.employees_store)] == mtimes
    assert calendar.read_text() == history
    profiles = crews.profiles(people, stores.employees_store.list(), stores)
    assert {p for p, v in profiles.items() if v.get("can_lead_crew")} == {"emp-0","emp-1"}
    stores.employees_store.update("emp-0", {"scheduling_profile":{"can_lead_crew":False}})
    stores.employees_store.update("emp-1", {"scheduling_profile":{"crew_preference":"partner_required"}})
    profiles = crews.profiles(people, stores.employees_store.list(), stores)
    assert not crews.may_lead(profiles["emp-0"]) and not crews.may_lead(profiles["emp-1"])
    with pytest.raises(ValueError, match="last active"):
        stores.users_store.update_user("4", role="tech")


@pytest.mark.parametrize("kind", [UsersStore, EmployeesStore])
def test_legacy_backup_recovery_and_retry_after_interruption(tmp_path, monkeypatch, kind):
    import app.services.user_store as logins
    import app.services.employees_store as employees
    monkeypatch.setenv("DOORKS_DATA_DIR", str(tmp_path))
    module = logins if kind is UsersStore else employees
    path = tmp_path/("users.json" if kind is UsersStore else "employees.json")
    original = seed(path, ["hybrid","office_admin"], kind is EmployeesStore)
    with monkeypatch.context() as m:
        def write_failed(target, payload):
            raise OSError("test interrupted before replacement")
        m.setattr(module, "_write_json", write_failed)
        with pytest.raises(OSError):
            kind(tmp_path)
        assert json.loads(path.read_text()) == original
    first = kind(tmp_path)
    assert json.loads(first.backup_path.read_text()) == original
    path.write_text("interrupted write")
    restored = kind(tmp_path)._load()
    assert restored["items"][0]["role"] == "tech"
    assert restored["field_role_history_813"] == [dict(id=original["items"][0]["id"], role="hybrid")]
    assert restored["items"][1] == original["items"][1]
    assert json.loads(first.backup_path.read_text()) == original


@pytest.mark.parametrize("role", ["tech","lead","hybrid","Lead Technician","TECH"])
def test_new_or_cached_forms_only_issue_tech(role):
    from uuid import uuid4
    new_user = roster.EmployeeIntake(request_id=uuid4(), name="Test User", username="test",
                                     role=role, password="synthetic", pin="1234")
    assert new_user.role == "tech"
    roles.require_job_author(new_user.role)
    assert not roles.can_view_prices(NS(state=NS(auth_role="office_admin", auth_user={"role":role})))
    with pytest.raises(HTTPException):
        roles.require_job_author("unknown")


@pytest.mark.parametrize("role", ["tech","lead","hybrid"])
def test_paperwork_index_only_finds_public_label_matches(site, role):
    api, jobs = site
    jobs[0]["address"] = "120 North St"
    api.headers["role"] = role
    path = "/documents/field-index"
    expected = dict(id="j", job_number="1126-17", customer="Test & Co", address="120 North St",
                    documents=["Invoice I7","Estimate E1"])
    for q in ("", "north", "1126-17", "test i7", "E1"):
        response = api.get(path, params={"q":q})
        assert response.status_code == 200 and "no-store" in response.headers["cache-control"]
        assert response.json() == {"items":[expected], "more":False}
    for q in ("998", "PRIVATE", "other", "7.7", "cost", "tax", "991"):
        assert api.get(path, params={"q":q}).json()["items"] == []
    jobs.append(dict(jobs[0], id="second"))
    assert api.get(path).json()["items"] == [dict(expected, documents=["Invoice I7"])]
    assert api.get(path, headers={"platform":"sdc"}).status_code == 403
    assert api.get(path, headers={"role":"unknown"}).status_code == 403
    api.headers.pop("role")
    assert api.get(path).status_code == 401


@pytest.mark.parametrize("role", ["tech", "lead", "hybrid"])
def test_assignment_filter_uses_signed_employee_link_for_every_visit(site, role):
    api, jobs = site
    api.headers["role"] = role
    api.app.state.employees_store = NS(list=lambda: [
        dict(id="person", role=role, name="Assigned Tech", login_user_id="staff"),
        dict(id="other", role="tech", name="Other Tech", login_user_id="second"),
    ])
    api.app.state.users_store = NS(list_users=lambda: [
        dict(id="staff", role=role, name="Assigned Tech"),
        dict(id="second", role="tech", name="Other Tech"),
    ])
    path = "/documents/field-index?mine=true"
    jobs[0].update(assigned_employee_ids=["other"], date="2026-12-07")
    assert api.get(path).json()["items"] == []
    jobs[0]["schedule_visits"] = [dict(id="later", date="2026-12-08", employee_ids=["person"])]
    found = api.get(path).raise_for_status().json()["items"]
    assert [r["id"] for r in found] == ["j"]
    assert set(found[0]["documents"]) == {"Estimate E1", "Invoice I7"}
    jobs[0]["assigned_employee_ids"] = ["person"]
    assert len(api.get(path).json()["items"]) == 1
    jobs[0]["status"] = "Cancelled"
    assert api.get(path).json()["items"] == []


@pytest.mark.parametrize("role", ["tech", "lead", "hybrid"])
def test_contact_edits_preserve_office_fields_and_addresses(tmp_path, monkeypatch, role):
    from app.routers import addresses, crm
    from app.services import pds_mail_workspace, pds_business_mail
    from app.services.crm_store import CRMStore
    from app.services.address_store import AddressStore
    monkeypatch.setenv("DOORKS_DATA_DIR", str(tmp_path))
    books = NS(crm_store=CRMStore(tmp_path), address_store=AddressStore(tmp_path),
               require_key=lambda _: "office_admin")
    req = NS(app=NS(state=books), session={"active_platform":"pds"},
             state=NS(auth_user={"id":"worker","role":role}, auth_role=roles.effective_role(role)))
    billing = dict(invoice_email="ap@example.test", invoice_cc="cc@example.test",
                   billing_address="10 Billing Way", payment_terms="Net 60")
    customer = books.crm_store.create_customer(dict(company_name="Sample North", **billing,
                                                    notes="West entrance.\nLabor charge $400"))
    site = books.address_store.create(dict(address="12 Service Road", customer_id=customer["id"]))
    contact = books.crm_store.create_contact(dict(customer_id=customer["id"], company_name="Sample North",
                                                name="Customer", email="site@example.test", notes="Call ahead"))
    for key in billing:
        for value in ("", "updated"):
            with pytest.raises(HTTPException) as error:
                crm.update_customer(req, customer["id"], crm.CustomerCreate(**{key:value}))
            assert error.value.status_code == 403
        for action in (crm.create_customer, crm.intake_customer):
            with pytest.raises(HTTPException) as error:
                action(req, crm.CustomerCreate(company_name="Second customer", **{key:"updated"}))
            assert error.value.status_code == 403
    for update, body in ((crm.update_contact, crm.ContactCreate(phone_number="555-0101")),
                         (crm.update_customer, crm.CustomerCreate(phone_number="555-0102"))):
        item = update(req, contact["id"] if update == crm.update_contact else customer["id"], body)["item"]
        assert not set(item).intersection(billing)
        assert "$400" not in str(item)
    with pytest.raises(HTTPException) as error:
        addresses.delete_address(req, site["id"])
    assert error.value.status_code == 403
    assert books.address_store.saved_for_customer(customer["id"], "Sample North")[0]["id"] == site["id"]
    books.calendar_store = NS(list_jobs=lambda: [dict(customer_id=customer["id"], address="1 Example Ave · $493")])
    monkeypatch.setattr(pds_business_mail, "_suppliers", lambda _: [])
    monkeypatch.setattr(pds_business_mail, "account_directory", lambda _: {"items": []})
    for picker in (pds_mail_workspace.customers, pds_business_mail.directory):
        field_options = str(picker(req))
        assert "site@example.test" in field_options and "$493" not in field_options
        assert all(sensitive not in field_options for sensitive in billing.values())
    [visible] = pds_mail_workspace.customers(req)
    assert set(visible["addresses"]) == {"12 Service Road", "1 Example Ave"}
    req.state.auth_role = req.state.auth_user["role"] = "office"
    assert "ap@example.test" in str(pds_business_mail.directory(req))
    [options] = pds_mail_workspace.customers(req)
    assert "10 Billing Way" in options["addresses"] and "ap@example.test" in str(options["contacts"])
    [after] = crm.list_customers(req)["items"]
    [person] = crm.list_contacts(req)["items"]
    assert {k:after[k] for k in billing} == billing
    assert after["notes"] == customer["notes"] and after["phone_number"] == "555-0102"
    assert person["phone_number"] == "555-0101" and person["email"] == contact["email"]
    assert person["notes"] == "Call ahead" and person["customer_id"] == customer["id"]
    update = crm.update_customer(req, customer["id"], crm.CustomerCreate(payment_terms="Net 45"))
    assert update["item"]["payment_terms"] == "Net 45"
