"""Partial office checks belong to one reviewer and one exact working copy."""
import json

import pytest
from fastapi import HTTPException

from app.services import pds_moses_batch as board
from test_board_estimate_812 import prepare, row
from test_board_quick_edit_813 import read, save
from test_pds_billing_board_725 import invoice as invoice
from test_pds_conversation_615 import ctx as ctx


NOTES = ["Confirm reported part and quantity · G-225", "Verify the callout time."]


def sample(case, *, missing_terms=False):
    req, job = case
    prepare(case)
    path = board.packet_path(req, job["id"], "invoice")
    packet = json.loads(path.read_text())
    packet["issues"] = NOTES.copy()
    if missing_terms:
        packet["editor"]["terms"] = ""
        packet["issues"].append("Select payment terms.")
    path.write_text(json.dumps(packet))
    return path


@pytest.mark.parametrize("role", ["office", "office_admin"])
@pytest.mark.parametrize("first", [0, 1])
def test_partial_saved_checks_do_not_approve_a_draft(invoice, first, role):
    req, job = invoice
    req.state.auth_role = role
    req.state.auth_user = {**req.state.auth_user, "role": role}
    path = sample(invoice, missing_terms=True)
    current = row(invoice)
    entry = read(req, current)
    assert entry["checks"] == NOTES and not entry["acknowledged"]
    fields = dict(entry["editor"], terms="Net 60")
    fields["items"][0]["qty"] = 3
    fields["items"].append(dict(code="G-225", kind="part", description="Guide", qty=2, rate=10, taxable=True))
    partial = save(req, current, fields, [NOTES[first]])
    assert partial["issues"] == NOTES and not partial["can_stage"] and not partial["email_ready"]
    reopened = read(req, partial)
    assert reopened["editor"] == fields
    assert reopened["acknowledged"] == [NOTES[first]]
    assert "reviewed_by" not in json.loads(path.read_text())
    for override in (False, True):
        with pytest.raises(HTTPException):
            board.stage_delivery(req, "invoice", job["id"], "", partial["revision"], verified_lines=override)
    with pytest.raises(HTTPException):
        save(req, current, fields, NOTES)
    final = save(req, partial, fields, NOTES)
    assert final["can_stage"] and not final["issues"]
    packet = json.loads(path.read_text())
    assert packet["confirmed_lines"] == NOTES and "quick_progress" not in packet
    assert not req.app.state.documents_store.list_indexed_documents()


@pytest.mark.parametrize("change", ["other_user", "external_edit", "full_editor", "uncheck"])
def test_progress_cannot_follow_a_different_user_or_edited_packet(invoice, change):
    req, job = invoice
    path = sample(invoice)
    current = row(invoice)
    fields = read(req, current)["editor"]
    partial = save(req, current, fields, NOTES[:1])
    if change == "other_user":
        req.state.auth_user = {**req.state.auth_user, "id": "office-other"}
    elif change == "external_edit":
        packet = json.loads(path.read_text())
        packet["editor"]["items"][0]["qty"] = 10
        path.write_text(json.dumps(packet))
    elif change == "full_editor":
        board.save(req, "invoice", job["id"], partial["revision"], dict(terms="New terms"), False)
    else:
        save(req, partial, fields, [])
    latest = row(invoice)
    assert not read(req, latest)["acknowledged"]
    assert not latest["can_stage"] and latest["issues"] == NOTES


@pytest.mark.parametrize("ack", [[NOTES[0], NOTES[0]], NOTES[::-1], ["not on this draft"], NOTES + ["extra"]])
def test_stale_and_duplicate_confirmations_cannot_be_saved(invoice, ack):
    req, _ = invoice
    path = sample(invoice)
    before = path.read_bytes()
    current = row(invoice)
    with pytest.raises(HTTPException) as exc:
        save(req, current, read(req, current)["editor"], ack)
    assert exc.value.status_code == 409 and path.read_bytes() == before
