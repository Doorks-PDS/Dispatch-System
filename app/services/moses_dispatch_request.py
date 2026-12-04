"""Read the distinct crew, customer and desired stop in a dispatch instruction."""
import re
from difflib import SequenceMatcher

from app.services import moses_schedule_lookup as calendar
from app.services.pds_visit_slot import ORDINALS


COMMAND = re.compile(
    r"^(?:hey[, ]+)?(?:moses[, ]+)?(?:please\s+)?"
    r"(?:(?:can|could|would) (?:you|we) |(?:i (?:want|need) you to|let's) )?"
    r"(?:please\s+)?(?:schedule|assign|put)\s+", re.I)
JOB = re.compile(r"\b(?:job|visit|ticket)\b", re.I)
STOP_NUMBERS = {key: i for i, (word, short) in enumerate(zip(ORDINALS, (
    "1st", "2nd", "3rd", "4th", "5th", "6th", "7th", "8th", "9th", "10th")), 1) for key in (word.lower(), short)}
STOP = re.compile(r"\b(" + "|".join(STOP_NUMBERS) + r")\s+(?:job|stop)\b", re.I)
CREW_PREFIX = re.compile(r"^(?:the\s+)?(?:technicians?|techs?|crew)\s+", re.I)


def is_assignment(message):
    match = COMMAND.match(message)
    if not match:
        return False
    body = message[match.end():]
    instruction = NOTE_START.search(body)
    if instruction and instruction.start() > 0:
        body = body[:instruction.start()]
    if re.match(r"(?:for|of|on|overview|reminders?)\b", body, re.I):
        return False
    if re.search(r"\b(?:if|unless|instead of|do not|don't|not|notify|email|remind|send)\b", body, re.I):
        return False
    return bool(JOB.search(body) or calendar.NUMBER.search(body)
                or CREW_PREFIX.match(body) or STOP.search(body))


def split_fields(message):
    """Remove date/stop modifiers before splitting the two supported word orders."""
    body = COMMAND.sub("", message, count=1).strip()
    body = re.sub(r"\b(?:that['’]s|that is|which is)\s+on\s+", " ", body, flags=re.I)
    body = re.sub(r"\bjob\s+(?:number\s+)?(one|two|three)\b",lambda m:dict(one="first job",two="second job",three="third job")[m[1].lower()],body,flags=re.I)
    body = re.sub(r"\s+here[.?!]*$", "",body,flags=re.I)
    body = re.sub(r"\b(?:this upcoming|upcoming)\s+", "",body,flags=re.I)
    body = re.sub(r"(?:" + calendar.DAY.pattern + r")['’]s(?: date)?\b", " ", body, flags=re.I)
    body = re.sub(r"\b(?:(?:for|on)\s+)?(?:" + calendar.DAY.pattern + r")\b",
                  " ", body, flags=re.I)
    body = re.sub(r"\s*(?:and make (?:it|this) |as )?(?:(?:the|their|his|her) )?"
                  + STOP.pattern + r"(?: of the day)?", " ", body, flags=re.I)
    body = re.sub(r"['’]s\b|\b(?:that['’]s|thats)\s+(?:on\s+)?date\b", "",body,flags=re.I)
    body = re.sub(r"\bfor\s+for\b", "for",body,flags=re.I)
    body = " ".join(body.strip(" ,;.!?").split())
    body=re.sub(r"[.!?]\s*(?:on\s+)?date\s*$","",body,flags=re.I)
    # Named ticket numbers remain available to the caller as exact visit selectors.
    source = re.split(r"[.!?]\s+(?=(?:please )?(?:schedule|assign|put) )", body, flags=re.I)[-1]
    source = COMMAND.sub("", source).strip()
    if JOB.search(source):
        source = re.sub(r"(?<![\w-])#?(?:\d{4}-\d{1,5}|\d{6})(?![\w-])", "", source)
    job = JOB.search(source)
    if not job and calendar.NUMBER.search(source):
        job = calendar.NUMBER.search(source)
    if not job:
        before = re.split(r"\s+(?:for|on|to)\s+", source, maxsplit=1, flags=re.I)
        fragments=re.split(r"\s*,\s*|\s+for\s+",source,maxsplit=1,flags=re.I)
        site=fragments[1].strip(" ,;.?!") if len(fragments)>1 else ""
        site=re.sub(r"^(?:the|for)\s+", "",site,flags=re.I)
        return site, CREW_PREFIX.sub("", fragments[0]).strip(" ,;.!?")
    left, right = source[:job.start()].strip(" ,"), source[job.end():].strip(" ,;.?!")
    link = re.search(r"\s+(?:for|on|to|at)\s+", left + " ", re.I)
    if link:
        crew, site = left[:link.start()], left[link.end():]
        if not site:
            location = re.match(r"^(?:at|for)\s+(.+)$", right, re.I)
            if location:
                site = location[1]
    else:
        site, crew = left, re.sub(r"^(?:for|with|to)\s+", "", right, flags=re.I)
        if not site and not calendar.NUMBER.search(message) and re.match(r"^(?:at|for)\s+", right, re.I):
            parts = re.split(r"\s+with\s+", re.sub(r"^(?:at|for)\s+", "", right, flags=re.I), maxsplit=1, flags=re.I)
            site, crew = parts[0], (parts[1] if len(parts) > 1 else "")
    site = re.sub(r"^(?:the|that|this)\b\s*", "", site, flags=re.I).strip()
    crew = re.split(r"[,;]\s*(?:their|his|her|our)\b|\band make (?:it|this)\b", crew, maxsplit=1, flags=re.I)[0]
    return site, CREW_PREFIX.sub("", crew.strip(" ,;.!?")).strip()


def site_candidates(rows, site):
    def words(value):
        return [("co" if w=="company" else w) for w in re.findall(r"[^\W_]+", value.casefold()) if w not in {"the", "and"}]

    query = words(site)
    if not query:
        return []
    exact, close = [], []
    for row in rows:
        for label in (row["customer"], row["address"]):
            tokens = words(label)
            for offset in range(len(tokens) - len(query) + 1):
                pairs = list(zip(query, tokens[offset:]))
                different = [(a, b) for a, b in pairs if a != b]
                if not different:
                    exact.append(row)
                elif len(query) == 1 and len(query[0]) >= 5 and query[0].isalpha() and {query[0],pairs[0][1]} == {query[0].rstrip("s"),query[0].rstrip("s")+"s"}:
                    close.append(row)
                elif len(different) == 1 and any(a == b and len(a) >= 4 for a, b in pairs):
                    a, b = different[0]
                    if min(len(a), len(b)) >= 5 and a[:3] == b[:3] and SequenceMatcher(None, a, b).ratio() >= .68:
                        close.append(row)
    matches = exact or close
    return [r for r in rows if r in matches]


# Distinguish explicit reminder instructions from the employee and site selectors.
NAME = r"[^\W\d_][\w’'-]*(?: [^\W\d_][\w’'-]*){0,2}"
NOTE_COMMAND = re.compile(r"^(?:please )?(?:add|set|save|update) (?:a |the )?(?:crew note|technician instructions|dispatch notes?) "
                          r"(?:on|for|to) (?P<target>.+?)\s*:\s*(?P<note>.+)$", re.I)
NOTE_START = re.compile(
    r"(?:^|[.;,]\s*|\s+and\s+)(?:"
    r"(?P<label>crew note|whole crew|both techs|crew|everyone|" + NAME + r")\s*:\s*|"
    r"(?P<subject>" + NAME + r")\s+(?:should|needs? to)\s+|"
    r"(?:have|ask) (?P<name>" + NAME + r") (?:to )?(?=(?:go|meet|pick|stop|collect|bring|load|head|start|drive)\b))", re.I)


def split_instructions(text):
    matches = list(NOTE_START.finditer(text))
    if not matches:
        return text, []
    notes = []
    for index, match in enumerate(matches):
        end = matches[index+1].start() if index+1 < len(matches) else len(text)
        who = match["label"] or match["subject"] or match["name"]
        if who.casefold() in {"crew note", "whole crew", "both techs", "crew", "everyone", "they", "both"}:
            who = ""
        notes.append((who, text[match.end():end].strip(" ;")))
    return text[:matches[0].start()].strip(" ,;."), notes
