from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
import time
import pytest
from fastapi import HTTPException

from app.routers import door_logs
from app.services.calendar_store import CalendarStore
from app.services.door_logs_store import DoorLogsStore
from app.services.pds_door_compilation import DoorCompiler, infer_scope, opening_key
from app.services.pds_office_review import door_answer


@pytest.fixture
def books(tmp_path, monkeypatch):
    monkeypatch.setenv("DOORKS_DATA_DIR", str(tmp_path))
    cal = CalendarStore(tmp_path)
    store = DoorLogsStore(tmp_path)
    return cal, store, DoorCompiler(cal, store)


def ticket(cal, name="Properties", address="1 Office Road, Ste 12", cid="a", **data):
    return cal.create_job(
        dict(customer=name, address=address, customer_id=cid, date="2026-12-03", **data)
    )


def field(cal, job, location, **values):
    base = dict(
        door_location=location,
        door_type="Storefront Door",
        form_date="2026-12-05",
        technician_name="Tech A",
        time_in="08:00",
        time_out="09:00",
        tech_notes="Replaced closer.",
    )
    base.update(values)
    return cal.add_completion_form(job["id"], base)


def office(books, role="office"):
    cal, store, compiler = books
    return SimpleNamespace(
        state=SimpleNamespace(auth_user={"id": "r"}, auth_role=role),
        session={"active_platform": "pds"},
        app=SimpleNamespace(
            state=SimpleNamespace(door_compiler=compiler, calendar_store=cal, door_logs_store=store)
        ),
    )


@pytest.mark.parametrize(
    "first,second",
    [
        ("Main entrance", "Front doors"),
        ("Rear doors", "Back entrance"),
        ("Patio entry", "Patio door"),
        ("Side door #2", "Side entrance 2"),
        ("South Main Entrance", "South Front doors"),
    ],
)
def test_opening_aliases(first, second):
    assert opening_key(first) == opening_key(second)


@pytest.mark.parametrize(
    "description",
    [
        "Repair both front and rear storefront doors",
        "Main entry door",
        "Front door #2, repair storefront door",
        "Replace the north front automatic door",
        "No access at the main desk, glass door elsewhere",
    ],
)
def test_no_guess_on_multiple_or_incomplete_job_scope(description):
    assert infer_scope(description) == ("", "")


def test_repeated_visits_and_separate_locations_companies_suites_and_types(books):
    cal, store, compiler = books
    a = ticket(cal)
    f = field(
        cal,
        a,
        "Main entrance",
        parts_used="1x surface closer",
        additional_recommendations="Replace hinge",
    )
    b = ticket(cal, address="1 Office Rd. Suite 12")
    field(cal, b, "Front doors")
    for location in ("Side entrance", "Patio doors", "Rear door", "Back entrance"):
        field(cal, b, location)
    different = ticket(cal, cid="b")
    field(cal, different, "Main entry")
    other_suite = ticket(cal, address="1 Office Road, Ste 15")
    field(cal, other_suite, "Main entry")
    field(cal, a, "Main entry", door_type="Automatic Door")
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda _: compiler.refresh(), range(2)))
    rows = store.load()
    front = next(r for r in rows if r["door_location"] == "Main entrance")
    assert len(rows) == 7 and len(front["history"]) == 2
    assert [h["parts_used"] for h in front["history"] if h["completion_form_id"] == f["id"]] == [
        "1x surface closer"
    ]
    before = store.path.read_bytes()
    compiler.refresh()
    assert store.path.read_bytes() == before
    cal.update_completion_form(a["id"], f["id"], {"tech_notes": "New revision"})
    compiler.refresh()
    revised = next(r for r in store.load() if r["id"] == front["id"])
    assert len(revised["history"]) == 2 and any(
        h["summary"] == "New revision" for h in revised["history"]
    )
    assert compiler.status()["review_count"] == 0


def test_manual_openings_and_ambiguous_numbered_openings(books):
    cal, store, compiler = books
    a = ticket(cal)
    for label in ("East leaf", "West leaf"):
        store.create(
            dict(
                customer=a["customer"],
                address=a["address"],
                door_location="Front entry",
                door_type="Storefront Door",
                door_id=label,
            )
        )
    field(cal, a, "Main entrance")
    field(cal, a, "Rear Door 1")
    field(cal, a, "Rear doors")
    field(cal, a, "Rear Door 2")
    field(cal, a, "3 door openings")
    compiler.refresh()
    assert len(store.load()) == 4
    assert compiler.status()["review_count"] == 3
    assert compiler.status()["linked"] == 2
    assert not any(r["history"] for r in store.load() if r.get("door_id"))
    assert all(v["job_id"] == a["id"] for v in compiler.status()["review"])


def test_manual_history_opt_out_deletion_and_saved_job_scope(books):
    cal, store, compiler = books
    a = ticket(cal, job_notes="Please repair the front storefront door.")
    b = ticket(cal, address="21 Doctor Lane")
    c = ticket(cal, address="21 Additional Way")
    skip = field(cal, b, "Side door", door_record_mode="skip")
    already = field(cal, c, "Patio door", door_record_mode="existing")
    manual = store.create(
        dict(
            customer="Properties",
            address=c["address"],
            door_location="Patio entry",
            door_type="Storefront Door",
            history=[
                dict(source_key=f'completion_form:{c["id"]}:{already["id"]}', summary="Manual note")
            ],
        )
    )
    compiler.refresh()
    generated = next(r for r in store.load() if r.get("compiled_opening"))
    assert generated["history"][0]["source_type"] == "job_scope" and not generated["last_service_date"]
    assert len(store.load()) == 2 and compiler.status()["review_count"] == 0
    form = field(cal, a, "Front door")
    compiler.refresh()
    generated = next(r for r in store.load() if r.get("compiled_opening"))
    assert [h["completion_form_id"] for h in generated["history"]] == [form["id"]]
    assert (
        next(r for r in store.load() if r["id"] == manual["id"])["history"][0]["summary"]
        == "Manual note"
    )
    store.delete(generated["id"])
    compiler.refresh()
    assert [r["id"] for r in store.load()] == [manual["id"]]


def test_scope_changes_and_form_correction_rehome_with_provenance(books):
    cal, store, compiler = books
    a = ticket(cal)
    form = field(cal, a, "Side entrance")
    compiler.refresh()
    old = store.load()[0]
    store.update(old["id"], {"notes": "Staff documented a serial number"})
    cal.update_job(
        a["id"], {"customer": "New customer", "customer_id": "new", "address": "99 Elsewhere St"}
    )
    cal.update_completion_form(a["id"], form["id"], dict(door_location="Rear entrance"))
    compiler.refresh()
    rows = store.load()
    prior = next(r for r in rows if r["id"] == old["id"])
    assert not prior["history"] and prior["notes"] == "Staff documented a serial number"
    current = next(r for r in rows if r["customer"] == "New customer")
    assert current["history"][0]["id"] == old["history"][0]["id"]
    assert current["door_location"] == "Rear entrance"
    assert prior["work_performed"] == "" and prior["last_technician"] == ""


def test_moses_and_office_endpoints_and_automatic_worker(books):
    cal, store, compiler = books
    a = ticket(cal, address="17 Test Street")
    field(cal, a, "Front entry")
    compiler.start()
    try:
        req = office(books)
        assert door_logs.refresh_compilation(req) == {"queued": True}
        for _ in range(100):
            if compiler.status()["updated"]:
                break
            time.sleep(0.015)
        assert door_logs.compilation(req, 0)["linked"] == 1
        assert (
            "front"
            in door_answer(req, "Show door records for the main entrance", None)["answer"].lower()
        )
        assert "queued" in door_answer(req, "Compile door records from jobs", None)["answer"]
        with pytest.raises(HTTPException):
            door_logs.refresh_compilation(office(books, "tech"))
        req.session["active_platform"] = "sdc"
        with pytest.raises(HTTPException):
            door_logs.compilation(req, 0)
    finally:
        compiler.stop()
