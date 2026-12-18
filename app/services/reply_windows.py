"""Tentative windows for office-reviewed email. Never calculate or reserve a slot here."""
import re

WEEKDAY = r"(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)"
PERIOD = r"(?:morning|afternoon|evening)"
ABBR = r"(?:mon|tues?|wed(?:s)?|thu(?:rs?)?|fri|sat|sun)"
DAYS = "Monday Tuesday Wednesday Thursday Friday Saturday Sunday".split()
DAY_NAMES = {day[:3].lower(): day for day in DAYS}
CLOCK = r"(?:1[0-2]|0?[1-9])(?::[0-5]\d)?\s*[ap]\.?m\.?"
DAY = re.compile(
    rf"\b(?:(this|next) )?(?:(early|late) )?({WEEKDAY})(?: ({PERIOD}))?(?: (early|late))?"
    rf"(?: (?:at )?({CLOCK}))?(?!\w)", re.I)
# Even when we cannot safely restate a constraint, don't offer a conflicting window.
TIMING = re.compile(
    rf"\b(?:{WEEKDAY}s?|{ABBR}|{PERIOD}s?|{CLOCK}|noon|midday|today|tonight|tomorrow|weekends?|weekdays?|"
    r"(?:this|next|later this|the following) (?:week|month)|after lunch|before lunch|first thing|"
    r"earliest|asap|as soon as|end of (?:the )?day|(?:one|two|three|a few|\d+) (?:days?|weeks?) (?:out|from now)|"
    r"\d{1,2}[:/]\d{1,2}|(?:at|after|before|between|by) \d{1,2}|"
    r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.? \d{1,2})\b", re.I)
MOVE = re.compile(
    r"\b(?:reschedul\w*|(?:move|moving|change|push back) (?:our |the |my |this )?"
    r"(?:delivery|visit|appointment|installation|install|pickup|date|time|it|this|us)\b|"
    rf"(?:move|moving) from|instead of (?=(?:next |this )?{WEEKDAY}\b))\b", re.I)
REQUEST = re.compile(
    r"\b(?:schedul(?:e|ing)|book (?:a|an|the)|on (?:your|the) calendar|"
    r"(?:any|have|next|earlier|first) (?:available )?(?:openings?|slots?)|"
    r"(?:get|fit|squeeze|work) (?:us|me|this) (?:in|on the books)|(?:line up|set up) (?:a |the |our )?(?:visit|appointment)|"
    r"(?:which|what) (?:days?|times?|dates?) (?:do you have|are (?:open|available)|work for you)|"
    r"(?:can|could|when|would) (?:you|someone|your (?:crew|tech|team)) (?:please )?"
    r"(?:come (?:out|by|over)|visit|stop by|get here|make it)|"
    r"(?:do you have|what(?:['’]s| is) your) (?:any )?availability|"
    r"when (?:are you|is your team) (?:free|available)|when (?:can|could) (?:we |you )?(?:start|do this|install))\b", re.I)
PREFERENCE = re.compile(
    r"\b(?:works|work for (?:us|me|you)|would (?:be|work)|is (?:fine|great|best|ideal|perfect|good)|"
    r"(?:can|could) (?:we|you|i) (?:do|make)|prefer|available|availability|how about|"
    r"(?:we|i) can (?:only )?do|instead|sounds (?:good|great)|can make|open (?:on|for)|"
    r"would (?:be )?(?:best|great|ideal|possible)|is (?:possible|open)|"
    r"(?:can|could) (?:you|we|i) (?:deliver|pick up)|(?:would|does) .{1,36} work)\b", re.I)
CONFLICT = re.compile(
    r"\b(?:not|no(?: longer)?|except|avoid|unavailable|can['’]t|cannot|won['’]t|doesn['’]t|"
    r"don['’]t|do not|closed|reopen|before|after|between|until|by|deadline|last|yesterday|through|excluding|other than)\b", re.I)


# Status questions must never be answered as an invitation to book another appointment.
CHECK_VISIT = re.compile(
    r"\b(?:still (?:on(?! track)|coming|planning|scheduled|set|booked|happening)|"
    r"(?:are we|is (?:our|the|my) (?:appointment|visit|delivery)) (?:still )?(?:scheduled|confirmed|booked|on)|"
    r"(?:confirm|verify|check)(?: (?:the|our|my|your|today['’]s|tomorrow['’]s))? "
    r"(?:appointment|visit|arrival|arrival window|delivery (?:slot|window))|"
    r"(?:what time|when) (?:is|will|are|should|do) (?:the |your |our )?"
    r"(?:tech(?:nician)?|team|crew|driver|installer|you (?:(?:be )?(?:here|there|arrive|coming)|get here)|visit|appointment)|"
    r"(?:eta|arrival window) (?:for|on) (?:the |our |your )?(?:tech(?:nician)?|appointment|visit|crew|driver)|"
    r"(?:any|an) (?:word|update|news) (?:on|about) (?:our |the |my )?(?:visit|appointment|scheduling))\b", re.I)
STOP = re.compile(
    r"\b(?:do not|don['’]t|cancel\w*|disregard|never mind|nevermind|hold (?:off|on)|on hold|"
    r"no (?:need|longer needed)|(?:we|i)(?:['’]ll| will) (?:call|reach out|contact you) (?:back )?to schedule|"
    r"(?:not|never) (?:ready|approved|authorized)|ignore (?:all |the )?(?:previous|prior) (?:instructions?|messages?))\b", re.I)
UNCLEAR = re.compile(
    r"\b(?:instead|actually|scratch that|correction|change of plans?|on second thought|rather than|"
    r"no longer|doesn['’]t work|does not work|unavailable|either day|the other (?:one|day)|same time|"
    r"same (?:day|slot|window)|any (?:day|time) except)\b", re.I)
CHAT = re.compile(
    r"(?:(?:hey )?(?:atlas|moses)[, ]+)?(?:"
    r"(?:what|which) (?:date|day|time|window|time window|availability|timing)s? (?:did|do|does) "
    r"(?:they|the customer|the client) (?:ask for|request|want|prefer|give(?: us)?|suggest)|"
    r"when (?:did|do|does) (?:they|the customer|the client) (?:want|need) (?:it|this|us|us there|us to come(?: out)?|the visit|the appointment)|"
    r"(?:what|which) (?:day|time|window|date)s? (?:work|works) for (?:them|the customer)|"
    r"(?:did|do) they (?:ask to|want to) (?:reschedule|move (?:it|the visit))|"
    r"what(?:'s| is) (?:their|the requested) (?:availability|timing|time window|date|window)|"
    r"(?:show|check|review|summarize) (?:me )?(?:the |their )?(?:requested (?:timing|dates?|window)|scheduling request)"
    r")[.!? ]*", re.I)


def normalize(text):
    """Expand unambiguous short day names and collapse harmless email line wraps."""
    text = " ".join(text.split())
    # Dates in URLs and mailbox names have no scheduling significance.
    text = re.sub(r"https?://\S+|\S+@\S+", " ", text, flags=re.I)
    return re.sub(rf"\b{ABBR}\b\.?(?!\w)", lambda m: DAY_NAMES.get(m[0][:3].lower(), m[0]), text, flags=re.I)


def checking(text):
    return bool(CHECK_VISIT.search(text) and not MOVE.search(text) and not STOP.search(text)
                and not re.search(r"\b(?:available|availability|openings?|slots?)\b", text, re.I))


def requested(text):
    """Short counteroffers matter even when the subject still says 'Order update'."""
    if STOP.search(text) or re.search(
            r"\b(?:delivery address|door openings?|stock|inventory|in (?:oak|maple|walnut)|"
            r"availability (?:of|for) (?:[a-z-]+ ){0,3}(?:parts?|doors?|materials?)|"
            r"(?:shipment|order|parts?) (?:is |are )?(?:on schedule|available)|"
            r"(?:holiday|production|payment|shipping|maintenance) schedule)\b", text, re.I):
        return False
    if re.fullmatch(rf"(?:how about |actually,? )?(?:this |next )?{WEEKDAY}(?: {PERIOD})?(?: (?:at )?{CLOCK})?[.!? ]*", normalize(text), re.I):
        return True
    return bool(MOVE.search(text) or REQUEST.search(text) or (TIMING.search(text) and PREFERENCE.search(text)))


def counteroffer(text):
    """Isolate a clear new offer after a single, explicitly withdrawn weekday."""
    match = re.fullmatch(
        rf"(?:this |next )?({WEEKDAY})(?: {PERIOD})? (?:no longer works|doesn['’]t work|won['’]t work)"
        r"(?: for (?:us|me))?[.!?, ]+(?:but )?(.+)", normalize(text), re.I)
    if match and not re.search(rf"\b{match[1]}\b", match[2], re.I) and preference(match[2]):
        return match[2]
    return text


def preference(text):
    """Echo only a clear choice. No appointment arithmetic, deadlines or previous slots."""
    if STOP.search(text) or checking(text):
        return ""
    text = normalize(text)
    # A customer's explicit correction supersedes the earlier suggestion, even
    # within the same message. Never revive a date if the correction is unclear.
    text = re.split(r"\b(?:actually|scratch that|correction|on second thought|change of plans)\b[:, ]*", text, flags=re.I)[-1]
    choices = {}
    excluded = set()
    for sentence in re.split(r"[!?]|\.(?=\s|$)", text):
        sentence = sentence.strip(" ,")
        if not sentence:
            continue
        if MOVE.search(sentence):
            destination = re.search(r"\b(?:to|instead on)\b(?=\s+(?:(?:next|this|early|late)\s+)*" + WEEKDAY + r"\b)", sentence, re.I)
            if destination:
                sentence = sentence[destination.end():].strip()
            elif re.search(r"\bfrom\b", sentence, re.I) or re.search(
                    rf"\b{WEEKDAY}(?: {PERIOD})?(?:['’]s)? (?:appointment|visit|delivery|pickup)\b", sentence, re.I):
                continue
            sentence = re.split(r"\b(?:from|instead of)\b", sentence, maxsplit=1, flags=re.I)[0]
        elif not requested(sentence):
            if CONFLICT.search(sentence):
                excluded.update(m[3].lower() for m in DAY.finditer(sentence))
            continue
        if CONFLICT.search(re.sub(r"\b(?:come|stop) by\b", "", sentence, flags=re.I)):
            excluded.update(m[3].lower() for m in DAY.finditer(sentence))
            continue
        # Never reduce a range, a timezone or several clocks to a different offer.
        remaining = DAY.sub("", sentence)
        if TIMING.search(remaining) or re.search(
                r"\b\d{1,2}\b|\b(?:[pmce][ds]t|utc|gmt|pacific|eastern|central|mountain|am|pm|ish)\b", remaining, re.I):
            return ""
        offered = list(DAY.finditer(sentence))
        if len(offered) > 1 and not re.search(r"\bor\b", sentence, re.I):
            return ""
        for match in offered:
            if re.search(r"\b(?:arrive|arrival|expected|due|shipped|delivered|scheduled|booked|was|were)\s+(?:(?:on|for)\s+)?$",
                         sentence[:match.start()], re.I):
                continue
            week, early, day, period, late, clock = match.groups("")
            if clock and (early or late or period):
                return ""
            timing = " ".join(filter(None, (week.lower(), (early or late).lower(), day.title(), period.lower(),
                                             "at " + clock.upper() if clock else "")))
            previous = choices.get(day.lower(), "")
            if previous and timing.lower() not in previous.lower() and previous.lower() not in timing.lower():
                return ""
            choices[day.lower()] = max(timing, previous, key=len)
    if len(choices) > 2 or excluded.intersection(choices):
        return ""
    return " or ".join(choices.values())


def summarize(row, platform):
    """Read-only timing follow-up for one explicitly selected inbox ticket."""
    if row.get("inbox_folder") in {"Trash", "Spam"} or row.get("channel") == "Phone":
        return "Select a customer email in the inbox to review a timing request."
    if platform == "pds":
        from app.services.pds_reply_drafts import newest, KINDS
        text = newest(row) if row.get("kind") in KINDS and not row.get("moses_cc") else ""
    else:
        from app.services.pds_inquiry_reading import reply_request
        text = (reply_request(row["subject"], row["body"], row["sender"])
                if row.get("kind") == "Inquiry" and not row["fields"].get("mail_signal") else "")
    if STOP.search(text):
        return "The latest message contains a hold or cancellation. Check the original before changing anything."
    if checking(text):
        return "They’re checking an existing appointment. Verify the current window with the team before replying."
    text = counteroffer(text)
    if not requested(text):
        return "I couldn’t verify a requested visit window in the latest message. Check the original before offering a time."
    if slot := preference(text):
        action = "asked to move the appointment to" if MOVE.search(text) else "suggested"
        return f"They {action} {slot}. Check availability before confirming. No booking was made here."
    if TIMING.search(text) or UNCLEAR.search(text):
        return "They mentioned timing, but I can’t identify one clear window. Review their constraints before replying."
    return "They asked about scheduling without giving a window. Ask which days work before confirming."


def question(req, platform):
    from app.services.office_preferences import scheduling
    prefs = scheduling(req, platform)
    if prefs.get("ask_availability"):
        return "Could you share a couple of days and time windows that work for you?"
    days = prefs["lead_days"]
    advance = {1: " starting tomorrow", 2: " a couple of days out", 3: " a few days out",
               7: " about a week out"}.get(days, f" about {days} days out")
    if prefs["prefers_mornings"]:
        return f"Would a morning{advance} work for you?"
    return f"Would a time{advance} work for you?"
