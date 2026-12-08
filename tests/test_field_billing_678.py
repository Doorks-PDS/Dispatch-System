from io import BytesIO

import pytest
from pypdf import PdfReader

from app.routers.documents import generate_description_from_data
from app.services import pds_address_tax, pds_purchase_order_pdf
from app.services.calendar_store import CalendarStore
from app.services.timecards_store import TimeCardsStore
from app.services.timeoff_store import TimeOffStore
from test_pds_invoice_tax_656 import provider


@pytest.mark.parametrize("address", [
    "7067 Friars Road San Diego",
    "7067 Friars Road San Diego California",
    "7067 Friars Road, San Diego, CA",
    "7067 Friars Road San Diego 92108",
    "7067 Friars Road San Diego CA 92108",
])
def test_verified_address_across_formats(monkeypatch, address):
    # Verify the address and rate interface against a simulated agency response.
    provider(monkeypatch, matched="7067 Friars Rd, San Diego, CA 92108")
    assert pds_address_tax.lookup(address)["percent"] == 8.75
    provider(monkeypatch, matched="7069 Friars Rd, San Diego, CA 92108")
    assert "percent" not in pds_address_tax.lookup(address)


def test_two_recommendations_saved_at_same_time():
    lobby = dict(created_at="2026-12-04T17:00:00Z", door_location="Lobby", recommendations="Replace the closer.")
    rear = dict(lobby, door_location="Rear exit", recommendations="Install a latch guard.")
    result = generate_description_from_data(dict(doc_type="estimate", recommendation_forms=[lobby, rear, lobby]))
    assert result.lower().count("replace the closer.") == result.lower().count("install a latch guard.") == 1
    assert "Lobby" in result and "Rear exit" in result


def test_sick_days_follow_the_request_across_months(tmp_path, monkeypatch):
    monkeypatch.setenv("DOORKS_DATA_DIR", str(tmp_path))
    leave, cards = TimeOffStore(tmp_path), TimeCardsStore(tmp_path)
    workers = [dict(id="a", name="Sam Service"), dict(id="b", name="Ali Service")]
    def batch(people, approved):
        return leave.record_sick_batch(people,"2026-11-30","2026-12-01","actor",approved=approved)
    original = batch(workers[:1], False)[0][0]
    assert cards.list(month="2026-11")[0]["linked_timeoff_id"] == original["id"]
    assert len(batch(workers, True)) == 2
    assert not any(new for _, new in batch(workers, True))
    december = cards.list(month="2026-12")
    assert len(december) == 2 and all(row["status"] == "approved" and not row["use_pto"] for row in december)
    # A later overlap rolls back the entire batch, including the first eligible employee.
    with pytest.raises(ValueError):
        leave.record_sick_batch([dict(id="c",name="Lee"), workers[0]], "2026-12-01", "2026-12-02", "office", approved=True)
    assert len(leave.list_items()) == 2
    leave.update_item(original["id"], {"status":"denied"})
    assert [r["employee_id"] for r in cards.list(month="2026-12")] == ["b"]


def test_unplacing_preserves_other_visits(tmp_path,monkeypatch):
    monkeypatch.setenv("DOORKS_DATA_DIR", str(tmp_path))
    store=CalendarStore(tmp_path)
    job=store.create_job(dict(kind="dispatch",customer="Test",date="2026-12-07",status="Scheduled"))
    visit=dict(id="other",date="2026-12-09",employee_ids=["tech2"])
    job=store.update_job(job["id"],dict(schedule_visits=[visit],assigned_employee_ids=["tech1"]))
    args=(job["id"],job["date"],job["status"])
    with pytest.raises(ValueError):
        store.move_to_open_work(*args,"old-version",{})
    result=store.move_to_open_work(*args,job["updated_at"],{})
    assert result["date"] == "" and result["status"] == "Dispatch"
    assert result["assigned_employee_ids"] == ["tech1"]
    assert result["schedule_visits"] == [visit]
    assert store.move_to_open_work(*args,job["updated_at"],{}) == result


def test_vendor_pdf_paginates_and_excludes_internal_fields():
    snap=dict(number="PO-TEST", date="2026-12-04",vendor="Fixture Hardware",ship_to="PDS office",
              notes="PRIVATE TEST NOTE",created_at="2026-12-04T23:45:00",total="1200",
              lines=[(f"Closer arm {i}", "1", "20") for i in range(60)],
              print_fields=dict(prepared_by="Example Buyer",codes=["PART-01"]*60,units=["each"]*60))
    pdf=PdfReader(BytesIO(pds_purchase_order_pdf.render(snap)))
    assert len(pdf.pages)>1
    text=" ".join(page.extract_text() for page in pdf.pages)
    for value in ("Example Buyer","PO-TEST","Fixture Hardware","Closer arm 59","$1,200.00","PART-01"):
        assert value in text
    assert "PRIVATE TEST NOTE" not in text and "23:45" not in text


def test_invoice_keeps_different_visits_in_order_and_skips_proposed_work():
    first = dict(form_date="2026-12-01", door_location="Main entrance", door_type="Storefront door",
                 tech_notes="Inspected the closer. Found a leaking closer.", time_in="09:00")
    last = dict(first, form_date="2026-12-03", tech_notes="Replaced the closer. Adjusted the sweep.")
    proposal = dict(first, form_kind="recommendation", tech_notes="Replaced the rear hinges.")
    doc = generate_description_from_data(dict(doc_type="invoice", status="Complete",
        completion_forms=[last, first, proposal, last]))
    early, later = doc.split("Trip 2 · 2026-12-03")
    assert "Trip 1 · 2026-12-01" in early and "leaking closer" in early
    assert "replaced" not in early.lower() and later.lower().count("replaced the closer") == 1
    assert "rear hinges" not in doc and doc.count("***** JOB COMPLETE *****") == 1
