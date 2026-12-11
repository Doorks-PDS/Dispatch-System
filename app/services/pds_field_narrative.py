"""Extract explicitly stated field observations and proposed labor from a technician's message."""
import re


COUNT = r"(?:\d+(?:\.\d+)?|an?|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)"
DURATION = rf"(?:half an? hour|{COUNT}(?:\s*(?:to|[-–])\s*{COUNT})?\s*(?:hours?|hrs?|minutes?|mins?)(?: and a half)?)"
FUTURE = r"(?:allow|allot|budget|quote|estimate|plan (?:on|for)|set aside|(?:will|would|should) take|time (?:needed|required)|labor(?: time)?)"
VERB = re.compile(r"\b(?:arrived on[- ]?site|inspected|checked|noticed|found|observed|tested|adjusted|replaced|installed|secured|repaired|recommended?|recommend|was (?:rubbing|obstructing)|(?:would|will|could) not (?:open|close|latch)|wouldn['’]t (?:open|close|latch))\b",re.I)


def return_labor(text):
    values = []
    numbers = dict(zip("one two three four five six seven eight nine ten eleven twelve".split(),range(1,13)))
    for match in re.finditer(rf"\b{DURATION}\b", text, re.I):
        before, after = text[:match.start()], text[match.end():]
        if (re.search(rf"\b{FUTURE}\s*(?:[:=]\s*)?(?:(?:about|around|roughly|approximately)\s+)?$", before, re.I)
                or re.match(r"\s+(?:of (?:field |shop )?labor|for (?:the |a )?(?:return visit|return trip|repair|installation))\b", after, re.I)):
            if re.search(r"\b(?:spent|worked|waited|took)\s*$", before,re.I):
                continue
            value=re.sub(r"^(?:an?|one)\s+(?=hour\b)", "1 ", match[0],flags=re.I)
            value=re.sub(r"\b(?:"+"|".join(numbers)+r")\b",lambda m:str(numbers[m[0].lower()]),value,flags=re.I)
            nearby=re.split(r"[.!?;\n]",before)[-1]+" "+re.split(r"[.!?;\n]",after)[0]
            crews=set(re.findall(r"\b(?:one|two|[12]|single)\s+(?:tech(?:nician)?s?|men|guys?)\b|\bcrew\b",nearby,re.I))
            if len(crews)==1:
                value+=" · "+crews.pop()
            if value not in values:
                values.append(value)
    return values[0] if len(values)==1 else ""


def visit_notes(text):
    clauses = re.split(r"(?<=[.!?;])\s+|\n+", text)
    return " ".join(s.strip() for s in clauses if VERB.search(s) and not s.rstrip().endswith("?")
                    and not re.search(r"\b(?:completion|recommendation) (?:form|paperwork)\b",s,re.I))
