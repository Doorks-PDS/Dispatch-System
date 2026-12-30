"""Fictional estimates through the same renderer used by Dispatch and the Draft Board."""

from copy import deepcopy
from itertools import permutations

import pytest

from app.routers import documents
from app.services.pds_quoted_scope import completed_scope


def report(plan="", **fields):
    return dict({"door_location": "North entry", "door_type": "Storefront Door",
                 "form_kind": "recommendation", "recommendations": plan}, **fields)


def estimate(*reports):
    data = dict(doc_type="estimate", recommendation_forms=list(reports))
    before = deepcopy(data)
    review = []
    proposal = documents.generate_description_from_data(data, office_review=review)
    assert data == before
    return proposal, review


@pytest.mark.parametrize("source, finding, action", [
    ("The closer is leaking and needs to be replaced.", "The closer was leaking.", "replace the closer"),
    ("Top pivot worn out needs replaced.", "The top pivot was worn out.", "replace the top pivot"),
    ("Door won't latch and needs adjustment.", "The door would not latch.", "adjust the door"),
    ("Both hinges are worn and need replacing.", "Both hinges were worn.", "replace both hinges"),
    ("When I arrived I found the closer was leaking oil and it needs to be replaced.",
     "The closer was leaking oil.", "replace the closer"),
    ("I checked the door and found the strike misaligned and it needs adjusting.",
     "The strike was misaligned.", "adjust the strike"),
])
@pytest.mark.parametrize("source_field", ["recommendations", "tech_notes"])
def test_separates_fault_from_explicit_repair(source, finding, action, source_field):
    proposal, review = estimate(report(**{source_field: source}))
    assert not review
    assert proposal.split("\n\n")[1:3] == [finding, f"We are proposing to {action}."]
    assert "test" not in proposal.lower()


@pytest.mark.parametrize("plan, action", [
    ("The bottom pivot will need replacement.", "replace the bottom pivot"),
    ("Customer asked us to quote a new closer.", "provide a new closer"),
    ("I recommend we replace door closer.", "replace the door closer"),
    ("Please replace leaking closer.", "replace the leaking closer"),
    ("I need to go back and replace the top pivot.", "replace the top pivot"),
    ("Need to return and install the new operator.", "install the new operator"),
    ("Quote for replacing two top pivots.", "replace two top pivots"),
    ("One LCN 4040XP door closer needs to be replaced.", "replace one LCN 4040XP door closer"),
    ("A new door closer is needed.", "provide a new door closer"),
])
def test_direct_proposal_preserves_the_requested_action(plan, action):
    proposal, review = estimate(report(plan))
    assert not review
    assert proposal.split("\n\n")[1] == "We are proposing to " + action + "."


def test_material_request_alone_never_becomes_an_installation_or_completed_invoice():
    proposal, review = estimate(report("Quote for two new hinges and a closer."))
    assert not review and "Proposed materials include two new hinges and a closer." in proposal
    assert not completed_scope(proposal)


def test_same_opening_repeated_requests_have_one_finding_scope_and_test():
    forms = [
        report("North entry door: replace the closer on the North entry door and adjust the strike. "
               "Test it to make sure it works.", tech_notes="I found the closer was leaking."),
        report("The door closer is leaking and needs to be replaced. Test operation."),
        report("Adjust strike. Need a new closer. Test it, check for proper operation."),
    ]
    for order in permutations(forms):
        proposal, review = estimate(*order)
        assert not review
        lower = proposal.lower()
        for term in ("north entry", "leaking", "replace", "adjust", "test", "please allow", "excludes"):
            assert lower.count(term) == 1
        assert "provide" not in lower
        invoice = completed_scope(proposal)
        assert "Replaced the closer." in invoice.replace("door closer", "closer") and "Adjusted the strike." in invoice
        assert invoice.count("Tested operation.") == 1 and "leaking" not in invoice


def test_distinct_openings_and_conditional_work_are_preserved():
    proposal, review = estimate(
        report("Replace the closer on the North entry door. "
               "If the door keeps dragging, we recommend replacing the bottom pivot."),
        report("Replace the closer on the South entry door.", door_location="South entry"),
        report("Adjust the strike on the service door only after approval."),
    )
    assert not review and proposal.lower().count("replace the closer") == 2
    assert proposal.count("North entry") == proposal.count("South entry") == 1
    assert "If the door keeps dragging, we recommend replacing the bottom pivot." in proposal
    assert "Adjust the strike on the service door only after approval." in proposal
    assert not completed_scope(proposal)


@pytest.mark.parametrize("uncertain", [
    "I think the strike needs to be replaced.",
    "I suspect the strike needs repair.",
    "The strike does not need to be replaced.",
    "The customer did not ask us to quote the replacement of the strike.",
])
def test_unknown_or_denied_scope_is_held_for_review(uncertain):
    proposal, review = estimate(report(uncertain), report("Replace the closer."))
    assert review and "replace the closer." in proposal
    assert "strike" not in proposal


def test_compound_requests_participate_in_conflict_checks():
    proposal, review = estimate(report("Replace two hinges and adjust the strike."), report("Replace one hinge."))
    assert review and "quantity" in review[0]
    assert "adjust the strike." in proposal and "hinge" not in proposal


def test_generic_diagnostics_merge_without_attesting_to_a_successful_test():
    proposal, review = estimate(report("Test it, see what's wrong."), report("Test and see whats wrong."))
    assert not review
    assert proposal.split("\n\n")[1] == "We are proposing to test operation to identify the reported problem."
    assert "verified" not in completed_scope(proposal).lower()


def test_later_completion_blocks_an_earlier_passive_request():
    proposal, review = estimate(
        report("The closer is leaking and needs to be replaced.", form_date="2026-12-20"),
        report(tech_notes="I replaced the closer.", form_date="2026-12-21", form_kind="completion"),
    )
    assert review and "still required" in review[0] and not proposal


def test_wear_and_instruction_separated_while_matching_pair_keeps_both_positions():
    reports = [report("We found the top pivot was broken and the bottom pivot is shot. We need to replace both pivots."),
               report("Both pivots worn, replace top and bottom pivot.")]
    for forms in permutations(reports):
        proposal, review = estimate(*forms)
        assert not review
        assert "Both pivots were worn." in proposal and "the bottom pivot was damaged" in proposal
        assert proposal.lower().count("replace") == 1
        assert "We are proposing to replace the top and bottom pivots." in proposal


def test_vague_finding_and_unidentified_action_do_not_create_a_replacement():
    proposal, review = estimate(report("I found a bad bottom pivot. Door is sagging and rubbing on the threshold. "
                                       "Needs to be replaced."))
    assert not proposal and any("identify the hardware" in item for item in review)
