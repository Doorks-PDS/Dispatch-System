"""Synthetic replies exercise the conservative assessment parser without a live office."""
from datetime import date
import pytest
from app.services.pds_visit_reply import parse

START, END = date(2027, 1, 4), date(2027, 1, 8)
SITE = "123 Example Way, San Diego, CA 92101"
DETAILS = f"\nJobsite address: {SITE}\nSite contact: Pat Example"
APPROVAL = "Please schedule the site assessment for Monday at 9am."


@pytest.mark.parametrize("reply,day,time", [
    (APPROVAL, "04", "09:00"),
    ("Good morning,\nYes, please schedule the on-site assessment Tuesday at 9:30 AM.", "05", "09:30"),
    ("We approve the visit for 01/05/2027 at 10 a.m.", "05", "10:00"),
    ("Approved. Please schedule the assessment.\nDate: 2027-01-05\nTime: 10 am", "05", "10:00"),
    ("Hi Moses, please book an inspection for Wednesday, January 6, 2027 at 12 PM.", "06", "12:00"),
    ("Please schedule the site visit on Thursday Jan 7 at 1:00 pm PT.", "07", "13:00"),
    ("Please book the assessment for 1/7 at 13:30.", "07", "13:30"),
    ("The site visit is approved for Friday at 2:15 PM.", "08", "14:15"),
    ("Tuesday at 10am works for us. Please schedule the assessment.", "05", "10:00"),
])
def test_one_explicit_instruction(reply, day, time):
    assert parse(reply+DETAILS+", (619) 555-0199\nThanks,\nPat Example", START, END) == {
        "address": SITE, "contact": "Pat Example", "phone": "(619) 555-0199",
        "day": "2027-01-"+day, "time": time,
    }


def test_jobsite_prose_and_older_message():
    reply = (APPROVAL + f" The jobsite address is {SITE}. The on-site contact is Pat Example.\r\n"
             "On Saturday, Buyer wrote:\r\nCan you move us to Tuesday?\r\n"
             "Site: 33 Other Lane, San Diego, CA 92101")
    assert parse(reply, START, END) == dict(address=SITE,contact="Pat Example",phone="",day="2027-01-04",time="09:00")


@pytest.mark.parametrize("body", [
    "Tuesday at 10am works for us.",
    "Monday at 10 would be great.",
    "We can be there Friday at 9am.",
    "Can we schedule the assessment for Tuesday at 9 AM?",
    "Please confirm the site visit for Tuesday at 9 AM.",
    "Please schedule the repairs for Tuesday at 9 AM.",
    "I approve the work and the visit for Tuesday at 9 AM.",
    "Please schedule the assessment Tuesday at 9am after you send the quote.",
    "Please schedule Tuesday at 9am.",
    "Approved Tuesday at 9am.",
    "We do not approve the visit for Friday at 9am.",
    "Please schedule the site assessment for tomorrow at 9am.",
    "Please schedule the site assessment Monday or Tuesday at 9am.",
    "Please schedule the site assessment Monday at 9am and 11am.",
    "Please schedule the site assessment Monday at 9am EST.",
    "Please schedule the site assessment Monday at 9am to 10am.",
    "Please schedule the site assessment Monday at 9:67 am.",
    "Please schedule the site assessment Tuesday, 1/4 at 9am.",
    "Please schedule the site assessment on 2027-01-17 at 9am.",
    "Please schedule the site assessment on December 48, 2026 at 9am.",
    "Please schedule the site assessment on Monday morning.",
    "Please schedule the site assessment on Monday at 9.",
    "Please schedule the site assessment on Monday at 9:00.",
    "Please schedule the site assessment on Monday at 9am if it is free.",
    "Please reschedule the site assessment on Monday at 9am.",
    APPROVAL + " You must check in at reception.",
    APPROVAL + " Only if the office approves.",
    APPROVAL + " Net 30 terms.",
    APPROVAL + " Under $100.",
    APPROVAL + " Please cancel.",
    APPROVAL + " Please send another quote.",
    APPROVAL + " Need a second visit Wednesday.",
    "Thanks.\nOn Monday, Buyer wrote:\n" + APPROVAL,
    "Thanks.\n> " + APPROVAL,
])
def test_unclear_authority_or_timing_requires_review(body):
    with pytest.raises(ValueError):
        parse(body + DETAILS, START, END)


@pytest.mark.parametrize("details", [
    "", f"\nJobsite: {SITE}", "\nSite contact: Pat Example",
    DETAILS.replace("Pat Example", "Front desk"),
    DETAILS.replace("Pat Example", "TBD"),
    DETAILS.replace("Pat Example", "Alex and Taylor"),
    DETAILS.replace(SITE,"San Diego, CA"),
    DETAILS.replace(SITE,"123 Example Way, San Diego"),
    DETAILS.replace(SITE,"123 Example Way, Sacramento, CA 95814"),
    DETAILS.replace(SITE,"123 Example Way, Austin, TX 78701"),
    DETAILS.replace("Jobsite address: ", ""),
    DETAILS+"\nPhone: 619-555-0181\nPhone: 619-555-0190",
    DETAILS+"\nContact: Alex Other",
    DETAILS+"\nSite: 456 Other Drive, San Diego, CA 92101",
    "\nThanks,\nPat Example"+DETAILS,
    "\n-----Original Message-----\n"+DETAILS,
    "\nOn Friday, Buyer wrote:\n"+DETAILS,
])
def test_no_missing_offsite_signature_or_duplicate_details(details):
    with pytest.raises(ValueError):
        parse(APPROVAL+details, START, END)


def test_weekday_alone_must_be_unique_in_offered_window():
    with pytest.raises(ValueError, match="weekday"):
        parse(APPROVAL+DETAILS, START, date(2027,1,11))
    assert parse(APPROVAL.replace("Monday","Monday 1/11")+DETAILS, START, date(2027,1,11))["day"]=="2027-01-11"
