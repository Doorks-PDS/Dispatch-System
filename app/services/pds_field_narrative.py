"""Extract explicitly stated field observations and proposed labor from a technician's message."""
import re


COUNT = r"(?:\d+(?:\.\d+)?|an?|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)"
HOURS = r"(?:hours?|hrs?|h)"
MINUTES = r"(?:minutes?|mins?|m)"
DURATION = (rf"(?:half an? hour|{COUNT}(?:\s*(?:to|[-–])\s*{COUNT})?\s*(?:and a half )?"
            rf"(?:{HOURS}(?: and a half|\s*(?:and )?\d{{1,2}}\s*{MINUTES})?|{MINUTES}))")
STAFF = r"(?:(?:one|two|1|2|single)\s*[- ]?\s*(?:tech(?:nician)?s?|men|guys?)|crew|single)"
FUTURE = r"(?:allow|allot|budget|quote|estimate|need(?:s)?|plan (?:on|for)|figure (?:on|about)|give (?:me|us)|set aside|(?:will|would|should) take|time (?:needed|required)(?: is)?|labor(?: time)?)"
VERB = re.compile(r"\b(?:got (?:on ?site|there)|swapped(?: out)?|tightened|lined up|binding|dragging|arrived on[- ]?site|inspected|checked|noticed|found|observed|tested|adjusted|replaced|installed|secured|repaired|recommended?|recommend|was (?:rubbing|obstructing)|(?:would|will|could) not (?:open|close|latch)|wouldn['’]t (?:open|close|latch))\b",re.I)


def _minutes(text):
    words = {"fifteen":15, "twenty":20, "thirty":30, "forty":40, "forty-five":45, "forty five":45}
    return re.sub(r"\b("+"|".join(words)+rf")(?=\s*{MINUTES}\b)", lambda m: str(words[m[0].lower()]), text, flags=re.I)


def return_labor(text):
    text = _minutes(text)
    text = re.sub(r"\b(?:a )?quarter (?:of )?an hour\b", "15 minutes", text, flags=re.I)
    text = re.sub(r"\b(?:a )?half[- ]hour\b", "30 minutes", text, flags=re.I)
    values = []
    numbers = dict(zip("one two three four five six seven eight nine ten eleven twelve".split(),range(1,13)))
    for match in re.finditer(rf"\b{DURATION}\b", text, re.I):
        before, after = text[:match.start()], text[match.end():]
        if (re.search(rf"\b{FUTURE}\s*(?:[:=]\s*)?(?:(?:about|around|roughly|approximately)\s+)?(?:(?:a )?{STAFF}\s+for\s+)?$", before, re.I)
                or re.search(rf"(?:^|[.!?;\n])\s*{STAFF}\s+for\s+$",before,re.I)
                or re.match(r"\s+(?:of (?:field |shop )?labor|for (?:the |a )?(?:return visit|return trip|return|follow[- ]?up|repair|installation))\b", after, re.I)):
            if re.search(r"\b(?:spent|worked|waited|took)\s*$", before,re.I):
                continue
            if (re.search(r"\b(?:do not|don't|never)\s+\w+\s*$", before, re.I)
                    or re.match(r"\s*(?:\+|(?:or|to|plus|through|–|-)\s*"+COUNT+r"\b|(?:per|each)\b)",after,re.I)):
                continue
            value=re.sub(r"^(?:an?|one)\s+(?=hour\b)", "1 ", match[0],flags=re.I)
            value=re.sub(r"\b(?:"+"|".join(numbers)+r")\b",lambda m:str(numbers[m[0].lower()]),value,flags=re.I)
            nearby=re.split(r"[!?;\n]|\.(?!\d)",before)[-1]+" "+re.split(r"[!?;\n]|\.(?!\d)",after)[0]
            if (re.search(rf"\b(?:{DURATION}|or|unless|if|helper|plus|extra|additional|each|per|not|don['’]t|never|actually|instead|yesterday|spent|worked|took)\b|\+", nearby, re.I)
                    or re.match(r"\s+and\s+(?:\d|\w+\s+(?:minutes?|hours?)\b)", after, re.I)
                    or re.search(r"\bto\b|[-–]",value,re.I)):
                continue
            # "Single exit" describes the opening, not the size of a crew.
            crews={m[0].lower() for m in re.finditer(r"\b"+STAFF+r"\b",nearby,re.I)
                   if m[0].lower() != "single" or not nearby[m.end():].strip(" ,-")}
            if len(crews)>1 or re.search(r"\b(?:[3-9]|\d{2,}|three|four|five|six)\s*[- ]?\s*(?:tech|men|guys|people)", nearby, re.I):
                continue
            if len(crews)==1:
                value+=" · "+next(iter(crews))
            if not _stated_labor(value if crews else value+" single tech"):
                continue
            if value not in values:
                values.append(value)
    return values[0] if len(values)==1 else ""


def _stated_labor(raw):
    """Price only one explicit staffing choice and an exact, bounded time."""
    text = _minutes(' '.join(raw.lower().strip(' .').split()))
    text = re.sub(r"^(?:allow|budget) +", "", text)
    staffing = re.fullmatch(rf"(.+?)\s*(?:[·,/-]|for|of|with)?\s*({STAFF})", text)
    if staffing:
        text, staff = staffing.groups()
    else:
        staffing = re.fullmatch(rf"({STAFF})\s*(?:[·,/:\-]|for)?\s+(.+)", text)
        if not staffing:
            return None
        staff, text = staffing.groups()
    crew = staff.startswith(("two", "2", "crew"))
    words = "one two three four five six seven eight nine ten eleven twelve".split()
    text = re.sub(r"\b("+"|".join(words)+r")\b", lambda m: str(words.index(m[0])+1), text)
    text = re.sub(r"^an? (?=hour)", "1 ", text)
    text = re.sub(r"^half an? hour$", "30 minutes", text)
    text = re.sub(r"^(\d+) and a half hours?$", r"\1 hours and a half", text)
    text = re.sub(r"^(\d+) 1/2 hours?$", r"\1 hours and a half", text)
    span = re.fullmatch(rf"(\d{{1,3}}(?:\.\d+)?)\s*{HOURS}(?:\s*(?:and )?(\d{{1,2}})\s*{MINUTES}| (and a half))?", text)
    if span:
        extra = 30 if span[3] else int(span[2] or 0)
        if extra >= 60 or (extra and "." in span[1]):
            return None
        hours = float(span[1]) + extra/60
    elif minute := re.fullmatch(rf"(\d{{1,4}}(?:\.\d+)?)\s*{MINUTES}", text):
        hours = float(minute[1])/60
    else:
        return None
    if 0 < hours <= 24:
        return hours, crew


def proposed_labor(forms, *, suggest_single=False):
    """One plan per opening and visit. Hold conflicts and incomplete reports for review."""
    from app.services.pds_invoice_description import field_note_text
    from app.services.pds_field_visits import service_day
    plans, reports = set(), []
    staffing_assumed = False
    for form in forms:
        raw = str(form.get('time_required') or '').strip()
        if not raw:
            fields = [field_note_text(form), form.get('recommendations'), form.get('additional_recommendations')]
            raw = return_labor('\n'.join(value for value in fields if isinstance(value, str)))
        if not raw:
            continue
        match = _stated_labor(raw)
        # Preserve the manual editor's single-tech suggestion for an exact duration.
        # Automated drafts always require explicit staffing.
        if suggest_single and not match and form.get('time_required'):
            match = _stated_labor(raw+' single tech')
            staffing_assumed |= bool(match)
        reports.append(raw)
        area = str(form.get('door_id') or form.get('doorId') or form.get('opening_id') or form.get('door_location') or form.get('doorLocation') or '').strip().casefold()
        visit = str(form.get('visit_id') or form.get('schedule_visit_id') or '')
        plans.add((match, area, visit, service_day(form)))
    if len(plans)==1:
        parsed = next(iter(plans))[0]
        if parsed:
            hours, crew = parsed
            review = "Single tech suggested. Verify the crew size." if staffing_assumed else ""
            return dict(hours=hours,crew=crew), review
    return None, ' / '.join(dict.fromkeys(reports))[:400]


def visit_notes(text):
    notes=[]
    for clause in re.split(r"(?<=[.!?;])\s+|\n+",text):
        if clause.rstrip().endswith("?"):
            continue
        # A field command and the finding often arrive as a single dictated sentence.
        label=re.search(r'\b(?:completion|recommendation) (?:form|paperwork|report)\b',clause,re.I)
        if label:
            tail=clause[label.end():].strip(' ,:.—-')
            if not VERB.search(tail):
                continue
            clause=tail
        clause=re.split(r'\s*[,;]?\s*\b(?:parts (?:used|required)|time required|labor required|location)\s*:',clause,maxsplit=1,flags=re.I)[0].strip(' ,')
        if VERB.search(clause):
            notes.append(clause)
    return " ".join(notes)
