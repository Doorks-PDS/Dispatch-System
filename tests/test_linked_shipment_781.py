import json
from datetime import datetime, timezone

import pytest

from app.routers import pds_calendar_queue as queue, pds_moses_center as center
from app.services.job_history import display_jobs
from app.services.pds_shipment_tracking import expected_date
from test_moses_office_662 import ctx, desk


@pytest.mark.parametrize("message,eta", [
    ("Scheduled delivery: Tuesday, December 15, 2026", "2026-12-15"),
    ("Expected delivery in 2 days", "2026-12-16"),
    ("Arrives tomorrow", "2026-12-15"),
    ("ETA: January 2", "2027-01-02"),
    ("Estimated arrival: 12/18/26", "2026-12-18"),
    ("Ship date: 2026-12-15. Payment due 12/18/2026.", ""),
    ("Estimated delivery: 02/30/2026", ""),
])
def test_delivery_language(message, eta):
    assert expected_date(message, datetime(2026, 12, 14, 18, tzinfo=timezone.utc)) == eta


def test_reviewed_updates_reach_only_linked_job_and_queue(desk):
    req, _ = desk
    req.state.auth_role = "office_admin"
    req.session["accounting_pin_user"] = req.state.auth_user["id"]
    store = req.app.state.calendar_store
    jobs = [store.create_job(dict(customer=name, date="2026-12-14", status="Dispatch")) for name in ("One", "Two")]
    folder = req.app.state.data_dir / "pds_purchase_orders"
    folder.mkdir(exist_ok=True)
    path = folder / "records.json"
    path.write_text(json.dumps([dict(id="po", status="Ordered", po_number="PO-00900", job_id=jobs[0]["id"])]))

    def approve(day, detail, tracking="999999991234"):
        data = center.Input(subject="Shipment update PO-00900", sender="ship@example.test",
                            body=f"FedEx tracking #{tracking}. " + detail)
        ident = center.store(req, data, "notice-" + str(day), mail={"received_at": f"2026-12-{day}T18:00:00Z"})
        row = next(r for r in center.index(req)["items"] if r["id"] == ident)
        center.record_tracking(req, ident, center.TrackingReview(version=row["version"], order_id="po", tracking=row["tracking"]))

    def labels():
        ticket, other = display_jobs(req, jobs)
        assert "shipment_labels" not in other
        rows = queue.listing(req, "", "parts_on_order", 0, 20)["items"]
        assert next(r for r in rows if r["id"] == ticket["id"])["shipment_labels"] == ticket["shipment_labels"]
        return ticket["shipment_labels"]

    approve(15, "Expected delivery December 18, 2026")
    assert store.get_job(jobs[0]["id"])["status"] == "Parts on Order"
    approve(14, "Expected delivery December 16, 2026")
    assert len(labels()) == 1 and "Dec 18, 2026" in labels()[0]
    approve(16, "Estimated delivery pending")
    assert "999999991234" in labels()[0] and "Expected" not in labels()[0]
    approve(17, "Expected delivery December 19, 2026", "999999991235")
    assert len(labels()) == 2 and "Dec 19, 2026" in labels()[1]
    assert "Expected" not in labels()[0]
    queue.reopen(jobs[0]["id"], req)
    approve(18, "Expected delivery tomorrow")
    assert store.get_job(jobs[0]["id"])["status"] == "Dispatch"
