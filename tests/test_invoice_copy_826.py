"""Exercise the shared customer copy generator with fictional field reports."""

import re

import pytest

from test_pds_service_wording_825 import field, wording


@pytest.mark.parametrize("report, expected", [
    ("Adjusted closer tested ok", "The technician adjusted the closer and tested operation with satisfactory results."),
    ("Replaced closer adjusted sweep tested operation",
     "The technician replaced the closer, adjusted the sweep, and tested operation."),
    ("Found bottom pivot loose tightened it and tested door",
     "The bottom pivot was loose. The technician tightened the bottom pivot and tested the door."),
    ("I was able to get the door to close and latch.", "The door closed and latched."),
    ("We were able to get the gate to open and close.", "The gate opened and closed."),
    ("I made some adjustments to the closer and the door works like a charm.",
     "The technician adjusted the closer. The door operated properly."),
    ("I checked the door 3 times all good.", "The technician checked the door 3 times and verified proper operation."),
    ("I came back today and I replaced the broken arm. I checked the door and it works fine now.",
     "The technician replaced the broken arm, then checked the door and verified proper operation."),
    ("I took the door down and put new pivots on. I put it back up and tested it and it works just fine.",
     "The technician removed the door, installed new pivots, and reinstalled it. They tested operation with satisfactory results."),
    ("I took the door down replaced the top and bottom pivots. I reinstalled and tested.",
     "The technician removed the door, then replaced the top and bottom pivots. They reinstalled the door and tested operation."),
    ("I found the closer was leaking. I put a new one on and tested. All good.",
     "The closer was leaking. The technician installed a new closer and tested operation."),
    ("I had to adjust the closer and I replaced the arm.",
     "The closer required adjustment. The technician replaced the arm."),
    ("I loosened up the hinges and tightened the screws and then it worked.",
     "The technician loosened the hinges and tightened the screws. Operation resumed."),
    ("When I got on site I found a loose bottom pivot. I fixed it and the door works great.",
     "The bottom pivot was loose. The technician repaired the bottom pivot. The door operated properly."),
    ("I went out and fixed the door. I had to replace 2 hinges and I did.",
     "The technician repaired the door and replaced 2 hinges."),
])
def test_rewrite_spoken_results_and_terse_reports(report, expected):
    work, review = wording(field(report))
    assert work.split("\n\n")[1] == expected
    assert not review and work.count("JOB COMPLETE") == 1


@pytest.mark.parametrize("report, expected", [
    ("I tested the door and it still didn't latch.", "The door did not latch during testing."),
    ("I was unable to get the door to close.", "The door would not close."),
    ("I tried to fix the door and couldn't.", "Could not fix the door."),
    ("I tried to make adjustments but it still wouldn't latch so I recommended replacing the closer.",
     "The technician attempted an adjustment. It still would not latch."),
    ("I was unable to fix the door because I didn't have the parts.",
     "Could not fix the door because the required parts were unavailable during the visit."),
])
def test_negative_is_never_an_acquisition_a_success_or_a_completed_job(report, expected):
    work, review = wording(field(report))
    assert expected in work and review
    assert not re.search(r"JOB COMPLETE|verified|satisfactory|obtained|\bI\b", work, re.I)


def test_purpose_is_not_a_reported_result():
    work, _ = wording(field("I removed the cover so I could get the door to close."))
    assert "removed the cover" in work
    assert not re.search(r"\b(closed|verified|tested|latched|obtained)\b", work, re.I)


def test_temporary_adjustment_is_not_a_replacement_or_a_completed_repair():
    work, review = wording(field("I inspected the door. The closer is leaking and needs replaced. "
                                  "I was able to adjust the sweep and latch speed for now."))
    assert review and "JOB COMPLETE" not in work and "replaced" not in work
    assert "The closer was leaking and required replacement." in work
    assert "adjusted the sweep and latch speed as a temporary measure" in work


def test_adjustment_and_result_in_two_reports_are_described_once():
    work, review = wording(
        field("I showed up and the front door was slamming. I adjusted the sweep and latch speeds and now it closes good."),
        field("Adjusted the sweep and latch speeds. Tested the door. Door closes properly.")
    )
    assert not review and "The front door was slamming." in work
    assert work.count("adjusted") == work.count("tested") == work.count("closed properly") == 1


@pytest.mark.parametrize("outcome, resolved", [
    ("The door latches properly now.", True),
    ("The door closes properly now.", False),
    ("The customer asked if the door latches properly now.", False),
])
def test_only_explicit_recovery_of_the_same_function_clears_a_previous_failure(outcome, resolved):
    first = field("Was out there last week. I tightened the hinges and tested. It won't latch. Need to return.")
    second = field("I came back and I replaced the strike. " + outcome, form_date="2026-12-21")
    work, review = wording(first, second)
    assert "last week" not in work and "came back" not in work
    assert "did not latch" in work and "replaced the strike" in work
    assert ("JOB COMPLETE" in work) == resolved and bool(review) != resolved


@pytest.mark.parametrize("reverse", [False, True])
def test_overlapping_crew_reports_keep_the_specific_model_and_one_test(reverse):
    reports = [
        field("I replaced the closer with an LCN 4040XP and tested the door and it works fine."),
        field("I replaced the closer. Tested ok.", technician_name="Taylor Example"),
    ]
    work, review = wording(*(reports[::-1] if reverse else reports))
    assert not review
    assert work.count("replaced") == work.count("4040XP") == work.count("tested") == 1
    assert work.index("4040XP") < work.index("tested the door and verified proper operation")


def test_different_equipment_tests_stay_separate():
    work, review = wording(field("I adjusted the strike and tested the door."),
                           field("I tested the safety edge.", technician_name="Taylor Example"))
    assert not review and "tested the door" in work and "tested the safety edge" in work


def test_failed_function_overrides_generic_test_success_until_review():
    work, review = wording(field("I tested the door and it still won't latch."),
                           field("I adjusted the closer and tested the door, works great.", technician_name="Taylor Example"))
    assert "adjusted the closer" in work and "did not latch" in work
    assert not re.search(r"JOB COMPLETE|verified proper operation|satisfactory", work)
    assert any("test result" in check and "latch" in check for check in review)


def test_separate_visits_preserve_failed_test_and_confirmed_recovery():
    first = field("I tested the door and it still didn't latch.")
    second = field("I adjusted the strike and I verified the door now latches.", form_date="2026-12-21")
    work, review = wording(second, first)
    assert not review and work.count("JOB COMPLETE") == 1
    assert work.index("Trip 1") < work.index("did not latch") < work.index("Trip 2") < work.index("verified")
