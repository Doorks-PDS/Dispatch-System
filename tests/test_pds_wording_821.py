"""Offline review of invented, overlapping field reports."""

import pytest
from app.routers.documents import generate_description_from_data
from app.services.pds_invoice_description import invoice_description


def report(note, index=0, **fields):
    return dict(
        door_location="East entry",
        door_type="Storefront Door",
        form_date="2026-01-02",
        time_in="08:00",
        time_out="09:00",
        technician_name=("Pat Example", "Lee Sample")[index],
        tech_notes=note,
        form_kind="recommendation" if fields else "completion",
        **fields,
    )


def invoice(*notes):
    review = []
    forms = [report(note, i) for i, note in enumerate(notes)]
    text = invoice_description(dict(status="Complete", completion_forms=forms), office_review=review)[0]
    assert "Pat Example" not in text and "Lee Sample" not in text
    return text.partition("\n\n")[2].lower(), review


def estimate(*forms):
    review = []
    text = generate_description_from_data(
        dict(doc_type="estimate", completion_forms=list(forms)), office_review=review
    )
    return text.partition("\n\n")[2].lower(), review


@pytest.mark.parametrize("reverse", [True, False])
def test_specific_model_supersedes_shorthand_without_moving_work_after_test(reverse):
    notes = [
        "Installed the LCN 4040XP closer and adjusted the closing speed.",
        "Installed the closer. Adjusted closing speed. Tested the operation of the door.",
    ]
    text, review = invoice(*(notes[::-1] if reverse else notes))
    assert not review
    assert text.count("installed") == text.count("adjusted") == text.count("tested") == 1
    assert text.index("lcn 4040xp closer") < text.index("adjusted") < text.index("tested")


def test_count_with_handing_not_added_twice():
    text, review = invoice(
        "Replaced (2x) hinges on the left door, tightened all mounting screws and tested both doors.",
        "Replaced two hinges on the left door and tested both doors.",
    )
    assert not review and "left door" in text and "all mounting screws" in text
    assert text.count("replaced") == text.count("tested") == 1


def test_pivot_alias_does_not_collapse_distinct_positions():
    text, review = invoice("Adjusted the bottom pivot.", "Adjusted lower pivot and adjusted upper pivot.")
    assert not review and text.count("pivot") == 2
    assert "upper pivot" in text and "bottom pivot" in text


def test_crew_overlap_and_dictation():
    text, review = invoice(
        "I went to check the door and noticed the arm was disconnected, put it back on and tightened the set screw.",
        "Arm was disconnected. Reattached arm and tightened set screw. Tested and working.",
    )
    assert not review
    assert text.count("disconnected") == text.count("reattached") == text.count("tightened") == 1
    assert "put it back" not in text and "tested" in text


def test_purpose_is_not_proof():
    text, review = invoice(
        "I was sent out to fix this issue. When I got there the front door was dragging. "
        "I adjusted the hinges so that the door would close without binding."
    )
    assert not review and "dragging" in text and "to allow the door to close without binding" in text
    assert not any(phrase in text for phrase in ("verified", "got there", "sent out", "arrived on site"))


def test_do_not_take_credit_for_another_contractors_work():
    text, review = invoice(
        "Tenant told me the maintenance team replaced the closer yesterday. "
        "Tightened the remaining screws, no charge. Tested the door and it is now working properly."
    )
    assert not review and "tightened" in text and "verified proper operation" in text
    assert not any(term in text for term in ("maintenance", "tenant", "replaced", "charge"))


@pytest.mark.parametrize(
    "note",
    [
        "Could not get the door to lock.",
        "Waiting for correct size.",
        "Job needs a follow up to cut the keys.",
        "Door closer still leaking after installation.",
    ],
)
def test_unresolved_work_requires_office_review(note):
    text, review = invoice("Checked the door. " + note)
    assert review and "job complete" not in text


def test_verified_recovery_can_complete():
    text, review = invoice(
        "Could not get the door to latch. Adjusted the strike. Verified the door now latches."
    )
    assert not review and "job complete" in text and "verified the door now latches" in text


def test_do_not_infer_disputed_replacement():
    text, review = invoice("Technician 1 replaced the door closer.", "Did not replace the closer.")
    assert review and "job complete" not in text and "replaced" not in text


def test_combined_proposal_keeps_model_and_explicit_test_once():
    text, review = estimate(
        report(
            "Found the closer was leaking.",
            ready_to_quote=True,
            recommendations="Replace the closer.",
            parts_required="1x LCN 4040XP closer",
        ),
        report(
            "The door closer is leaking oil.",
            1,
            ready_to_quote=True,
            recommendations="Replace door closer and test operation.",
            parts_required="LCN 4040XP door closer",
        ),
    )
    assert not review and text.count("replace") == text.count("4040xp") == text.count("test operation") == 1


def test_equivalent_scope_preserves_existing_hardware_and_dimensions():
    text, review = estimate(
        report(
            "Found bottom sweep torn.",
            ready_to_quote=True,
            recommendations="Replace both sweeps with new brush sweeps. Reuse the existing threshold.",
            parts_required="(2x) 36-inch brush sweeps",
        ),
        report("", 1, ready_to_quote=True, recommendations="Furnish and install (2x) new brush sweeps."),
    )
    assert not review and text.count("(2x)") == text.count("brush sweeps") == 1
    assert (
        "36-inch" in text
        and "in place of both existing sweeps" in text
        and "reuse the existing threshold" in text
    )


@pytest.mark.parametrize("reverse", [False, True])
def test_simultaneous_conflicting_operational_checks_are_private(reverse):
    notes = ["Installed (2x) pivots. The door still will not lock.", "Verified the door locks correctly."]
    text, review = invoice(*(notes[::-1] if reverse else notes))
    assert "pivots" in text and "lock" not in text and "job complete" not in text
    assert any("conflicting reports" in check and "lock" in check for check in review)


@pytest.mark.parametrize('tail', ['Will have to order parts.', 'Must reorder the closer.', 'Parts pending.'])
def test_open_purchase_is_not_a_finished_repair(tail):
    text, checks = invoice("Inspected the door and found a worn bottom pivot. " + tail)
    assert "bottom pivot" in text and "worn" in text and "job complete" not in text and checks


def test_conversation_after_service_keeps_only_a_reported_failure():
    text, checks = invoice("Adjusted the closer, customer says the door still does not latch.")
    assert "adjusted" in text and "still does not latch (reported)" in text
    assert "customer" not in text and "job complete" not in text and checks
    text, checks = invoice("Adjusted the closer and manager says all good.", "Tested the door.")
    assert "adjusted" in text and "tested" in text and not checks
    assert "manager" not in text and "all good" not in text


def test_field_shorthand_is_edited_without_turning_a_test_into_a_pass():
    text, checks = invoice("Found door rubbing. Lubed the hinges. Tested 3x. Could not get the door to lock.")
    assert "the door was rubbing" in text and "lubricated" in text and "3 times" in text
    assert "the door would not lock" in text and "job complete" not in text and checks
