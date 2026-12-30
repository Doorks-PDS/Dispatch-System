"""Synthetic customer questions about the lines of a verified PDS document."""
from copy import deepcopy

import pytest

from app.services.pds_charge_answers import answer, topics


def line(code, rate, qty=1, taxable=False, **extra):
    return dict(code=code, qty=qty, rate=rate, taxable=taxable, **extra)


def bill(*items, **fields):
    return {"type": "invoice", "tax_rate": 7.75, "items": list(items), **fields}


def reply(doc, question, *, hold=False):
    before = deepcopy(doc)
    result = answer(doc, question)
    assert doc == before
    assert result["topics"], result
    assert bool(result["review"]) == hold, result
    body = "\n".join(result["paragraphs"])
    assert "we will check" not in body.lower()
    return body


QUESTION = ("Thanks for the invoice. It lists a $190 Trip Charge and a separate Fuel "
            "Charge of $20. Could you explain what the trip fee covers?")


def test_actual_case_has_one_answer_and_optional_consolidation_without_a_waiver():
    doc = bill(line("TRIP", 190), line("FUEL", 20), line("LABOR", 190, 2))
    body = reply(doc, QUESTION)
    assert all(value in body for value in ("$190.00 trip charge", "pay our technicians to drive",
                "$20.00 fuel charge", "$210.00 trip charge", "without changing the invoice total"))
    assert body.count("$") == 3 and "standard" in body
    assert "waiv" not in body and "accounting" not in body


@pytest.mark.parametrize("query", [
    "What does your trip fee cover?", "Why am I paying for mileage and gas?",
    "Can you explain the dispatch fee?", "Why is there a fuel surcharge?",
    "Do you charge for travel time?", "Why is fuel separate?",
])
def test_use_actual_legacy_prices_not_defaults(query):
    doc = bill(line("X", 137.25, description="Trip Charge"), line("Y", 15, kind="fuel"), type="estimate")
    text = reply(doc, query)
    assert "$137.25" in text and "$15.00" in text and "$152.25" in text
    assert "estimate total" in text and "invoice" not in text


@pytest.mark.parametrize("query", [
    "Can you remove the fuel charge?", "Please waive the trip charge.",
    "Why did you charge me twice for fuel?", "The trip amount is wrong.",
    "Why is the trip fee $350?", "Why is the trip charge $20 and the fuel charge $190?",
])
def test_changes_or_conflicts_never_offer_a_credit_or_confirm_an_edit(query):
    text = reply(bill(line("TRIP", 190), line("FUEL", 20)), query, hold=True)
    assert "$190.00" in text and "$20.00" in text and "$350" not in text
    assert "$210" not in text and "waived" not in text and "removed" not in text


def test_repeated_lines_and_quantities_are_not_inferred_visits():
    doc = bill(line("TRIP", 100), line("TRIP", 150), line("FUEL", 18, 2))
    text = reply(doc, "Why two trips and fuel charges?", hold=True)
    assert all(v in text for v in ("$100", "$150", "$18", "$36"))
    assert "visits" not in text and "one $" not in text


def test_missing_and_zero_fee_are_distinct():
    doc = bill(line("FUEL", 0))
    text = reply(doc, "What about trip and fuel charges?", hold=True)
    assert "don’t see a separate trip" in text and "$0.00" in text
    assert "$190" not in text


def test_no_verified_document_has_no_money_or_specific_facts():
    text = reply(None, QUESTION, hold=True)
    assert "drive" in text and "fuel" in text and "$" not in text
    assert "your invoice" not in text


@pytest.mark.parametrize("bad", [
    None, {}, {"items": "not a list"}, bill({"code": "TRIP", "qty": 1}),
    bill(line("TRIP", True)), bill(line("TRIP", "NaN")), bill(line("TRIP", 100, qty=0)),
    bill(line("TRIP", 100, qty=float("inf"))), bill(line("TRIP", 100, taxable="false")),
    bill(line("TRIP", 100, kind="fuel")), bill(line("TRIP", 100, qty=-1), type="purchase_order"),
    bill(line("TRIP", 100), _read_only_pdf_fallback=True)
])
def test_bad_document_never_turns_into_a_zero_or_default_charge(bad):
    assert "$" not in reply(bad, QUESTION, hold=True)


def test_leaves_taxable_and_non_taxable_travel_lines_separate():
    text = reply(bill(line("TRIP", 190), line("FUEL", 20, taxable=True)), QUESTION)
    assert "$210" not in text


def test_labor_uses_printed_hours_dates_and_crew_rate_even_for_old_labor_code():
    doc = bill(line("LABOR", 185, 1.25, description="Single tech labor · 2026-06-19"),
               line("LABOR", 246, 1.5, description="Crew Tech Labor · Trip 2 · 2026-06-20"))
    text = reply(doc, "How many hours did you bill and at what labor rates?")
    assert all(value in text for value in ("Single-technician labor", "2026-06-19", "1.25 hours", "$231.25",
                                           "Crew labor", "2026-06-20", "$369.00", "entire crew"))
    assert "two technicians" not in text.lower()


def test_parts_shipping_and_misc_are_not_inventory_notes():
    doc = bill(line("Private-123", 103, 2, kind="part", description="Door closer", vendor_cost=5),
               line("FREIGHT", 92, kind="fee"), line("MISC", 23, kind="part"),
               line("V-231", 4.50, 2, kind="part", description="Internal cost 50% office@example.test"))
    text = reply(doc, "What parts, misc and freight charges are on the bill?")
    assert all(value in text for value in ("Door closer", "$103", "$206", "$23", "$92", "small supplies", "$9.00"))
    assert all(value not in text for value in ("Private", "Internal", "50%", "example.test", "$25", "$5.00"))


def test_tax_uses_saved_pdf_math_taxable_items_only_and_no_legal_opinion():
    doc = bill(line("LABOR", 200), line("P", 60, 2, taxable=True, kind="part"),
               line("DISCOUNT", -20, taxable=True), tax_rate=8.125)
    text = reply(doc, "How did you calculate the sales tax?")
    assert "8.125%" in text and "$100.00" in text and "$8.12" in text
    assert "law" not in text and "$200" not in text
    assert "government exemption" in reply(dict(doc, tax_rate=0, tax_exemption="government"),
                                           "What about the sales tax?")
    assert "$" not in reply(dict(doc, tax_exemption="government"), "How is tax calculated?", hold=True)


def test_itemization_preserves_adjustment_direction():
    doc = bill(line("CREW", 100), line("TRIP", 130), line("DISCOUNT", -25),
               line("FREIGHT", 20), line("XYZ", 200, description="Secret"))
    text = reply(doc, "Please send a full breakdown", hold=True)
    assert "reduces the subtotal by $25.00" in text and "Line 5" in text and "Secret" not in text
    assert "$130" in text and "No sales tax" in text


def test_identify_unique_amount_only_without_guessing_when_multiple_items_match():
    doc = bill(line("TRIP", 190), line("LABOR", 190), line("MISC", 15))
    assert "small supplies" in reply(doc, "What is the $15 charge?")
    assert "Which line" in reply(doc, "What is the $190 charge?", hold=True)


@pytest.mark.parametrize("query", [
    "Thank you for clarifying the labor costs.", "When will the parts arrive?", "What is your tax ID?",
    "How many hours until the tech arrives?", "What time is the service call?", "Is that part of the scope?",
    "Can you make a second trip?", "How do we submit the materials deposit?", "Is my estimate approved?",
    "How do I pay?", "Could you update my PO?", "How much do I owe?", "Where is the delivery?",
])
def test_other_workflows_are_left_alone(query):
    assert not topics(query)
    assert answer(None, query) == {"paragraphs": [], "topics": [], "review": []}


def test_combining_is_available_but_no_edit_is_applied():
    text = reply(bill(line("TRIP", 190), line("FUEL", 20)),
                 "Can you combine the trip and fuel charges?", hold=True)
    assert "$210.00" in text and "without changing the invoice total" in text
    assert "we can" in text and "we have" not in text


def test_amount_only_question_and_generic_itemization():
    doc = bill(line("LABOR", 150, 2), line("TRIP", 185))
    assert "drive" in reply(doc, "What's the $185 for?")
    assert "$300" in reply(doc, "What's included in this invoice?")


def test_tax_on_a_particular_charge_is_explained_from_flags_not_assumed():
    doc = bill(line("LABOR", 125, taxable=False), line("TRIP", 177), line("FUEL", 18),
               line("P123", 300, taxable=True, description="LCN 4040XP closer", kind="part"))
    body = reply(doc, "Does the sales tax include labor and parts?")
    assert "Labor is excluded" in body and "Parts are included" in body
    assert "$23.25" in body and "LCN 4040XP closer" in body
    travel = reply(doc, "Is the trip charge taxable?")
    assert "trip charge is excluded" in travel and "$195" not in travel
    doc["items"][0]["taxable"] = True
    assert "Labor is included" in reply(doc, "Is the labor taxed?")


def test_shipping_question_says_what_the_charge_is_not_when_it_will_arrive():
    assert "$37.00" in reply(bill(line("FREIGHT", 37)), "Why is shipping $37?")
    assert not topics("What is the shipping address?")
