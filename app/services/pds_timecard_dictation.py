"""Translate spoken times into proposed, editable time card fields."""
import re
from app.services.pds_conversation_tasks import language_fields

CLOCK = r"(?:noon|midnight|(?:1[0-2]|0?[1-9])(?::[0-5]\d)?\s*[ap]\.?\s*m\.?|(?:[01]\d|2[0-3]):[0-5]\d)"
FIELDS = {"start","end","lunch_start","lunch_end"}


def clock(value):
    value = re.sub(r"[.\s]", "", value.lower())
    if value in {"noon","midnight"}:
        return "12:00" if value=="noon" else "00:00"
    if value.endswith(("am","pm")):
        hour, _, minute = value[:-2].partition(":")
        return f"{int(hour)%12+(12 if value.endswith('pm') else 0):02}:{int(minute or 0):02}"
    return value


def propose(transcript):
    text = transcript.lower().replace("’","'")
    patterns = {
        "start":r"(?:started|start(?: time)?|clocked in|punched in|work(?:ed)? from|shift from)\s*(?:was |at |is )?",
        "end":r"(?:finished|ended|end(?: time)?|clocked out|punched out|off work|got off)\s*(?:was |at |is )?",
        "lunch_start":r"(?:lunch|break)\s*(?:(?:started|from|at|was|at)\s+)*",
        "lunch_end":r"(?:back from lunch|lunch ended|lunch end|returned)\s*(?:at |was )?"
    }
    out={}
    for key,prefix in patterns.items():
        match=re.search(r"\b"+prefix+"("+CLOCK+r")(?!\w)",text)
        if match: out[key]=clock(match[1])
    for key,prefix in (("lunch_end",patterns["lunch_start"]),("end",patterns["start"])):
        match=re.search(prefix+CLOCK+r"\s*(?:to|until|through|-)\s*("+CLOCK+r")(?!\w)",text)
        if match: out[key]=clock(match[1])
    if len(out)<4:
        fields=language_fields("Identify only explicit unambiguous clock times for a time card. Return JSON keyed start, end, lunch_start, lunch_end. Each value must be the exact time substring from the transcript including AM/PM, a 24-hour time, noon or midnight. Omit unknown or ambiguous times. Never supply a missing AM/PM.",transcript)
        for key,value in fields.items():
            if key in FIELDS and key not in out and isinstance(value,str) and value.lower() in text and re.fullmatch(CLOCK,value,re.I):
                out[key]=clock(value)
    if "lunch_start" in out or "lunch_end" in out:
        out["lunch_taken"]="yes"
    elif re.search(r"\b(?:no lunch|skipped (?:my )?lunch)\b",text):
        out["lunch_taken"]="no"
    return out
