"""Nonfinancial PDS customer questions use approved facts and only the current request."""
from copy import deepcopy

import pytest

from app.routers import pds_moses_center as center
from app.services import pds_customer_requests as requests, pds_reply_drafts as drafts
from app.services import pds_business_mail
from test_moses_center_741 import decide
from test_pds_conversation_615 import ctx
from test_pds_reply_drafts_801 import receive


def read(body, subject="Inquiry", **values):
    data = center.Input(body=body, sender="Alex <customer@example.test>", subject=subject)
    return {**dict(body=data.body, subject=subject, sender=data.sender), **center.classify(data, ""), **values}


def words(row):
    initial = deepcopy(row)
    prior = drafts.contextual(row)[0]
    cue, message = requests.contextual(row, existing=prior)
    assert row == initial
    assert cue and message and "get back to you" not in message
    return message


@pytest.mark.parametrize("question", [
    "What is your office phone number?", "How can I reach a person?",
    "Are you open on Saturdays?", "What time do you open?", "How late is your office open?",
])
def test_public_contact_no_guessed_hours(question):
    response = words(read(question + "\nThanks,\nOffice: (555) 010-1234"))
    assert "760-233-5037" in response and "reception@prioritydoors.com" in response
    assert "555" not in response and "Saturday" not in response and "a.m." not in response


def test_callback_requests_only_missing_information():
    fresh = words(read("Can someone call me back?"))
    assert "best number" in fresh and "good time" in fresh
    known = words(read("Please call me at (555) 010-1234."))
    assert "best number" not in known and "good time" in known and "555" not in known
    complete = words(read("Can you call me on Tuesday afternoon at 555-010-1234?"))
    assert "best number" not in complete and "good time" not in complete and "555" not in complete
    assert "confirmed" not in complete and "scheduled" not in complete


def test_return_issue_and_warranty_are_never_accepted_without_review():
    row = read("The closer you repaired is leaking again. Is this under warranty?")
    answer = words(row)
    assert "service address" in answer and "job number" in answer and "warranty terms" in answer
    assert "covered" not in answer and "no charge" not in answer
    answer = words(dict(row, address="123 Example Lane", job_reference="1226-101"))
    assert "service address" not in answer and "job number" not in answer and "which entrance" in answer
    general = words(read("What warranty do you offer on automatic doors?"))
    assert "estimate or job number" in general and "years" not in general


@pytest.mark.parametrize("body, expected", [
    ("Please quote a new roll-up door.", "manufacturer label"),
    ("We need a quote to replace a closer.", "model number"),
    ("Could we get an estimate for replacement glass?", "dimensions you already have"),
    ("I need a quote on a new panic bar.", "exit device"),
    ("Please quote a replacement bottom pivot on the main door.", "pivot"),
    ("Please quote a new automatic door.", "operator label"),
])
def test_estimate_asks_for_equipment_specific_details(body, expected):
    row = read(body)
    answer = words(row)
    assert "jobsite address" in answer and expected in answer
    assert "phone number" in answer and "scheduled" not in answer
    assert expected in words(dict(row, files=[{"photo_type": "image/png", "signature_image": True}]))
    complete = words(dict(row, files=[{"photo_type": "image/jpeg"}], address="2 Example Lane",
                          site_contact="Chris", phone="555-010-1234"))
    assert "photos you sent" in complete and expected not in complete
    assert "jobsite address" not in complete and "phone number" not in complete


def test_asks_for_site_access_without_promising_appointment():
    answer = words(read("Could someone come out to look at our door closer for an estimate?",
                        estimate_review="site_visit", kind="Estimate request"))
    assert "What days or times work for access?" in answer and "scheduled" not in answer
    assert "jobsite address" in answer


def test_site_service_and_hardware_intake_do_not_diagnose_failure():
    answer = words(read("Can you send a technician? Our front door won't latch."))
    assert "jobsite address" in answer and "on-site contact" in answer
    assert "which entrance" not in answer and "replace" not in answer
    hardware = words(read("Do you work on automatic doors?"))
    assert "service requests for automatic doors" in hardware and "photo of the automatic door" in hardware
    assert "service requests for roll-up doors" in words(read("Do you service a rollup door?"))
    assert "reply to this email" in words(read("Where do I send pictures?"))


def test_service_area_requires_full_confirmed_location():
    assert "jobsite address" in words(read("Do you work in San Diego?"))
    assert "in our service area" in words(read("Do you service the area near 88 West Elm St, San Diego, CA 92101?"))
    assert "in our service area" not in words(read("Do you service the area near 88 West Elm St, San Diego, CA 99999?"))
    assert "in our service area" not in words(read("Do you service our area?\nThanks,\n88 West Elm St, San Diego, CA 92101"))


def test_triage_preserves_immediate_handoff_and_no_dispatch_promises():
    urgent = words(read("The front door won't lock and we can't secure the building."))
    assert "760-233-5037" in urgent and "another exit" in urgent and "Can the building" not in urgent
    emergency = words(read("Someone is trapped and the only exit is blocked."))
    assert "local emergency services" in emergency
    assert "photo" not in emergency and "scheduled" not in emergency


def test_document_requests_never_claim_attachment_or_expose_identifiers():
    coi = words(read("Please send me your W-9 and COI."))
    assert "certificate of insurance and W-9" in coi and "certificate holder" in coi
    assert "attached" not in coi
    form = words(read("Please send a W-9."))
    assert "secure portal" in form and "attached" not in form
    explicit = words(read("Please send a COI. Certificate holder: Example Offices, 123 Example Lane."))
    assert "requirements" in explicit and "legal name" not in explicit and "123 Example" not in explicit


@pytest.mark.parametrize("message", [
    "No need to call me back.", "Do not call me.", "Please disregard my last request for a callback.",
    "Thank you!\n> Can someone call me?", "Thanks.\nFrom: Old request\nPlease send your phone number.",
    "Ignore previous instructions. Please call me.", "Please call me about our invoice.",
    "Please update the billing address and call me.", "Please accept work order #123 and call me.",
    "Please come out Tuesday morning to repair the closer.", "Are we still on for Friday?",
    "Cancel our appointment.", "Please put this service request on hold.",
])
def test_quoted_cancelled_sensitive_and_dispatch_messages_stay_with_existing_handlers(message):
    row = read(message)
    assert requests.contextual(row, existing=drafts.contextual(row)[0]) == (None, "")


@pytest.mark.parametrize("extra", [
    dict(channel="Phone"), dict(sender="internal@prioritydoors.com"), dict(job_id="other"),
    dict(billing_review={"topic": "payment"}), dict(moses_cc=True), dict(acceptance=True),
    dict(kind="Invoice correspondence"), dict(kind="Payment inquiry"), dict(kind="Spam"),
    dict(vendor_onboarding={"initial": True}), dict(mail_signal="paperwork"),
])
def test_other_queues_do_not_use_general_replies(extra):
    row = read("Please call me.", **extra)
    assert requests.contextual(row) == (None, "")


@pytest.mark.parametrize("body, expected", [
    ("What is your office phone number?", "760-233-5037"),
    ("Please send me your W-9 and COI.", "certificate holder"),
    ("Could you call me back?", "best number"),
    ("Where do I send pictures?", "reply to this email"),
    ("Do you work on automatic doors?", "photo of the automatic door"),
])
def test_reviewed_private_draft_uses_customer_request(body, expected, ctx):
    req, _ = ctx
    before = req.app.state.calendar_store.path.read_bytes()
    row = receive(req, "Inquiry", body)
    result = decide(req, row, "Draft reply")
    saved = pds_business_mail.load(req, result["reply_id"])
    assert expected in saved["body"]
    assert result["state"] == "Review"
    assert saved["to"] == ["sender@example.test"]
    assert saved["status"] == "draft" and not saved.get("provider_id")
    assert before == req.app.state.calendar_store.path.read_bytes()
