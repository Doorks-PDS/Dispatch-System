"""Recognize a dispatcher's explicit scheduling instruction outside quoted mail."""
import re

from app.services import moses_schedule_lookup as schedule
from app.services.moses_visit_moves import NAMED_DATE, normalize_move_text, parse_day

MAIL = re.compile(r"^\s*(?:>|(?:from|sent|subject|to|date):|[-_ ]*(?:original message|forwarded message)|on .+ wrote:)", re.I | re.M)
SUBJECT = r"(?:it|(?:this|that|the|our|a|my)\s+(?:job|visit|dispatch|ticket|appointment))"
COMMAND = re.compile(
    r"(?:^|[.!,;\n]\s*|\band\s+)(?:(?:then|please|moses|can you|could you|we will|we['’]ll|let['’]s)\s+)*"
    r"(?:(?:schedule|book)\s+(?:" + SUBJECT + r"\s+)?(?:(?:on|for)\s+)?"
    r"|put\s+" + SUBJECT + r"\s+on\s+(?:(?:the\s+)?calendar\s+(?:on|for)\s+)?"
    r"|(?:set|change)\s+(?:the\s+)?(?:visit|calendar|dispatch|scheduling) date\s+to\s+"
    r"|(?:create|open|make|start)\s+(?:(?:a|the|new)\s+)*(?:job|dispatch|ticket|sales lead)\s+(?:for|on)\s+)"
    r"(?P<day>" + schedule.DAY.pattern + "|" + NAMED_DATE.pattern + ")", re.I)
UNCERTAIN = re.compile(r"^\s*(?:[, ]+\s*)?(?:or|if|unless|maybe|instead of|depending|only if)\b", re.I)


def explicit_visit_date(instruction):
    text = normalize_move_text(MAIL.split(instruction or "", maxsplit=1)[0])
    days = set()
    for match in COMMAND.finditer(text):
        tail = text[match.end():]
        if UNCERTAIN.match(tail):
            return ""
        # A second date alongside the first must agree (e.g. Thursday, December 10).
        qualifier = re.match(r"^,?\s+(" + schedule.DAY.pattern + "|" + NAMED_DATE.pattern + ")", tail, re.I)
        value = match["day"] + (" " + qualifier[1] if qualifier else "")
        days.add(parse_day(value, "destination"))
    return days.pop() if len(days) == 1 else ""
