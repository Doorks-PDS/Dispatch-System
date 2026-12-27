"""Unconfirmed sends stay visible without allowing another delivery or a manual override."""
import pytest
from fastapi import HTTPException

from app.services import moses_email_transport as transport, pds_moses_batch as board
from test_billing_outbox_809 import ready, invoice, ctx, review, approve


def test_uncertain_invoice_requires_review_before_a_new_batch(ready, monkeypatch):
    req, job, _, captured = ready

    def timeout(*args, **kwargs):
        captured.append("unconfirmed")
        raise TimeoutError()

    monkeypatch.setattr(transport, "send_resend_attachment", timeout)
    preview = review(req, job)
    number = preview["number"]
    assert approve(req, preview)["state"] == "uncertain"
    before = board.mail._file(req).read_bytes()
    for saved in (False, True):
        row = next(r for r in board.rows(req, saved=saved) if r["number"] == number)
        assert row["delivery_lane"] == "Check delivery" and row["delivery_hold"]
        assert not row["email_ready"] and not row["can_stage"]
        assert "unconfirmed" in row["issues"][0] and "bounced" not in str(row).lower()
    for method in ("upload", "email"):
        with pytest.raises(HTTPException, match="Check delivery") as exc:
            board.record_upload(req, "invoice", number, row["upload_version"], True, method)
        assert exc.value.status_code == 409
    with pytest.raises(HTTPException):
        approve(req, preview)
    with pytest.raises(HTTPException):
        review(req, job)
    assert board.mail._file(req).read_bytes() == before
    assert not board.upload_status(req, "invoice", number)["method"]
    assert not req.app.state.calendar_store.get_job(job["id"]).get("invoice_number")
    event, = board.mail.history(req, "invoice", number)
    assert event["delivery_status"] == "not_confirmed" and event["can_resolve_unsent"]
    board.mail.resolve_unsent(req, event["id"], event["resolution_fingerprint"], number, True)
    row = next(r for r in board.rows(req) if r["number"] == number)
    assert not row.get("delivery_hold") and row["delivery_lane"] == "Ready to email"
    assert captured == ["unconfirmed"]


@pytest.mark.parametrize("state", ["sending", "uncertain"])
def test_standalone_estimate_hold_is_scoped_to_the_document(ready, state):
    req, _, _, captured = ready
    for number in ("RE08141", "RE08142"):
        req.app.state.documents_store.create_pdf("estimate", dict(
            number=number, customer="Example", date="2026-12-07", work="Adjust closer.",
            items=[dict(code="LABOR", description="Labor", qty=1, rate=90, taxable=False)],
            terms="Net 30", tax_rate=0))
    snapshot = dict(kind="estimate", number="RE08141")
    board.mail._save(board.mail._file(req), [dict(snapshot=snapshot, state=state),
                                            dict(snapshot=snapshot, state="pending")])
    rows = {r["number"]: r for r in board.rows(req, saved=True)}
    assert rows["RE08141"]["delivery_hold"] and rows["RE08141"]["bucket"] == "Check delivery"
    assert not rows["RE08142"].get("delivery_hold") and rows["RE08142"]["bucket"] == "Saved document"
    assert not captured
