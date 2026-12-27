"""Office-reviewed wording from the current customer's request. No external actions."""
from datetime import datetime
import re

from app.services import pds_inquiry_reading as reading, pds_billing_replies as billing
from app.services import pds_estimate_replies as estimates, reply_windows as windows

KINDS = {"Question", "Job status inquiry", "Schedule inquiry", "Work order correspondence",
         "Estimate correspondence", "Purchase order correspondence", "Service request"}
KEYS = re.compile(
    r"\b(?:(?:duplicate|additional|extra|replacement|spare|copy of (?:a |the )?)\s*keys?|"
    r"(?:a|one|two|another|\d+) keys? (?:made|copied|duplicated|cut)|(?:copy|duplicate) (?:a|the|our) key)\b", re.I)
PARTS = re.compile(r"\b(?:parts?|hardware|materials?|shipment|back[ -]?ordered|delivery|tracking)\b", re.I)
SCHEDULE = re.compile(r"\b(?:schedul\w*|reschedul\w*|availab\w*|timing|visit|appointment|move (?:it|this|us) (?:up|to|from)|"
                      r"(?:would|will) (?:be (?:ideal|best|great|fine|perfect)|work)|works? for (?:us|me)|prefer)\b", re.I)
UPDATE = re.compile(r"\b(?:update[ds]?|status|eta|arrival|arrive|timing|tracking|lead time|"
                    r"when (?:will|can|could|do|are|is)|checking (?:back|in)|follow(?:ing)? up)\b", re.I)
HOLD = re.compile(r"\b(?:cancel\w*|hold (?:off|on)|disregard|not (?:approved|needed|authorized)|"
                  r"do not|don['’]t|can['’]t|won['’]t|cannot|unless|no (?:need|longer)|"
                  r"invoice|payment|n\.?t\.?e\.?|approval|approved|price|pricing|quote|"
                  r"lockout|emergency|unsafe|urgent|injur\w*|do not duplicate)\b", re.I)
DATE = r"(?:\d{1,2}[ -]?[a-z]{3,9}[ ,/-]?\s*\d{4}|[a-z]{3,9}\s+\d{1,2},?\s+\d{4}|\d{1,2}/\d{1,2}/\d{4})"
CLOSURE = re.compile(rf"\bclos(?:ed|ing|ure)\b[^.!?]{{0,60}}?\b(noon )?(?:on )?({DATE})\b"
                     rf"[^.!?]{{0,20}}?\breopen(?:ing)? (?:on )?({DATE})\b", re.I)


def newest(row):
    """Read only the first author block. Never use a quoted question as a fallback."""
    subject, body, sender = (row.get(k) or "" for k in ("subject", "body", "sender"))
    source, original, cover = reading.forward(subject, body, sender)
    if source and (reading.FORWARD.match(subject) or reading.mailbox(sender)[1].lower().endswith("@prioritydoors.com")):
        if not source.get("original_sender") or re.search(r"\b(?:ignore|do not|don['’]t|disregard)\b", cover, re.I):
            return ""
        body = original
        # Outlook may quote all lines of a forwarded block, including its From header.
        header = reading.FROM.search(row["body"])
        if header and header[0].lstrip().startswith(">"):
            body = re.sub(r"(?m)^[ \t]*> ?", "", body)
        body = re.sub(r"(?i)^(?:\s*(?:sent|to|cc|bcc|date|subject|reply-to):[^\r\n]*[\r\n]+)+", "", body)
        sender = source["original_sender"]
    if reading.mailbox(sender)[1].lower().endswith("@prioritydoors.com"):
        return ""
    body = estimates.latest_response(body)
    return " ".join(reading.email_request_text(body).split())


def day(raw):
    raw = re.sub(r"[, -]", "", raw)
    for fmt in ("%d%b%Y", "%d%B%Y", "%b%d%Y", "%B%d%Y", "%m/%d/%Y"):
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            pass
    return None


def closure(text):
    match = CLOSURE.search(text)
    if not match:
        return ""
    start, end = day(match[2]), day(match[3])
    if not start or not end or start >= end:
        return ""
    when = "at noon on " if match[1] else "on "
    return f"I’ll keep in mind that you close {when}{start:%B} {start.day} and reopen {end:%B} {end.day}."


def response(topic, label, summary, message):
    return dict(topic=topic, label="Draft " + label + " reply", summary=summary), message


def selected_ticket(req, row):
    """Use a selected ticket to choose who to check with. Never copy its details to the email."""
    if not req or not (ident := row.get("reply_job_id") or row.get("job_id")):
        return {}
    from app.services.pds_ready_work import snapshot
    try:
        rows = snapshot(req) or []
    except (ValueError, TypeError, KeyError, OSError):
        return {}
    return next((job for job in rows if job["id"] == ident), {})


def billing_reply(row, text):
    """Acknowledge the request without quoting proposed recipients or accepting terms."""
    if not text or re.search(r"\b(?:wire|bank|routing number|account number|ACH|do not reply|unsubscribe)\b", text, re.I):
        return None, ""
    review = billing.assess(row.get("subject", ""), row.get("body", ""), row.get("sender", ""))
    if not review:
        return None, ""
    facts = []
    if review["bill_to"]:
        facts.append("the billing address")
    if review["emails"] or (review["contact_request"] and not review["bill_to"]):
        facts.append("where to send your invoices")
    if review["terms"] or billing.TERMS_TOPIC.search(text):
        facts.append("the payment terms")
    if not facts:
        return None, ""
    correction = review["contact_request"] or bool(review["terms"] and "?" not in text) or bool(
        re.search(r"\b(?:change|incorrect|wrong|update|correct|should be)\b", text, re.I))
    opening = ("We’ve just switched to a new system. Sorry for the mix-up, and thanks for letting us know."
               if correction else "Thanks for checking with us.")
    details = ", ".join(facts[:-1]) + " and " + facts[-1] if len(facts)>1 else facts[0]
    return response("billing", "billing", "Verify billing details separately. This reply makes no account changes.",
                    f"{opening} I’ll check {details} with our accounting team and follow up with you.")


def contextual(row, req=None):
    """Return a short review cue and unsent wording. All inserted phrases come from allowlists."""
    kind = row.get("kind")
    if (row.get("channel") == "Phone" or row.get("moses_cc") or row.get("acceptance")
            or row.get("vendor_onboarding")):
        return None, ""
    if kind in ("Payment inquiry", "Invoice correspondence") or (kind == "Question" and row.get("billing_review")):
        return billing_reply(row, newest(row))
    if kind not in KINDS and kind != "Estimate request":
        return None, ""
    text = newest(row)
    if (kind in ("Estimate request", "Estimate correspondence", "Question")
            and reading.QUOTE_FOLLOWUP.search(text)
            and not HOLD.search(reading.QUOTE_FOLLOWUP.sub("", text))
            and not re.search(r"\b(?:new|revised|change|additional|another|schedule|go ahead|proceed)\b", text, re.I)):
        return response("status", "estimate status", "Look up the existing estimate before preparing another one.",
                        "Thanks for following up. I’ll check with our estimator and get back to you with an update.")
    if kind == "Estimate request":
        return None, ""
    text = windows.counteroffer(text)
    if not text or HOLD.search(text):
        return None, ""
    # A standing vendor subject can span multiple jobs. Never infer scope or
    # permission to visit from the subject, a previous message or paperwork.
    if (kind in ("Service request", "Question") and not row.get("job_id")
            and re.search(r"\b(?:vendor partnership|vendor setup|vendor onboarding|service provider)\b",
                          row.get("subject", "") + " " + text, re.I)
            and re.search(r"\b(?:do you|are you able to|can you)\b.{0,45}\b(?:service|repair|work on|handle)\b", text, re.I)
            and not re.search(r"\b(?:dispatch|schedule|technician|send someone|come out|go ahead|proceed|broken|stuck)\b", text, re.I)):
        equipment = [name for pattern,name in (
            (r"\bautomatic(?: entrance)? doors?\b","automatic doors"),
            (r"\bsliding doors?\b","sliding doors"),
            (r"\bgates?\b","gates"),(r"\b(?:fences?|fencing)\b","fencing")) if re.search(pattern,text,re.I)]
        if equipment:
            topic = equipment[0] if len(equipment) == 1 else "the work you described"
            ask = "Is this for a specific repair or for your vendor list?"
            if not row.get("address"):
                ask += " If there’s a repair, could you send the site address?"
            return response("question", "vendor inquiry", "Clarify service scope separately from vendor setup.",
                            f"Thanks for asking about {topic}. {ask}")
    if KEYS.search(text):
        both = re.search(r"\b(?:both doors?|other door|two doors?|2 doors?)\b", text, re.I)
        one = re.search(r"\b(?:one|1|a) (?:duplicate )?key\b", text, re.I)
        ask = ("should one duplicate key open both doors?" if both and one
               else "which door is the key for, and how many copies do you need?")
        if not both and one:
            ask = "which door is the duplicate key for?"
        return response("keys", "key request", "Check the key quantity and authorization before making a copy.",
                        f"Thanks for following up. Just to confirm, {ask} Who can authorize the copy and provide the original key?")
    ticket = selected_ticket(req, row) if UPDATE.search(text) else {}
    parts = bool(PARTS.search(text)) or ticket.get("status") == "Parts on Order"
    if windows.STOP.search(text):
        return None, ""
    if windows.checking(text) and not re.search(r"\b(?:tracking|shipment|parts?)\b", text, re.I):
        return response("status", "arrival window", "Check the current visit with dispatch before offering a change.",
                        "Thanks for checking in. I’ll verify the current arrival window with dispatch and get back to you.")
    slot = windows.preference(text)
    earlier = re.search(r"\b(?:sooner|earlier (?:time|date|opening|slot|appointment)|move (?:it|this|us) up)\b", text, re.I)
    if (earlier and (SCHEDULE.search(text) or kind == "Schedule inquiry")
            and not parts and not re.search(r"\b(?:later|delay|postpone)\b", text, re.I)):
        return response("schedule", "earlier visit", "Check for an earlier opening before moving the visit.",
                        "I’ll ask dispatch about an earlier opening and get back to you before we make any changes.")
    moving = windows.MOVE.search(text)
    if (kind != "Service request" and (windows.requested(text) or
            (SCHEDULE.search(text) and (slot or kind == "Schedule inquiry")))):
        timing = windows.TIMING.search(text)
        if moving:
            message = "I’ll check with dispatch about moving the visit" + (" to " + slot if slot else "")
        elif " or " in slot:
            message = "I’ll check the requested installation dates with dispatch" if re.search(
                r"\binstall(?:ation)?\b", text, re.I) else "I’ll check with dispatch"
            message += " for " + slot
        elif parts and slot:
            message = "I’ll check whether the parts will be here in time for " + slot
        elif parts:
            message = "I’ll check on the parts and review the timing with dispatch"
        elif slot:
            message = "I’ll check with dispatch to see if " + slot + " is available"
        else:
            message = "I’ll check the timing with dispatch"
        detail = closure(text)
        message = "Thanks for letting me know. " + message + " and get back to you."
        if detail:
            message += " " + detail
        elif not slot and windows.UNCLEAR.search(text):
            message += " Could you confirm which day and time window would work for you?"
        elif (not timing and not parts and not earlier and not re.search(
                r"\b(?:confirm|still|eta|arriv\w*|status|update|already|scheduled|booked|when will)\b", text, re.I)):
            message += " " + windows.question(req, "pds")
        summary = "Check " + ("parts and " if parts else "") + ("availability for " + slot if slot else "availability")
        return response("schedule", "scheduling", summary + ". No visit booked by this reply.", message)
    if parts and (UPDATE.search(text) or re.search(r"\b(?:received|in yet|in stock|delivered|shipped)\b.*\?", text, re.I)):
        subject = "tracking information" if "tracking" in text.lower() else "expected delivery date for the parts"
        return response("parts", "parts", "Check delivery timing before giving a date.",
                        f"Thanks for checking in. I’ll check on the {subject} and get back to you.")
    if kind in ("Question", "Job status inquiry", "Schedule inquiry", "Estimate correspondence",
                "Work order correspondence") and UPDATE.search(text):
        if ticket.get("status") == "Scheduled" or re.search(r"\b(?:tech(?:nician)?|arrival|visit|dispatch)\b", text, re.I):
            follow = "check with dispatch on the arrival window"
        elif re.search(r"\b(?:completed|finished|repairs?)\b", text, re.I):
            follow = "check with our team on what’s been completed"
        elif kind == "Estimate correspondence":
            follow = "check where things stand with the estimate"
        else:
            follow = "review the latest job notes with our team"
        return response("status", "update", "Review the ticket before sharing a status.",
                        f"Thanks for checking in. I’ll {follow} and follow up with you.")
    if kind == "Question" and not re.search(r"\b(?:tracking|order|invoice|appointment)\b",text,re.I):
        if re.search(r"\b(?:service area|areas do you (?:cover|service)|do you (?:travel|come out|offer service|provide service|work) (?:in|to)|service (?:our|my|this) (?:area|city|zip))\b",text,re.I):
            missing = "Could you send the site address or ZIP code and a short description of the issue?" if not row.get('address') else "I’ll check coverage for the address you sent and follow up."
            return response("question","service area","Check service coverage with dispatch.",
                            "Thanks for reaching out. "+missing)
        if re.search(r"\b(?:repair|fix|replace|service|work on|install|adjust|help (?:me |us )?with)\b",text,re.I):
            equipment = [label for label,pattern in (
                ("door closer",r"door closers?"), ("panic hardware",r"panic (?:bars?|devices?|hardware)|exit devices?"),
                ("electric strike",r"electric strikes?"), ("door operator",r"(?:automatic |door )operators?"),
                ("door hinges",r"(?:continuous |door |pivot )hinges?"), ("storefront lock",r"storefront locks?"),
                ("security grille",r"security grill(?:e)?s?"), ("gate operator",r"gate operators?")) if re.search(r"\b(?:"+pattern+r")\b",text,re.I)]
            if equipment:
                topic=equipment[0] if len(equipment)==1 else "door hardware"
                missing=[]
                if not row.get('address') and not row.get('job_id'):
                    missing.append("the jobsite address")
                if not any(f.get("photo_type") and not f.get("signature_image") for f in row.get("files",[])):
                    missing.append("a photo of the hardware")
                ask=("Could you send "+" and ".join(missing)+" so our team can review the work?" if missing
                     else "We’ll review the site details and photos with our team and get back to you.")
                return response("question","hardware service","Check scope and site before proposing service.",
                                f"Thanks for asking about the {topic}. "+ask)
    door = re.search(r"\b(automatic|sliding|storefront|interior|exterior|commercial|glass|roll[- ]up) doors?\b", text, re.I)
    if kind == "Question" and door and re.search(r"\b(?:do you|can you|are you able to)\b", text, re.I):
        missing = []
        if not row.get("address") and not row.get("job_id"):
            missing.append("the jobsite address")
        if not any(f.get("photo_type") and not f.get("signature_image") for f in row.get("files", [])):
            missing.append(f"a photo of the {door[1].lower()} door")
        if missing:
            message = f"Could you send {' and '.join(missing)} so we can take a closer look?"
        else:
            message = "I’ll review the details with our team and follow up about the door."
        return response("question", "service", "Review the customer’s service question.",
                        "Thanks for reaching out. " + message)
    return None, ""
