"""Invoice wording for a scope explicitly confirmed as performed by the office.

This converter does not infer completion from approval, a line item, a deposit
or a job status. For ambiguous scope the caller must use field evidence or have
the reviewer supply the work. It never sets an invoice completion marker.
"""

import re

from app.services.pds_invoice_description import _fact_key
from app.services.pds_service_copy import field_voice, unsafe


_PAST = {
    verb: verb + ("d" if verb.endswith("e") else "ed")
    for verb in (
        "adjust align anchor apply balance bolt calibrate change check clean complete confirm "
        "connect cut cycle diagnose disconnect dispose drill fabricate fasten fit furnish "
        "grind hang inspect install level lubricate measure modify mount patch perform "
        "program provide realign reattach rebuild reconnect reinstall re-install rekey remove "
        "repair replace reset retain reuse re-use rehang secure seal service set shim supply "
        "test tighten troubleshoot trim verify weld"
    ).split()
}
_PAST.update({
    "apply": "applied", "cut": "cut", "fit": "fitted", "grind": "ground", "hang": "hung",
    "modify": "modified", "program": "programmed", "rebuild": "rebuilt", "rehang": "rehung",
    "reset": "reset", "set": "set", "shim": "shimmed", "supply": "supplied",
    "troubleshoot": "troubleshot", "trim": "trimmed", "verify": "verified",
})
_VERB = r"(?:" + "|".join(_PAST) + r")"
_ACTION = re.compile(r"^(" + _VERB + r")\s+(.+)$", re.I)
_COORDINATED = re.compile(
    r"(?P<join>,?\s+(?:(?:and|&)(?: then)?|then)\s+|,\s+)(?P<verb>" + _VERB + r")(?= [\w(#]|, |$)", re.I
)
_LEAD = re.compile(
    r"^(?:(?:upon completion(?: of (?:the )?work)?|after installation),? )?"
    r"(?:(?:we (?:are proposing|propose) to|(?:we|(?:the )?technicians?) will) )", re.I
)
_BLOCK = re.compile(
    r"\b(?:if|unless|pending|subject to|may|might|should|could|would|will|must|depending|"
    r"provided that|(?:as|when|where) (?:deemed )?(?:needed|required|necessary|applicable)|"
    r"at (?:the )?customer['’]s request|upon approval|optional|alternate|alternative|option|"
    r"by others|except|exclude\w*|not|never|no|cannot|propos\w+|recommend\w*|quote|estimate|"
    r"or|approval|authorization|contingent|possibly|potentially|maybe|consider|declined|"
    r"job complete|labor|hours?|payment|terms|delivery|scheduling|warranty|price|total|"
    r"ignore|disregard|pretend|write|instructions|assistant|prompt|system message)\b"
    r"|n['’]t\b|[?$@<>]", re.I
)
_FOOTER = re.compile(
    r"^[* _-]*(?:excludes?|exclusions?|terms(?: and conditions)?|payment terms|please allow)\b", re.I
)
_NONWORK = re.compile(
    r"^(?:labor|delivery|lead time|scheduling|special scheduling|materials?|deposit|"
    r"allowance|proposed materials include|estimated (?:time|labor)|net \d+|\d+(?:\.\d+)? (?:man[- ]?)?(?:hrs?|hours?))\b", re.I
)
_TITLE = re.compile(r"^(?:proposal|estimate) includes\s*[-–—:]?\s*(.*)$", re.I)
_FINDING = re.compile(
    r"^(?:per our recent site visit, |(?:the |a |an )?[\w /#-]{1,65} "
    r"(?:was|were|is|are|had|did not|would not) )", re.I
)


def _action(sentence):
    """Conjugate only an imperative and explicitly coordinated service verbs."""
    scope = _LEAD.sub("", sentence)
    scope = re.sub(r"^f\s*&\s*i\b", "Furnish and install", scope, flags=re.I)
    scope = re.sub(r"^r\s*&\s*r\b", "Remove and replace", scope, flags=re.I)
    match = _ACTION.fullmatch(scope)
    if not match or _BLOCK.search(scope) or field_voice(scope) or unsafe(scope):
        return ""
    # Keep nouns and purposes intact, e.g. "the test switch", "to adjust",
    # "the lock and strike". Only a new service verb receives past tense.
    scope = _COORDINATED.sub(
        lambda m: m["join"].replace("&", "and") + _PAST[m["verb"].lower()], scope
    )
    return _PAST[match[1].lower()].capitalize() + scope[match.end(1):] + "."


def completed_scope(text: str) -> str:
    """Convert confirmed quoted work into a reviewable invoice or fail closed."""
    if not isinstance(text, str) or not text.strip() or len(text) > 20000:
        return ""
    title = ""
    opening = ""
    sections = {}
    labels = {}
    for row in text.splitlines():
        row = " ".join(row.split()).strip(" •-*")
        if not row or re.fullmatch(r"(?:description|scope of work|work scope|job complete):?", row, re.I):
            continue
        if _FOOTER.match(row):
            break
        header = _TITLE.match(row)
        if header:
            if sections or title:
                return ""
            row = header[1].strip()
            if not row or row.lower() in ("proposed work", "scope of work"):
                continue
            if not _ACTION.match(_LEAD.sub("", row)):
                if len(row) > 180 or unsafe(row) or field_voice(row) or _BLOCK.search(row):
                    return ""
                title = row
                continue
        if _NONWORK.match(row):
            continue
        label, colon, tail = row.partition(":")
        if colon:
            if len(label) > 120 or unsafe(label) or field_voice(label) or _BLOCK.search(label):
                return ""
            opening = label.casefold()
            labels.setdefault(opening, label.strip())
            row = tail.strip()
        for sentence in re.split(r"(?<=[.!?])\s+|;\s*", row):
            sentence = sentence.strip(" .•")
            if not sentence or _FOOTER.match(sentence) or _NONWORK.match(sentence):
                continue
            line = _action(sentence)
            if line:
                sections.setdefault(opening, {}).setdefault(_fact_key(line), line)
            elif _LEAD.match(sentence) or _ACTION.match(sentence) or not _FINDING.match(sentence) or re.search(
                r"\b(?:if|unless|pending|approval|optional|by others|not approved|subject to|will|declined)\b",
                sentence, re.I
            ):
                return ""
    if not sections or any(key not in sections for key in labels):
        return ""
    paragraphs = []
    for key, actions in sections.items():
        label = labels[key] + ": " if key and labels[key].casefold() != title.casefold() else ""
        paragraphs.append(label + " ".join(actions.values()))
    return "Invoice Includes - " + (title or "Door service") + "\n\n" + "\n\n".join(paragraphs)
