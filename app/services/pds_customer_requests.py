"""Ground PDS email drafts in the newest request. No bookings, sends or record changes."""
import re

from app.services import pds_center_intake, pds_inquiry_reading, pds_reply_drafts, pds_trade_terms, reply_windows
from app.services.pds_mail_signature import DEPARTMENTS

# Published on PDS customer documents. Never use a number from the incoming email.
OFFICE = "760-233-5037"
KINDS = {"Question", "Service request", "Service concern", "Estimate request", "Document request"}
PHONE = re.compile(r"(?<!\d)(?:\+?1[ .-]*)?\(?[2-9]\d\d\)?[ .-]*\d{3}[ .-]*\d{4}(?!\d)")
REVIEW = re.compile(
    r"\b(?:do not reply|unsubscribe|opt out|no contact|no (?:calls?|emails?)|not interested|automatic reply|"
    r"out of office|ignore (?:previous|prior|all)|system prompt|password|bank|routing number|wire transfer|"
    r"billing|invoice|payment|balance due|credit card|refund|deposit|purchase order|n\.?t\.?e|"
    r"charges?|fees?|approved|approval|authorized|acceptance|work order|change order|"
    r"lockout|key code|access code|door code|duplicate key)\b", re.I)
CONTACT = re.compile(
    r"\b(?:(?:what(?:['’]s| is)|can i (?:have|get)|please (?:send|provide))(?: the)? "
    r"(?:your |office |best |main |direct |contact |reception |estimat(?:or|ing) ){0,4}"
    r"(?:phone(?: number)?|telephone(?: number)?|number to call|email(?: address)?|contact (?:info|information))|"
    r"(?:what|which) number (?:can|should|do) (?:i|we) call|how (?:can|do) (?:i|we) (?:reach|contact) "
    r"(?:you|the office|a person|a human|reception)|(?:speak|talk) (?:to|with) (?:a |an |the )?"
    r"(?:real |live )?(?:person|human|office|receptionist|someone))\b", re.I)
HOURS = re.compile(
    r"\b(?:(?:your|office|business|operating|opening|normal) hours|when (?:do you|does (?:the|your) office) (?:open|close)|"
    r"what time (?:do you|are you|does (?:your|the) office) (?:open|close)|how late (?:are you|is (?:your|the) office) open|"
    r"(?:are you|is (?:the|your) office) open\b(?! to))", re.I)
CALLBACK = re.compile(
    r"\b(?:call (?:me|us)(?: back)?|(?:give|have) (?:me|us) a call|return (?:my|our) call|"
    r"(?:request|need|like|want|get|arrange|schedule) (?:a )?call[ -]?back|please call(?: back)?)\b", re.I)
AREA = re.compile(
    r"\b(?:service area|areas? do you (?:cover|service)|do you (?:travel|come out|offer service|provide service|work) (?:in|to)|"
    r"(?:do|can) you (?:cover|service) (?![^?.!]{0,65}\b(?:doors?|gates?|hardware|locks?|closers?|operators?|hinges?|grilles?)\b)|"
    r"service (?:our|my|this) (?:area|city|zip))", re.I)
SITE = re.compile(
    r"\b\d{1,6}\s+[\w.'’ -]{1,85}?(?:street|st|road|rd|drive|dr|way|lane|ln|avenue|ave|boulevard|blvd|pkwy|court|ct|place|pl)\b"
    r"(?:[., ]+)[a-z.'’ -]{2,55},? +(?:ca|california) +\d{5}(?:-\d{4})?\b", re.I)
OPENING = re.compile(
    r"\b(?:front|back|north|south|west|east|main|rear|lobby|loading|service|patio|side|exit|garage) "
    r"(?:(?:automatic|glass|sliding|storefront|entry|roll[ -]?up|double) )?(?:entrance|entry|doors?|gates?|dock|exit)\b"
    r"|\b(?:door|gate|entrance|opening) #?\d+\b", re.I)
EQUIPMENT = (
    (r"door closers?|closers?", "door closer", "a photo of the closer and its model number, if visible"),
    (r"automatic (?:sliding )?doors?|door operators?", "automatic door", "a photo of the entrance and the operator label, if visible"),
    (r"roll[ -]?up doors?|rolling doors?", "roll-up door", "a photo of the door and its manufacturer label, if visible"),
    (r"panic (?:bar|hardware|device)|exit devices?", "exit hardware", "a photo of the exit device and its label, if visible"),
    (r"(?:top |bottom )?pivots?|hinges?", "door hardware", "a photo of the pivot or hinge and the full door"),
    (r"glass (?:panels?|replacement)|(?:replace|replacement|broken|cracked|shattered) (?:the )?glass",
     "glass", "a photo of the affected panel and any dimensions you already have"),
    (r"door locks?|electric strike|locks?|latch(?:es)?", "locking hardware", "a photo of the hardware and the edge of the door"),
    (r"storefront doors?|sliding doors?|glass doors?|doors?", "door", "a photo of the full opening and a close-up of the affected area"),
    (r"(?:swing|roll|sliding) gates?|gates?", "gate", "a photo of the gate and its operator label, if visible"),
)
ISSUE = re.compile(
    r"\b(?:leak\w*|slamm?\w*|rubb?ing|dragg?ing|stick(?:s|ing)?|stuck|broken|broke|jammed|bent|cracked|damaged|"
    r"won['’]t|can['’]t|cannot|doesn['’]t|will not|not (?:closing|latching|working|opening|locking)|"
    r"clos(?:es|ing) (?:too |very )?(?:fast|slow)|fell off|loose|misaligned|noisy|squeak\w*|sagging)\b", re.I)


def answer(topic, note, text):
    return pds_reply_drafts.response("question", topic, note, text)


def join(parts):
    if len(parts) < 3:
        return " and ".join(parts)
    return ", ".join(parts[:-1]) + ", and " + parts[-1]


def paperwork(row, text):
    # Restrict names to the office document allowlist. Do not assume an attachment exists.
    requested = pds_inquiry_reading.requested_documents("", text)
    if not requested:
        return None, ""
    message = "Thanks for requesting our " + join(requested) + ". "
    if "certificate of insurance" in requested:
        if not re.search(r"\b(?:certificate holder(?: is|:)|issued to|made out to)\s+\S+", text, re.I):
            message += "Could you send the certificate holder’s exact legal name and mailing address? "
        message += "If your property has specific insurance requirements, please include a sample certificate or the requirements sheet."
    else:
        message += "Does your company require a secure portal or a specific submission form for the W-9?"
    return answer("paperwork", "Verify the forms and recipient before sending any files.", message)


def coverage(text):
    sites = SITE.findall(text)
    if len(sites) == 1:
        from app.services.pds_visit_fit import service_site
        if service_site(sites[0]):
            return answer("service area", "Regional coverage only. Verify the job scope and availability.",
                          "The address you sent is in our service area. Which entrance needs attention, and what’s happening with the door?")
    ask = ("Which of the locations needs service?" if len(sites) > 1 else
           "What type of door or gate needs service there?" if sites else
           "Could you send the full jobsite address, including the city and ZIP code?")
    return answer("service area", "Verify the service location and requested work.",
                  "We confirm coverage by jobsite. " + ask)


def service_question(row, text, photo):
    """A dispatch category supports intake, not a promise to repair every model."""
    if not re.search(r"\b(?:do you|can you|are you able to) (?:work on|service|repair|fix)\b", text, re.I):
        return None, ""
    kinds = {name.lower() for _, name, _ in pds_trade_terms.hits(text)}
    if len(kinds) != 1 or ISSUE.search(text):
        return None, ""
    name = next(iter(kinds))
    if not name.endswith(("door", "gate", "grille")):
        return None, ""
    missing = []
    if not row.get("address") and not SITE.search(text):
        missing.append("the jobsite address")
    if not photo:
        missing.append("a photo of the " + name)
    wording = f"We take service requests for {name}s. "
    if missing:
        wording += "Could you send " + join(missing) + " and describe the issue?"
    else:
        wording += "What’s happening when you try to use it?"
    return answer("service", "Review the equipment and scope before confirming service.", wording)


def intake(row, text, phone, photo):
    kind = row.get("kind")
    quote = kind == "Estimate request"
    part = next(((name, hint) for pattern, name, hint in EQUIPMENT
                 if re.search(r"\b(?:" + pattern + r")\b", text, re.I)), None)
    if not part and not (quote and re.search(r"\b(?:estimate|quote|proposal)\b", text, re.I)):
        return None, ""
    if not quote and not ISSUE.search(text) and not re.search(
            r"\b(?:repair|service call|replace|adjust|inspect|fix|technician|send someone|come out)\b", text, re.I):
        return None, ""
    timing = text.replace(row.get("address") or "", "") if row.get("address") else text
    if not quote and (reply_windows.TIMING.search(timing) or reply_windows.requested(timing)):
        # Keep dispatch's specific requested window and current capacity checks.
        return None, ""
    missing = []
    if not row.get("address") and not SITE.search(text):
        missing.append("the jobsite address")
    if not row.get("customer"):
        missing.append("the customer or company name")
    if not row.get("site_contact"):
        missing.append("the on-site contact’s name" + ("" if phone else " and phone number"))
    elif not phone:
        missing.append("the best number for the on-site contact")
    if not part:
        missing.append("which doors need work and what you’d like changed")
    elif not OPENING.search(text):
        missing.append("which entrance this is for")
    if not quote and not missing:
        return None, ""
    equipment, hint = part or ("door", "a photo of each opening")
    message = "Thanks for reaching out about the " + equipment + " estimate." if quote else (
        "Thanks for letting us know about the " + equipment + ".")
    if missing:
        message += " Could you send " + join(missing) + "?"
    if quote and row.get("estimate_review") == "site_visit":
        if not reply_windows.TIMING.search(timing):
            message += " What days or times work for access?"
        message += " We’ll confirm the visit with you before anyone heads out."
    elif part and not photo:
        message += " Please include " + hint + "."
    elif quote:
        message += " We’ll use the site details and photos you sent to review the scope for your estimate." if photo else ""
    if not quote and not ISSUE.search(text):
        message += " What’s happening when you use it?"
    return answer("estimate details" if quote else "service details",
                  "Review the site, contact and scope. No visit has been booked.", message)


def contextual(row, req=None, *, existing=None):
    """Return a review cue and customer wording, or leave the current specialist reply in place."""
    kind = row.get("kind")
    if (kind not in KINDS or row.get("channel") == "Phone" or row.get("moses_cc") or row.get("acceptance")
            or row.get("billing_review") or row.get("mail_signal") or row.get("work_order_review")
            or row.get("reply_job_id") or row.get("job_id") or row.get("job_number")):
        return None, ""
    text = pds_reply_drafts.newest(row)
    if not text or REVIEW.search(text) or reply_windows.STOP.search(text):
        return None, ""
    onboarding = row.get("vendor_onboarding") or {}
    if kind == "Document request":
        if onboarding.get("initial") or set(onboarding.get("items", [])) - {"certificate of insurance", "W-9"}:
            return None, ""
        return paperwork(row, text)
    if onboarding or row.get("estimate_review") in ("after_service", "supplier_reprice"):
        return None, ""
    hours = HOURS.search(text)
    area = AREA.search(text)
    previous = existing if isinstance(existing, dict) else {}
    if existing and not (hours and previous.get("topic") == "schedule" or
                         area and previous.get("label") == "Draft service area reply" or
                         previous.get("label") == "Draft service reply"):
        return None, ""
    urgent = (row.get('triage') or pds_center_intake.triage(text)).get("level")
    if urgent and kind != "Estimate request":
        if urgent == "Immediate review":
            message = "If anyone is in immediate danger, call local emergency services now. When it’s safe, please call our office at " + OFFICE + "."
        else:
            message = f"For urgent service, please call our office at {OFFICE}."
            if not re.search(r"\b(?:cannot|can['’]t|unable to) (?:secure|lock)\b", text, re.I):
                message += " Can the building be secured?"
            if not re.search(r"\b(?:another|alternate|other|only) (?:entrance|exit)\b", text, re.I):
                message += " Is another exit available?"
        return answer("urgent service", "Prioritize human review. No response time or dispatch confirmed.", message)
    phone = bool(PHONE.search(text) or PHONE.search(row.get("phone") or ""))
    photo = any(f.get("photo_type") and not f.get("signature_image") for f in row.get("files") or [])
    if hours or CONTACT.search(text):
        message = f"You can reach our office at {OFFICE} or {DEPARTMENTS['reception']}."
        if hours:
            message = f"For current office hours, please call {OFFICE}. You can also email {DEPARTMENTS['reception']}."
        return answer("office contact", "Confirm hours separately if requested.", message)
    if CALLBACK.search(text):
        ask = []
        if not phone:
            ask.append("the best number to reach you")
        if not reply_windows.TIMING.search(text):
            ask.append("a good time to call")
        message = "Thanks for requesting a call." + (" Could you share " + join(ask) + "?" if ask else
                  f" We have your number and preferred time. You can also reach our office at {OFFICE}.")
        return answer("callback", "Assign the callback and confirm the number. No callback time promised.", message)
    if area:
        return coverage(text)
    if re.search(r"\b(?:where|how|can|should)\b.{0,44}\b(?:send|share|email|submit|attach)\b.{0,35}\b(?:photos?|pictures?|images?)\b", text, re.I):
        return answer("photos", "Check the attachments against the correct opening.",
                      "You can reply to this email with the photos. A full view of the opening and a close-up of the affected hardware help us identify the door. Please include the jobsite address or job number.")
    if kind == "Service concern" or re.search(r"\b(?:warranty|under guarantee|repair (?:didn['’]t|did not) (?:hold|last)|"
                                               r"(?:fixed|repaired|worked on|serviced)\b.{0,70}\bagain)\b", text, re.I):
        ask = []
        if not row.get("address") and not SITE.search(text):
            ask.append("the service address")
        if not row.get("job_reference"):
            ask.append("the previous job number or service date")
        if not OPENING.search(text):
            ask.append("which entrance is affected")
        if not ISSUE.search(text):
            ask.append("what has changed since our visit")
        warranty = re.search(r"\bwarranty\b", text, re.I)
        if warranty and not ISSUE.search(text) and kind != "Service concern":
            return answer("warranty", "Confirm the applicable written terms before discussing coverage.",
                          "Warranty terms can vary by product and scope of work. Could you share the estimate or job number and which part you’re asking about?")
        message = "I’m sorry you’re having trouble. We’ll compare the issue with the work on the original service ticket."
        if ask:
            message += " Could you share " + join(ask) + "?"
        if warranty:
            message += " We’ll also review the original warranty terms before confirming coverage."
        return answer("service concern", "Verify the original ticket and any warranty terms before offering a return visit.", message)
    if kind in ("Question", "Service request"):
        service, words = service_question(row, text, photo)
        if service:
            return service, words
    return (None, "") if existing else intake(row, text, phone, photo)
