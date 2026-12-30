"""Fictional, noisy field reports through the real Draft Board and Dispatch generators."""

from copy import deepcopy
import re

import pytest

from app.routers import documents
from app.services import pds_moses_batch as board, pds_service_copy as copy
from test_pds_billing_board_725 import invoice
from test_pds_conversation_615 import ctx


def field(note="", **values):
    return dict({
        "door_location": "North entry",
        "door_type": "Storefront Door",
        "form_date": "2026-12-20",
        "time_in": "09:00",
        "time_out": "10:30",
        "form_kind": "completion",
        "technician_name": "Morgan Sample",
        "tech_notes": note,
    }, **values)


def wording(*forms, kind="invoice"):
    review = []
    data = dict(status="Complete", doc_type=kind, completion_forms=list(forms))
    original = deepcopy(data)
    work = documents.generate_description_from_data(data, office_review=review)
    assert data == original
    assert "Morgan Sample" not in work and "Taylor Example" not in work
    return work, review


@pytest.mark.parametrize("kind", ["estimate", "invoice"])
def test_dispatch_and_draft_board_render_same_selected_reports(invoice, monkeypatch, kind):
    req, job = invoice
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(documents, "call_openai_text", lambda *_: "")
    forms = [
        field("I checked the door and I found that the top pivot was loose. I tightened it.",
              recommendations="Replace the closer. Test it."),
        field("I tightened the upper pivot. I tested the door and it was working fine when I left.",
              technician_name="Taylor Example", recommendations="Replace closer and test for proper operation."),
    ]
    data = dict(job, completion_forms=forms, status="Complete")
    original = deepcopy(data)
    editor, _ = board.build(req, data, kind)
    dispatch = documents.auto_description(dict(job_id=job["id"], doc_type=kind, status="Complete",
                                               completion_forms=forms, recommendation_forms=[]), req, None)
    text = dispatch["description"].lower()
    assert text and editor["work"] == dispatch["description"] and data == original
    if kind == "invoice":
        assert text.count("tightened") == 1 and "technicians" in text and "verified proper operation" in text
        assert "when i" not in text and "replace" not in text
    else:
        assert text.count("test") == text.count("replace") == 1 and "tightened" not in text


@pytest.mark.parametrize("note, expected", [
    ("I adjusted the closer.", "The technician adjusted the closer."),
    ("I found the door dragging so I adjusted the pivots and then I tested it several times.",
     "The door was dragging. The technician adjusted the pivots and tested operation several times."),
    ("When I arrived I noticed the door was rubbing. After I adjusted the closer I tested the door "
     "and it closed and latched properly.",
     "The door was rubbing. The technician adjusted the closer, then tested the door and verified "
     "that it closed and latched properly."),
    ("I did a full inspection and I was able to adjust the strike but I couldn't get the door to latch.",
     "The technician performed a full inspection and adjusted the strike. The door would not latch."),
    ("I took the panel off, I adjusted the closer and I put it all back together. I didn't test it.",
     "The technician removed the panel, adjusted the closer, and reassembled the hardware. Operation was not tested."),
])
def test_dictated_actions_are_business_copy(note, expected):
    work, review = wording(field(note))
    assert expected in work and not re.search(r"\b(i|me|my|our|we|us)\b", work, re.I)
    if "not" in expected:
        assert review and "JOB COMPLETE" not in work
    else:
        assert not review and "JOB COMPLETE" in work


def test_unknown_comment_does_not_overwrite_an_independent_failure_or_leak_to_customer():
    work, review = wording(field("I could not repair the closer and I don't think this worked."))
    assert "Could not repair the closer." in work and "think" not in work and "JOB COMPLETE" not in work
    assert review


def test_purpose_does_not_prove_installation_or_operation():
    work, _ = wording(field("I removed the cover so I could install the sensor."))
    assert "removed the cover to install the sensor" in work
    assert not re.search(r"\b(installed|tested|verified)\b", work, re.I)


def test_technical_identifiers_are_not_pronouns():
    work, review = wording(field("I replaced a Class I controller and I adjusted the I-beam roller."))
    assert not review and "Class I controller" in work and "I-beam roller" in work


def test_unrecognized_personal_or_coarse_text_cannot_be_restored_by_provider():
    assert not copy.valid_invoice_edit("Adjusted the closer.", "We adjusted the closer.")
    assert not copy.valid_proposal_edit("Replace the closer.", "I will replace the closer.")
    assert not copy.valid_invoice_edit("Adjusted the closer.", "Adjusted the fucking closer.")


def test_return_visit_records_failure_and_recovery_separately():
    first = field("I inspected the door but I couldn’t get the door to latch.")
    last = field("I replaced the strike and I verified the door now latches.", form_date="2026-12-21")
    work, review = wording(last, first)
    assert not review and work.count("JOB COMPLETE") == 1
    assert work.index("Trip 1") < work.index("would not latch") < work.index("Trip 2") < work.index("replaced")


@pytest.mark.parametrize("reverse", [False, True])
def test_one_proposal_per_opening_with_one_documented_test(reverse):
    forms = [
        field("Rear storefront door #1 was dragging.", door_location="Rear storefront door #1",
              recommendations="Rear storefront door #1: replace closer and test it."),
        field("The door was dragging.", door_location="Rear door #1", technician_name="Taylor Example",
              recommendations="Replace the door closer. Test for proper operation. Test the door."),
        field(door_location="Rear door #1", door_type="", recommendations="Test operation."),
    ]
    work, review = wording(*(forms[::-1] if reverse else forms), kind="estimate")
    text = work.lower()
    assert not review and text.count("#1") == text.count("dragging") == 1
    assert text.count("replace") == text.count("test") == 1 and "test operation." in text


def test_distinct_doors_keep_specific_tests_and_do_not_enter_a_cross_opening_rewrite(monkeypatch):
    one = field(door_location="Rear door #1", recommendations="Replace the closer. Test operation.")
    two = field(door_location="Rear door #2", recommendations="Test the safety edge. Test the sensor 3 times.")
    work, review = wording(one, two, kind="estimate")
    assert not review and work.count("#1") == work.count("#2") == 1
    assert work.index("Replace".lower()) < work.index("#2") < work.index("safety edge")
    assert "sensor 3 times" in work
    monkeypatch.setattr(documents, "call_openai_text", lambda *_: pytest.fail("cross-opening edit"))
    assert documents._ai_document_description({"doc_type":"estimate"}, draft=work) == ""


def test_repeated_diagnostics_and_distinct_conditions():
    work, review = wording(field(recommendations="Test it and see what's wrong. Test and determine what's wrong. "
                                "If the door still binds, test the bottom pivot."), kind="estimate")
    assert not review and work.count("identify the reported problem") == 1
    assert "If the door still binds, test the bottom pivot." in work and "what's wrong" not in work


def test_no_test_or_handling_added_when_none_was_requested():
    work, review = wording(field(recommendations="Replace the arm."), kind="estimate")
    assert not review and "test" not in work.lower() and "adjust" not in work.lower()


@pytest.mark.parametrize("plan", ["I will be back with the arm next week.", "We'll return tomorrow.",
                                  "I have to go back.", "Coming back tomorrow to install the part."])
def test_reported_return_prevents_premature_completion(plan):
    work, review = wording(field("I adjusted the closer. " + plan))
    assert "adjusted the closer" in work.lower()
    assert "JOB COMPLETE" not in work and any("Confirm completion" in note for note in review)
    assert not re.search(r"\b(i|we|our|my)\b",work,re.I)


def test_unsuccessful_test_is_not_a_verification():
    work, review = wording(field("I replaced the strike. Tested the door will not close."))
    assert "The door did not close during testing" in work
    assert "JOB COMPLETE" not in work and review
