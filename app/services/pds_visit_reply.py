"""Read an explicit appointment instruction for a pre-authorized assessment.

The caller verifies the sender, thread, offer, availability and local business
hours. An incomplete or mixed reply stays with the office. No state is changed.
"""
from datetime import date, timedelta
import re

from app.services import pds_visit_fit

# Only the author block above recognizable mail history is eligible. Never mine
# the quoted offer, a message forwarded by a third party or a signature for fields.
HISTORY = re.compile(r"(?im)^[ \t]*(?:on [^\n]{3,250} wrote:|[- ]+original message[- ]+|from: .+<[^>\n]+>)[ \t]*$")
STOP = re.compile(
    r"[?$€£]|\b(?:if|unless|until|or|except|pending|provided|after|before|between|around|about|"
    r"subject to|only|possibly|tentative\w*|maybe|but|not|no|cannot|\w+n['’]t|hold|wait|stop|"
    r"reject\w*|declin\w*|delay\w*|concern\w*|exception\w*|wrong|error|unapproved|unauthorized|without|"
    r"cancel\w*|reschedul\w*|instead|change|move|delay|postpone|disregard|ignore|"
    r"repair\w*|install\w*|replace\w*|parts?|work order|purchase order|price|cost|payment|terms|"
    r"quote|bid|invoice|charge|nte|warranty|contract|deposit|free|urgent|emergency)\b", re.I)
SITE = re.compile(
    r"\b(?:the |our )?(?:(?:job[ -]?site|site|service|property|visit)(?: address| location)?|address)"
    r"(?: is\b|[:\-])\s*"
    r"(?P<address>[1-9]\d{0,6} (?:[\w.'’\-]{1,35} ){1,7}"
    r"(?:st(?:reet)?|ave(?:nue)?|r(?:oa)?d|dr(?:ive)?|blvd|boulevard|ln|lane|ct|court|pkwy|parkway|"
    r"way|pl(?:ace)?|cir(?:cle)?|trail|terrace|hwy|highway|plaza|loop)\.?"
    r"(?: (?:[ns][ew]?|[ew]))?(?:,? (?:suite |ste\.? |unit |#)\s*#?[\w-]{1,12})?,? "
    r"[a-z][a-z.'’-]*(?: [a-z][a-z.'’-]*){0,4},? CA\b(?: \d{5}(?:-\d{4})?)?)", re.I)
PERSON = r"[A-Za-zÀ-ÖØ-öø-ÿ][A-Za-zÀ-ÖØ-öø-ÿ'’\-]{0,34}"
CONTACT = re.compile(
    r"\b(?:the |our )?(?:(?:on[ -]?site|job[ -]?site|site|access|primary) )?(?:point of )?contact(?: name)?"
    r"(?: is\b|[:\-])\s*(?P<contact>" + PERSON + r"(?: " + PERSON + r"){0,3})(?=$|[\s,.;!()\d+])", re.I)
NOT_NAME = re.compile(r"\b(?:unknown|none|tba|tbd|call|email|phone|office|security|desk|reception|front|gate|guard|"
                      r"staff|manager|me|myself|at|on|for|and|during|from|is|ext|mobile|cell|to|someone)\b", re.I)
PHONE = re.compile(r"(?:(?:site |contact )?(?:phone|tel|mobile|cell)(?: number)?(?: is|:)?\s*|(?:,|at)\s*)?"
                   r"(?P<phone>(?:\+?1[-. ]?)?(?:\([2-9]\d\d\)|[2-9]\d\d)[-. ]?[2-9]\d\d[-. ]?\d{4})\b", re.I)
WEEKDAY = re.compile(r"\b(?:mon(?:day)?|tue(?:s(?:day)?)?|wed(?:nesday)?|thu(?:rs(?:day)?)?|fri(?:day)?|sat(?:urday)?|sun(?:day)?)\b", re.I)
MONTH = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
DAY = re.compile(r"\b(?:(?P<iso>\d{4}-\d{2}-\d{2})|(?P<m>\d{1,2})/(?P<d>\d{1,2})(?:/(?P<y>\d{4}))?|"
                 rf"(?P<month>{MONTH})\.? (?P<day>\d{{1,2}})(?:st|nd|rd|th)?(?:,? (?P<year>\d{{4}}))?)\b", re.I)
TIME = re.compile(r"\b(?:(0?[1-9]|1[0-2])(?::([0-5]\d))?\s*([ap])\.?m\.?|"
                  r"(1[3-9]|2[0-3]):([0-5]\d))\b(?:\s*(?:PT|Pacific time)\b)?", re.I)
SCOPE = (r"(?:(?:the|our|an?|this) )?(?:(?:on[ -]?site|site|initial|door|estimating) )?"
         r"(?:assessment(?: visit)?|visit|inspection|walk[ -]?through)")
SLOT = r"(?:(?:date )?day(?: at| time)? hour|(?:time )?hour(?: on)?(?: date)? day)"
AGREE = r"(?:works?|is fine)(?: for (?:us|me))?"
APPROVE = (rf"(?:(?:please )?(?:go ahead and )?(?:schedule|book) {SCOPE}|"
           rf"(?:i |we )?(?:approve|authorize) (?:scheduling )?{SCOPE}|{SCOPE} is approved)")
INSTRUCTION = re.compile(
    rf"(?:yes |approved |confirmed )?(?:{APPROVE}(?: on| for| at)? {SLOT}(?: {AGREE})?|"
    rf"{SLOT} {AGREE} {APPROVE})(?: please)?", re.I)


def _one(pattern, text, label, required=False):
    matches = list(pattern.finditer(text))
    if len(matches) > 1 or (required and not matches):
        raise ValueError("Confirm one " + label + " in the customer’s reply.")
    return matches[0] if matches else None


def _date(weekday, stamp, start, end):
    if not weekday and not stamp:
        raise ValueError("Confirm a specific visit date.")
    target = None
    if weekday:
        target = "mon tue wed thu fri sat sun".split().index(weekday[0][:3].lower())
    if not stamp:
        day = start + timedelta(days=(target - start.weekday()) % 7)
        if day > end or (end - day).days >= 7:
            raise ValueError("The weekday does not identify one date in the offered window.")
        return day
    if stamp["iso"]:
        try:
            day = date.fromisoformat(stamp["iso"])
        except ValueError:
            raise ValueError("Check the appointment date.") from None
    else:
        month = (int(stamp["m"]) if stamp["m"] else
                 "jan feb mar apr may jun jul aug sep oct nov dec".split().index(stamp["month"][:3].lower()) + 1)
        year = stamp["year"] or stamp["y"]
        candidates = []
        for y in ([int(year)] if year else range(start.year, end.year + 1)):
            try:
                candidate = date(y, month, int(stamp["day"] or stamp["d"]))
            except ValueError:
                continue
            if start <= candidate <= end:
                candidates.append(candidate)
        if len(candidates) != 1:
            raise ValueError("Confirm one valid appointment date in the offered window.")
        day = candidates[0]
    if not start <= day <= end or target is not None and target != day.weekday():
        raise ValueError("The date conflicts with the weekday or offered window.")
    return day


def parse(text, start, end):
    if not isinstance(text, str) or not text.strip() or start > end:
        raise ValueError("Check the visit window and customer’s reply.")
    body = HISTORY.split(text.replace("\r\n", "\n"), 1)[0].strip()
    if len(body) > 2500 or STOP.search(body):
        raise ValueError("Review the question, conditions or additional instructions before booking.")
    body = re.sub(r"(?i)^(?:hi|hello|good (?:morning|afternoon))(?: [\w'’-]+){0,2}[,!]?[ \t]*\n", "", body, count=1)
    body = re.sub(r"(?i)^(?:hi|hello|good (?:morning|afternoon))(?: [\w'’-]+){0,2},\s+", "", body, count=1)
    signoff = re.search(r"(?im)^(?:thanks|thank you|best regards|regards|best)[,.! ]*$", body)
    if signoff:
        signature = body[signoff.end():].strip()
        if signature and not re.fullmatch(PERSON + r"(?: " + PERSON + r"){0,2}", signature):
            raise ValueError("Check the signature for additional details before booking.")
        body = body[:signoff.start()]
    body = re.sub(r"[ \t]+", " ", body)
    site = _one(SITE, body, "labeled street address with city and CA", True)
    address = site["address"]
    if not pds_visit_fit.service_site(address):
        raise ValueError("Confirm that the jobsite is within the service area.")
    body = SITE.sub(" ", body)
    number = _one(PHONE, body, "site phone")
    body = PHONE.sub(" ", body)
    person = _one(CONTACT, body, "named site contact", True)
    if NOT_NAME.search(person["contact"]) or len(person["contact"]) < 2:
        raise ValueError("Confirm the site contact’s name.")
    body = CONTACT.sub(" ", body)
    weekday = _one(WEEKDAY, body, "weekday")
    stamp = _one(DAY, body, "visit date")
    day = _date(weekday, stamp, start, end)
    hour = _one(TIME, body, "exact appointment time with AM or PM", True)
    h = int(hour[4]) if hour[4] else int(hour[1]) % 12 + (12 if hour[3].lower() == "p" else 0)
    minute = int(hour[2] or hour[5] or 0)
    body = TIME.sub(" HOUR ", DAY.sub(" DAY ", WEEKDAY.sub(" WEEKDAY ", body)))
    body = " ".join(re.sub(r"[,;.!]", " ", body).split())
    body = re.sub(r"\bWEEKDAY DAY\b|\bDAY WEEKDAY\b|\bWEEKDAY\b", "DAY", body)
    body = re.sub(r"(?i)\b(date|time):", r"\1", body)
    if (not INSTRUCTION.fullmatch(body) or body.split().count("DAY") != 1 or body.split().count("HOUR") != 1):
        raise ValueError("Confirm explicit approval to schedule the assessment with no other instructions.")
    return dict(address=address, contact=person["contact"], phone=number["phone"] if number else "",
                day=day.isoformat(), time=f"{h:02d}:{minute:02d}")
