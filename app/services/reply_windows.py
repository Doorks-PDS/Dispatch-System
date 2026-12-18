"""Tentative windows for office-reviewed email. Never calculate or reserve a slot here."""
import re

WEEKDAY = r"(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)"
PERIOD = r"(?:morning|afternoon|evening)"
CLOCK = r"(?:1[0-2]|0?[1-9])(?::[0-5]\d)?\s*[ap]\.?m\.?"
DAY = re.compile(
    rf"\b(?:(this|next) )?(?:(early|late) )?({WEEKDAY})(?: ({PERIOD}))?(?: (early|late))?"
    rf"(?: (?:at )?({CLOCK}))?(?!\w)", re.I)
# Even when we cannot safely restate a constraint, don't offer a conflicting window.
TIMING = re.compile(
    rf"\b(?:{WEEKDAY}s?|{PERIOD}s?|{CLOCK}|noon|midday|today|tonight|tomorrow|weekends?|weekdays?|"
    r"this week|next week|next month|after lunch|before lunch|first thing|earliest|asap|as soon as|"
    r"\d{1,2}[:/]\d{1,2}|(?:at|after|before|between|by) \d{1,2}|"
    r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.? \d{1,2})\b", re.I)
MOVE = re.compile(
    r"\b(?:reschedul\w*|(?:move|moving|change|push back) (?:our |the |my |this )?"
    r"(?:delivery|visit|appointment|installation|install|pickup|date|time|it|this|us)\b|"
    rf"(?:move|moving) from|instead of (?=(?:next |this )?{WEEKDAY}\b))\b", re.I)
REQUEST = re.compile(
    r"\b(?:schedul(?:e|ing)|book (?:a|an|the)|on (?:your|the) calendar|"
    r"(?:any|have|next|earlier|first) (?:available )?openings?|"
    r"(?:can|could|when|would) (?:you|someone|your (?:crew|tech|team)) (?:please )?"
    r"(?:come (?:out|by|over)|visit|stop by|get here|make it)|"
    r"(?:do you have|what(?:['’]s| is) your) (?:any )?availability|"
    r"when (?:are you|is your team) (?:free|available))\b", re.I)
PREFERENCE = re.compile(
    r"\b(?:works|work for (?:us|me|you)|would (?:be|work)|is (?:fine|great|best|ideal|perfect|good)|"
    r"(?:can|could) (?:we|you|i) (?:do|make)|prefer|available|availability|how about|"
    r"(?:we|i) can (?:only )?do|instead|sounds (?:good|great)|"
    r"(?:can|could) (?:you|we|i) (?:deliver|pick up)|(?:would|does) .{1,36} work)\b", re.I)
CONFLICT = re.compile(
    r"\b(?:not|no(?: longer)?|except|avoid|unavailable|can['’]t|cannot|won['’]t|doesn['’]t|"
    r"don['’]t|do not|closed|reopen|before|after|between|until|by|deadline|last|yesterday)\b", re.I)


def requested(text):
    """Short counteroffers matter even when the subject still says 'Order update'."""
    if re.search(r"\b(?:delivery address|door openings?|stock|inventory|in (?:oak|maple|walnut)|"
                 r"availability (?:of|for) (?:[a-z-]+ ){0,3}(?:parts?|doors?|materials?))\b", text, re.I):
        return False
    if re.fullmatch(rf"(?:how about )?(?:this |next )?{WEEKDAY}(?: {PERIOD})?(?: (?:at )?{CLOCK})?[.!? ]*", text, re.I):
        return True
    return bool(MOVE.search(text) or REQUEST.search(text) or (TIMING.search(text) and PREFERENCE.search(text)))


def preference(text):
    """Echo a clear day or two, never arbitrary prose, deadlines or the old appointment."""
    choices = {}
    for sentence in re.split(r"[!?\n]|\.(?=\s|$)", text):
        if not (requested(sentence) or re.search(r"\b(?:appointment|visit|timing)\b", sentence, re.I)):
            continue
        if MOVE.search(sentence):
            destination = re.search(r"\b(?:to|instead on)\b(?=\s+(?:(?:next|this|early|late)\s+)*" + WEEKDAY + r"\b)", sentence, re.I)
            if destination:
                sentence = sentence[destination.end():]
            elif re.search(r"\bfrom\b", sentence, re.I):
                continue
            sentence = re.split(r"\b(?:from|instead of)\b", sentence, maxsplit=1, flags=re.I)[0]
        if CONFLICT.search(re.sub(r"\b(?:come|stop) by\b", "", sentence, flags=re.I)):
            continue
        # Ranges, multiple clocks or a clock not attached to a day need a human reading.
        if TIMING.search(DAY.sub("", sentence)) or re.search(r"\d\s*[-–]\s*\d", sentence):
            continue
        for match in DAY.finditer(sentence):
            if re.search(r"\b(?:arrive|arrival|expected|due|shipped|delivered)\s+(?:(?:on|for)\s+)?$",
                         sentence[:match.start()], re.I):
                continue
            week, early, day, period, late, clock = match.groups("")
            if clock and (early or late or period):
                continue
            timing = " ".join(filter(None, (week.lower(), (early or late).lower(), day.title(), period.lower(),
                                             "at " + clock.upper() if clock else "")))
            if day.lower() in choices and timing.lower() not in choices[day.lower()].lower():
                return ""
            choices[day.lower()] = max(timing, choices.get(day.lower(), ""), key=len)
    return " or ".join(choices.values()) if len(choices) <= 2 else ""


def question(req, platform):
    from app.services.office_preferences import scheduling
    prefs = scheduling(req, platform)
    days = prefs["lead_days"]
    advance = {1: " starting tomorrow", 2: " a couple of days out", 3: " a few days out",
               7: " about a week out"}.get(days, f" about {days} days out")
    if prefs["prefers_mornings"]:
        return f"Would a morning{advance} work for you?"
    return f"Would a time{advance} work for you?"
