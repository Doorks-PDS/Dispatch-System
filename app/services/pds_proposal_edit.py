"""Build a proposed repair from observations, recommendations and required parts.

Read the original reports once per opening. Completed work, internal logistics,
labor estimates and pricing stay out of the customer-facing scope. None of the
functions below changes the source form, material prices or labor entries.
"""

import re

from app.services.pds_invoice_description import _deidentify, _fact_key, _names, field_note_text
from app.services.pds_invoice_wording import proposal_language
from app.services.pds_proposal_review import field_tool, specific_action, visit_finding
from app.services.pds_quote_followup import has_scope
from app.services.pds_scope_evidence import discouraged
from app.services.pds_service_copy import field_voice

_PRIVATE = re.compile(
    r"[$@<>]|https?://|\b(?:pin(?= (?:is|code|#|\d)|[:#])|access code|gate code|alarm code|lockbox|keypad code|password|"
    r"call back|contact number|tech(?:nician)? name|labor(?: rate)?|man[- ]?hours?|time (?:in|out|required)|"
    r"office (?:use|notes?)|internal|margin|mark[- ]?up|profit|pricing|cost|charges?|invoice|hours?|lunch|do not send|do not show|bill (?:them|the customer)|"
    r"see (?:my |the )?(?:notes?|photos?|pics?|attachments?)|ignore (?:previous|all|prior)|"
    r"(?:email|text|call) (?:the |me|us)|(?:text|call|email)\s+[A-Z]+|check(?:ed)? (?:in|out) with)\b|"
    r"\b(?:\d{3}[-. )]+)?\d{3}[-. ]+\d{4}\b|\b\d{2,5} (?:[a-z]+ ){1,3}(?:St|Ave|Rd|Blvd|Street|Road|Lane|Ln|Avenue)\b|"
    r"\b(?:\d+(?:\.\d+)?|one|two|three|four)\s*(?:techs?|men|hrs?|hours?|minutes?)\b",
    re.I,
)
_PAST = re.compile(
    r"^(?:(?:i|we|they|he|she|technicians?)\s+)?(?:already |also )?"
    r"(?:installed|adjusted|removed|replaced|tightened|lubricated|checked|completed|reset|fixed|"
    r"tested|aligned|cleaned|repaired|serviced|met|spoke|went|waited|collected|obtained|called|"
    r"arrived|inspected|walked|talked|took|put|got|did|worked)\b",
    re.I,
)
_UNCLEAR = re.compile(
    r"\b(?:unsure|maybe|possibly|probably|guess|not sure|think(?:ing)?|suspect|tbd|idk|unknown|unclear|"
    r"verify (?:size|model|qty)|don['’]?t know|might need|may need|could be|"
    r"fix (?:this|it|stuff)|figure (?:it|this) out)\b|[?]{2,}",
    re.I,
)
_CUE = re.compile(
    r"\b(?:(?:i|we) )?(?:(?:would )?recommend(?:ed|ation(?:s)?)?\b[: ]*|quote (?:for |to )?|"
    r"(?:propose|proposal) to |(?:we |i )?(?:will|need to|should) (?!not |never |be )|(?:customer|client) (?:requests?|asked us to) )",
    re.I,
)
_ACTION = re.compile(
    r"^(?:furnish|supply|provide|replace|install|remove|repair|adjust|realign|align|inspect|test|"
    r"secure|return|reuse|re-use|retain|reinstall|re-install|use|leave|service|check|troubleshoot|"
    r"diagnose|monitor|lubricate|perform|rebuild|retrofit|fabricate|weld|reinforce|cut|modify|"
    r"seal|clean|tighten|rekey|recalibrate|reset|measure|order|add|fit|apply)\b",
    re.I,
)
_HARDWARE = re.compile(
    r"\b(?:door|gate|closer|pivot|hinge|sweep|seal|threshold|operator|sensor|guide|roller|"
    r"latch|strike|frame|exit device|panic bar|lockset|lock|relay|motor|arm|track|controller|"
    r"spring|pin|mohair|weatherstrip(?:ping)?|gasket|lever|handle|cable|glass|rail|hardware)s?\b",
    re.I,
)
_CONDITION = re.compile(
    r"\b(?:if|unless|until|only|after|before|subject to|as (?:needed|required|necessary)|depending|pending|"
    r"(?:customer|owner)[- ](?:supplied|furnished|provided)|by others|not included|exclude[ds]?|"
    r"requires? access|provided that)\b",
    re.I,
)
_FINDING = re.compile(
    r"\b(?:rubs?|leaks?|binds?|drags?|sticks?|jammed|stuck|loose|off track|out of alignment|"
    r"worn out|stripped|torn|missing|frayed|sagging|warped|rusted|corroded|busted|shot|"
    r"will not (?:close|latch|open|lock)|won['’]?t (?:close|latch|open|lock)|"
    r"(?:not|isn['’]?t) (?:closing|latching|locking|working|opening)|slamm?ing|slams?)\b",
    re.I,
)
_MATERIAL = re.compile(
    r"^(?:(?P<qty>\(?\d{1,2}\s*[x×]?\)?|one|two|three|four|five|six|an?|the)\s+)?"
    r"(?P<label>.+)$",
    re.I,
)
_STOCK = re.compile(
    r"^(replace|install|furnish and install|supply and install|provide and install) (.+)$", re.I
)
_COUNT = {word: str(i) for i, word in enumerate("one two three four five six".split(), 1)}
_COUNT.update(a="1", an="1", the="")


def _warn(review, title, reason):
    message = f"{title or 'Selected opening'} — {reason}."
    if message not in review:
        review.append(message)


def _phrases(raw, names):
    if not isinstance(raw, str):
        return
    for row in re.split(r"(?<=[.!?])\s+|[;\n]+", raw):
        row = re.sub(
            r"^[•*\-\s]*(?:tech notes|findings|recommendations?|work required|parts required):\s*",
            "",
            row,
            flags=re.I,
        )
        row = re.sub(
            r"\b(?:rec(?:om)?m?end(?:ed)?|rec(?:md)?[.:]?|recomend(?:ed)?)\s+", "recommend ", row, flags=re.I
        )
        row = re.sub(r"\bf\s*(?:&|/)\s*i\b", "furnish and install", row, flags=re.I)
        row = re.sub(r"\b(furnish|supply|provide) & install\b", r"\1 and install", row, flags=re.I)
        row = re.sub(
            r"^(?:(?:when|once) (?:we|i) (?:arrived|got (?:there|on ?site)),? |"
            r"(?:we |i )?(?:checked|inspected) the (?:door|opening) and )"
            r"(?=(?:(?:we|i) )?(?:found|noticed|observed) )", "", row.strip(), flags=re.I,
        )
        row = re.sub(r"\b(?:repl|rpl|r&r)\b\.?", "replace", row, flags=re.I)
        row = re.sub(
            r"\b(overhead[- ]concealed|door|surface[- ]mounted) clos(?:et|ure)\b",
            r"\1 closer",
            row,
            flags=re.I,
        )
        row = re.sub(
            r"\b(?:basically|pretty much|went ahead and|go ahead and|really|obviously)\s+",
            "",
            row,
            flags=re.I,
        )
        # Keep "if adjustment fails, we recommend ..." together. A split
        # here would incorrectly turn a conditional request into firm work.
        parts = [row] if _CONDITION.search(row.partition(",")[0]) else re.split(
            r",\s+(?=(?:office|call|email|text|labor|price|\$|\d+ (?:tech|hr|hour)|"
            r"(?:(?:i|we) )?(?:recommend|found|observed|noticed))\b)",
            row,
            flags=re.I,
        )
        for part in parts:
            part = part.strip(" •*\t-.")
            if not part or not has_scope(part):
                continue
            if re.match(r"^(?:arrived|checked in|met with|spoke (?:to|with)|got on ?site)\b", part, re.I):
                action = re.search(
                    r"\b(?:found|observed|noticed|recommend(?:ed)?|replace|install|repair|adjust|furnish)\b",
                    part,
                    re.I,
                )
                if not action or re.search(
                    r"\b(?:not|if|never|won't|unless|pending|declined)\b", part[: action.start()], re.I
                ):
                    continue
                part = part[action.start() :]
            if _PRIVATE.search(part) or field_tool(part):
                continue
            part = _deidentify(part, names)
            if part:
                yield part


_SUBJECT = (
    r"(?:[a-z0-9./-]+ ){0,5}(?:door|closer|hinge|sweep|track|seal|threshold|latch|"
    r"pivot|lock|roller|operator|sensor|arm|frame|controller|strike|exit device|mohair|pin)"
)
_FAULT = (
    r"rubbing|leaking|binding|dragging|broken|damaged|bent|worn|loose|cracked|failed|sticking|"
    r"slamming|torn|missing|corroded|rusted|misaligned|inoperative|jammed|stuck|warped|shot|busted"
)

_PASSIVE_REPAIR = re.compile(
    r"^(?:the )?(.{1,110}?) (?:(?:will )?needs? (?:to be )?|should be |requires? )"
    r"(?:(?P<replace>replace(?:d|ment)?|replacing)|(?P<adjust>adjust(?:ed|ment|ing)?)|"
    r"(?P<repair>repair(?:ed|ing)?)|(?P<install>installation|installed))$",
    re.I,
)


def _repair_request(sentence):
    """Keep the stated fault separate from a passive repair request on the same part."""
    match = _PASSIVE_REPAIR.fullmatch(sentence)
    if not match or _CONDITION.search(sentence):
        return None
    # Restrict the subject to actual hardware. Never turn a sentence such as
    # "the customer said it might not need repair" into an instruction.
    subject = re.sub(r"^(?:found|noticed|observed) (?:that )?(?:the )?", "", match[1], flags=re.I)
    fault = re.search(
        rf"(?: (?:is|was|has|are|were|have))? ((?:{_FAULT})(?: oil| out)?|"
        r"(?:will not|does not|won['’]?t|doesn['’]?t) (?:close|open|lock|latch))(?:,? and|,| so)?(?: it)?$",
        subject, re.I,
    )
    if fault:
        subject = subject[:fault.start()]
    if (_ACTION.match(subject) and not _HARDWARE.fullmatch(subject)) or _PAST.match(subject) or not re.fullmatch(r"[\w \-()./×]+", subject):
        return None
    if not any(m.end() == len(subject) for m in _HARDWARE.finditer(subject)) or re.search(
        r"\b(?:not|no|never|or|but|was|were|is|are|may|might|said|believe|thinks?|they|customer|"
        r"has|have|seems?|looks?|appears?|told|found|did|replaced|installed)\b|n['’]t\b", subject, re.I
    ):
        return None
    if subject[:1].isupper() and subject[1:2].islower():
        subject = subject[:1].lower() + subject[1:]
    verb = match.lastgroup.capitalize()
    article = "" if re.match(r"^(?:\(?\d+[x×]?\)?|one|two|three|four|five|six|both|a|an) ", subject, re.I) else "the "
    finding = ""
    if fault:
        plural = " and " in subject or (subject.endswith("s") and not subject.endswith("ss"))
        copula = "" if re.match(r"^(?:will|won|does)", fault[1], re.I) else ("were " if plural else "was ")
        finding = _observation(f"{article}{subject} {copula}{fault[1]}")
    return finding, f"{verb} {article}{subject}"


def _observation(text):
    """Render only a specific hardware fault, never an implied diagnosis."""
    text = re.sub(r"\b(was|were|is|are) (?:found|observed) to be ", r"\1 ", text, flags=re.I)
    text = re.sub(
        r"^(?:upon inspection,? )?(?:found|noticed|observed|determined) (?:that )?", "", text, flags=re.I
    )
    if not text or len(text) > 240 or _PAST.search(text) or _UNCLEAR.search(text) or _ACTION.search(text):
        return ""
    if re.search(
        r"\b(?:i|we|my|me|email|phone|called|said|arrived|spoke|met|manager|waited|told|checked in|"
        r"not found|ordered|previously|already|replaced|installed|fixed|resolved|repaired|adjusted|"
        r"recommended|requires?|needs?|not leaking|not broken|no longer|if|unless)\b",
        text,
        re.I,
    ):
        return ""
    finding, _ = visit_finding(text)
    if finding and not _HARDWARE.search(finding):
        return ""
    if not finding and _FINDING.search(text) and _HARDWARE.search(text):
        finding = text
    if not finding:
        return ""
    finding = re.sub(r"\b(?:busted|shot)\b", "damaged", finding, flags=re.I)
    finding = re.sub(r"\b(?:will not|won['’]?t|does not|doesn['’]?t) (?=close|latch|lock|open)", "would not ", finding, flags=re.I)
    finding = re.sub(
        r"\b(?:(?:is|was) )?not (closing|opening|latching|locking)\b",
        lambda m: (
            "would not "
            + dict(closing="close", opening="open", latching="latch", locking="lock")[m[1].lower()]
        ),
        finding,
        flags=re.I,
    )
    finding = re.sub(r"\bis\b", "was", finding, flags=re.I)
    finding = re.sub(r"\bare\b", "were", finding, flags=re.I)
    finding = re.sub(
        r"\b(leaks|rubs|drags|binds|slams|sticks)\b",
        lambda m: (
            "was "
            + dict(
                leaks="leaking",
                rubs="rubbing",
                drags="dragging",
                binds="binding",
                slams="slamming",
                sticks="sticking",
            )[m[1].lower()]
        ),
        finding,
        flags=re.I,
    )
    finding = finding.rstrip(" .")
    adjective = re.fullmatch(rf"(?:a |an |the )?({_FAULT}) ({_SUBJECT})", finding, re.I)
    trailing = re.match(rf"^(?:the )?({_SUBJECT}) ({_FAULT})\b", finding, re.I)
    plural = re.fullmatch(rf"(both|two|three|four|\d+x?) ([\w -]+s) ({_FAULT}(?: out)?)", finding, re.I)
    if plural:
        finding = f"{plural[1]} {plural[2]} were {plural[3]}"
    elif adjective:
        finding = f"The {adjective[2]} was {adjective[1].lower()}"
    elif trailing:
        part = trailing[1]
        if part[:1].isupper() and part[1:2].islower():
            part = part[:1].lower() + part[1:]
        finding = f"The {part} was {trailing[2].lower()}" + finding[trailing.end() :]
    finding = re.sub(r"\bleaking bad(?:ly)?\b", "leaking", finding, flags=re.I)
    if _HARDWARE.match(finding) and not re.match(r"^hardware\b", finding, re.I):
        finding = "The " + finding[:1].lower() + finding[1:]
    return finding[:1].upper() + finding[1:].rstrip(" ,.-") + "."


def _split(sentence):
    """A finding and a recommendation can share a sentence or adjacent fields."""
    if sentence.lower().startswith("please ") and _ACTION.match(sentence[7:]):
        sentence = sentence[7:]
    if _CONDITION.match(sentence) or discouraged(sentence):
        return "", sentence
    repair = _repair_request(sentence)
    if repair:
        return repair
    # A comma can separate a fault from an explicit instruction. Require
    # a real finding first so a qualifier cannot be detached from a repair.
    before, comma, after = sentence.partition(",")
    if comma and not _CONDITION.search(before) and _ACTION.match(after.strip()):
        finding = _observation(before)
        if finding:
            return finding, after.strip()
    cue = _CUE.search(sentence)
    if cue:
        before = sentence[: cue.start()].rstrip(" -,")
        before = re.sub(r"\s+(?:and|so|then)$", "", before, flags=re.I)
        if _CONDITION.search(before) or re.search(
            r"\b(?:may|might|never|not|didn['’]?t|unsure|maybe|not sure)$", before, re.I
        ):
            return "", sentence
        return _observation(before), sentence[cue.start() :]
    finding = _observation(sentence)
    return finding, "" if finding else sentence


def proposal_findings(form):
    """Evidence safe to carry from field notes to a recommendation-only Moses draft."""
    names = _names({"completion_forms": [form]})
    seen = {}
    for clause in _phrases(field_note_text(form), names):
        finding, _ = _split(clause)
        if finding:
            seen.setdefault(_fact_key(finding), finding)
    return " ".join(list(seen.values())[:2])


def _action(text, prior):
    text = proposal_language(text.strip(" ."))
    text = re.sub(r"^(?:(?:the )?(?:customer|client) (?:asked us to|requests?) |please )", "", text, flags=re.I)
    text = re.sub(r"^test & adjust ", "Test and adjust ", text, flags=re.I)
    text = re.sub(r"^(?:we |i )?(?:will |would |should )?need (?:to )?", "", text, flags=re.I)
    if prior and re.fullmatch(r"(?:recommend )?(?:replacement|(?:a )?new one)", text, re.I):
        text = "Replace it"

    if prior:
        text = specific_action(text, prior)
        # "The sweep was rubbing the threshold" has one subject and
        # a surface it contacts, not two alternative failed components.
        subject = re.match(
            r"^(?:the )?((?:bottom |brush |door )?sweep) was (?:rubbing|dragging)\b", prior, re.I
        )
        if subject:
            text = re.sub(
                r"\b(replac(?:e|ing)|adjust(?:ing)?) it\b",
                lambda m: m[1] + " the " + subject[1].lower(),
                text,
                flags=re.I,
            )
    text = re.sub(
        r"^(?:(?:we|i) )?(?:would )?(?:recommend(?:ed)?|quote|need|needs)[: ]+(?:that we |we |to |for )?",
        "",
        text,
        flags=re.I,
    )
    text = re.sub(r"^(?:(?:need|should|will) (?:to )?)+", "", text, flags=re.I)
    text = re.sub(r"\band (?:we|i) (?:will (?:need to )?|need to )(?=replace|repair|adjust|install|test)",
                  "and ", text, flags=re.I)
    text = re.sub(
        r"^(?:replace(?:ment)? of|replacing|installing|adjusting|repairing|inspecting|reusing|testing)\b",
        lambda m: {
            "replacing": "Replace",
            "replacement of": "Replace",
            "replace of": "Replace",
            "installing": "Install",
            "adjusting": "Adjust",
            "repairing": "Repair",
            "inspecting": "Inspect",
            "reusing": "Reuse",
            "testing": "Test",
        }[m[0].lower()],
        text,
        flags=re.I,
    )
    text = re.sub(r"^cleaning\b", "Clean", text, flags=re.I)
    # Replace travel narration with the requested action, keeping dates,
    # conditions and any specific access requirements intact.
    text = re.sub(
        r"^(?:(?:come|go) back|return(?:ing)?(?: to (?:the )?site)?) (?:and|to) "
        r"(?=replace|repair|install|inspect|adjust|test|service|furnish|tighten|remove|align)",
        "", text, flags=re.I,
    )
    text = re.sub(r"^(an? new .+?) (?:is needed|is required)$", r"\1", text, flags=re.I)
    text = re.sub(r"^A new ", "a new ", text)
    text = re.sub(r"^New ", "new ", text)
    text = re.sub(r"^fix (?=(?:the |a |an )?(?:broken |failed |damaged |loose )?\w+)", "Repair ", text, flags=re.I)
    if re.match(r"^new\b", text, re.I) and not re.search(r"s$", text, re.I):
        text = "a " + text
    if re.match(r"^(?:an? )?new\b", text, re.I) and _HARDWARE.search(text):
        text = "Provide " + text
    if re.match(r"^(?:\(?\d{1,2}[x×]?\)?|one|two|three|four|five|six) new ", text, re.I) and _HARDWARE.search(text):
        text = "Proposed materials include " + text
    return text


def _opening_context(sentence, form, title):
    """Remove a redundant label only when this report names its own opening."""
    location = str(form.get("door_location") or form.get("doorLocation") or "").strip()
    equipment = str(form.get("door_type") or form.get("doorType") or "").strip()
    labels = {title, location, " ".join((location, equipment)).strip()}
    if location and not re.search(r"\bdoor\b", location, re.I) and re.search(r"\bdoor\b", equipment, re.I):
        labels.add(location + " door")
    for label in sorted(filter(None, labels), key=len, reverse=True):
        start = r"(?i)^(?:the )?" + re.escape(label)
        # Field forms often prefix every recommendation with "Entry: ...".
        # Keep any handing, quantity or secondary location after the prefix.
        match = re.match(start + r"(?:\s*:\s*|\s+[-–—]\s+)(.+)$", sentence)
        if match:
            sentence = match[1]
        if location and not _CONDITION.search(sentence):
            # Remove just the location that the heading already supplies.
            # Keep other openings, numbered leaves and handing in the work.
            suffix = r" (?:on|at) (?:the )?" + re.escape(label) + r"(?=$| and (?:replace|adjust|repair|test) )"
            sentence = re.sub(suffix, lambda m: "" if _HARDWARE.search(sentence[:m.start()]) else m[0], sentence, flags=re.I)
        match = re.match(start + r" (?:door )?(needs?|requires?) (?:a |an )?new (.+)$", sentence)
        if match and _HARDWARE.search(match[2]) and not _CONDITION.search(sentence):
            return "Provide a new " + match[2]
        if re.search(r"\bdoor\b", label + " " + equipment, re.I):
            sentence = re.sub(start + r" (?:door )?(?=(?:is|was|will|would|won't|drags|rubs|binds)\b)",
                              "The door ", sentence)
    return sentence


def _work_clauses(action):
    """Expose independent actions to the per-opening conflict and duplicate checks."""
    if _CONDITION.search(action) or re.search(r"\b(?:not|never|no|without|except|or|both|either|on|at|for each)\b", action, re.I):
        return [action]
    parts = re.split(
        r"(?:,? (?:and |then )|, )(?=(?:replace|adjust|repair|align|reuse|tighten|install|remove) "
        r"(?!(?:it|them|that|this|its|their)\b))", action, flags=re.I,
    )
    if len(parts) > 1 and all(_ACTION.match(p) and _HARDWARE.search(p) for p in parts):
        return parts
    return [action]


def read_scope(form, title, review):
    """Keep pronoun resolution inside this report. Never borrow another tech's subject."""
    names = _names({"completion_forms": [form]})
    observations, recommendations, notes = [], [], []
    last = ""
    veto = []
    sources = [(False, field_note_text(form))] + [
        (True, form.get(key))
        for key in (
            "recommendations",
            "additional_recommendations",
            "additionalRecommendations",
            "recommendation",
        )
    ]
    for explicit, source in sources:
        for sentence in _phrases(source, names):
            sentence = _opening_context(sentence, form, title)
            if discouraged(sentence) or re.search(
                r"\b(?:declined|cancelled|not approved|do not (?:quote|install|recommend)|never recommend|"
                r"wouldn['’]t recommend|do not proceed|(?:(?:do|does|did|will) not|(?:do|does|did)n['’]?t) "
                r"(?:need|require|request|ask (?:us )?to quote))\b",
                sentence,
                re.I,
            ):
                veto.append(sentence)
                continue
            if _UNCLEAR.search(sentence) and (not _CONDITION.search(sentence) or
                                               re.match(r"^(?:think|suspect|guess)\b", sentence, re.I)):
                if explicit or _HARDWARE.search(sentence):
                    _warn(review, title, "confirm the proposed repair or part before quoting")
                continue
            finding, planned = _split(sentence)
            if finding:
                observations.append(finding)
                last = finding
            if not planned:
                continue
            if re.fullmatch(r"(?:(?:it|this|that) )?(?:needs? to be|should be) (?:replaced|repaired|adjusted)", planned, re.I):
                _warn(review, title, "identify the hardware before quoting")
                continue
            # An unrecognized observation is not itself proposed work.
            if re.match(r"^(?:found|noticed|observed|determined)\b", planned, re.I):
                if explicit:
                    _warn(review, title, "confirm the proposed work from the original recommendation")
                continue
            if re.match(
                r"^(?:same as|see (?:above|attached)|per (?:other|the other)|no info|bring |pick up |call me|no (?:parts|lunch)|all good|as above|done|job complete)\b",
                planned,
                re.I,
            ):
                continue
            if _PAST.search(planned) or re.search(
                r"\b(?:was|were|already) (?:installed|replaced|repaired|adjusted)\b", planned, re.I
            ):
                continue
            if not explicit and not (
                _CUE.search(planned)
                or _ACTION.match(planned)
                and not re.match(r"^reset\b", planned, re.I)
                or re.search(
                    r"\b(?:needs? (?:to be |replac|repair|adjust|a new)|requires? (?:replac|repair|adjust)|should be )",
                    planned,
                    re.I,
                )
            ):
                continue
            action = _action(planned, last)
            if field_voice(action, proposal=True):
                _warn(review, title, "confirm the proposed work from the original recommendation")
                continue
            if re.match(
                r"^(?:replace|adjust|repair|install|provide)(?: (?:it|this|that|them)\b| parts?$|$)",
                action,
                re.I,
            ):
                _warn(review, title, "identify the hardware before quoting")
                continue
            if re.match(
                r"^(?:not |never |no need to |don't |won't |do not |(?:could|should|would) not )",
                action,
                re.I,
            ) and not _CONDITION.match(action):
                _warn(review, title, "confirm the proposed repair against the field restriction")
                continue
            if not has_scope(action) or re.fullmatch(
                r"(?:n/?a|nothing|[.?! -]+|pending|to follow|ok|done|job complete)", action, re.I
            ):
                continue
            if re.search(
                r"\b(?:asap|boss|just|stuff|lol|dunno|the guys|you know|assisted|helped|did what|ignore|tell them|"
                r"disregard|no issue|invoice|gonna|gotta|kinda|wanna|sh[i!]+t|fuck\w*|go back|bring a|no info|"
                r"sorry|office|come back|figure out|(?:not|never) found)\b",
                action,
                re.I,
            ):
                _warn(review, title, "confirm the proposed work from the original recommendation")
                continue
            if len(action) > 350 or (
                not _ACTION.match(action)
                and not _HARDWARE.search(action)
                and not _CONDITION.search(action)
                and not re.search(r"\d", action)
            ):
                if explicit:
                    _warn(review, title, "confirm the proposed work from the original recommendation")
                continue
            (recommendations if explicit else notes).extend(_work_clauses(action))
    return observations, recommendations + notes, veto


def finding_key(finding):
    # Reports of an oil leak often differ only by the word "oil".
    value = re.sub(r"\bleaking oil\b", "leaking", finding, flags=re.I)
    return re.sub(r"\bdoor closer\b", "closer", _fact_key(value))


def _hardware(text):
    return {m[0].lower().removesuffix("s") for m in _HARDWARE.finditer(text)} - {"door", "gate"}


def objections_for(title, objections, scope, review):
    """Preserve unrelated work if every veto names one other part unambiguously."""
    for sentence in objections:
        subjects = _hardware(sentence)
        if (
            len(subjects) != 1
            or not scope
            or not all(
                (_hardware(action) and not subjects & _hardware(action))
                or not _hardware(action)
                and re.match(r"^(?:access|work|scheduling|must be)\b", action, re.I)
                for action in scope
            )
        ):
            return True
    if objections:
        _warn(
            review,
            title,
            "check the field restriction on " + ", ".join(sorted(set.union(*map(_hardware, objections)))),
        )
    return False


def _material(value):
    # A measurement or electrical rating is never a part count.
    if re.match(
        r"^(?:[0-9]{1,3}|one|two|three|four|five|six)\s*(?:[x×]\s*\d|(?:inch(?:es)?|in|ft|feet|LF|linear feet|mm|cm|volts?|v[ad]c)\b)",
        value,
        re.I,
    ):
        return "", value
    m = _MATERIAL.fullmatch(value.strip(" ."))
    count = (m["qty"] or "").lower().strip("()×x ")
    return _COUNT.get(count, count), m["label"]


def _label(text):
    text = re.sub(
        r"\b(closer|sweep|hinge|pivot|strike|roller|arm|seal|lock|operator|controller|latch|threshold|sensor)s\b",
        r"\1",
        text,
        flags=re.I,
    )
    return " ".join(
        re.sub(
            r"\b(?:damaged|defective|existing|new|worn|broken|leaking|failed|the|door(?= closer))\b",
            "",
            text.lower(),
        ).split()
    )


def materials(form, title, review):
    raw = form.get("parts_required") or form.get("partsRequired")
    for part in _phrases(raw, _names({"completion_forms": [form]})):
        if re.search(
            r"\b(?:screwdrivers?|ladder|drills?|tool[s]?|impact driver|truck stock|bring|no parts|same as)\b",
            part,
            re.I,
        ):
            continue
        if _UNCLEAR.search(part) or re.search(r"\b(?:or|confirm|check availability|verify)\b", part, re.I):
            _warn(review, title, "confirm material specifications before quoting")
            continue
        if (
            len(part) > 150
            or _PAST.match(part)
            or re.search(r"\b(?:i|we|he|they|you|my|me|office|bill|email|tell|please)\b", part, re.I)
        ):
            continue
        yield _material(part)


def conflicting_specs(scope, parts, title, review):
    """Do not pick one of two sizes or part numbers for the same hardware."""
    from app.services.pds_field_parts import MODEL

    records = {}
    for i, action in enumerate(scope):
        match = _STOCK.fullmatch(action.rstrip("."))
        if not match or _CONDITION.search(action):
            continue
        _, value = _material(match[2])
        records[("scope", i)] = value
    records.update({("parts", i): part for i, (_, part) in enumerate(parts)})
    specs = {}
    for ref, value in records.items():
        subjects = _hardware(value)
        if len(subjects) != 1 or re.search(r"\b(?:with|and|or|except|by)\b", value, re.I):
            continue
        side = " ".join(
            re.findall(r"\b(?:left|right|top|bottom|front|rear|upper|lower|lh|rh)\b", value.lower())
        )
        subject = (side + " " + next(iter(subjects))).strip()
        dimensions = re.findall(r'\b(\d+(?:\.\d+)?)[ -]*(?:inch(?:es)?\b|in\b|["″])', value.lower())
        models = [
            m[0].lower()
            for m in MODEL.finditer(value)
            if not re.match(r"^\d+(?:[- ]?inch|in|[x×]|v[ad]c|mm|cm)$", m[0], re.I)
        ]
        for kind, values in (("size", dimensions), ("model", models)):
            if len(values) == 1:
                specs.setdefault((subject, kind), {}).setdefault(values[0], []).append(ref)
    disputed = set()
    for (subject, kind), choices in specs.items():
        if len(choices) > 1:
            _warn(review, title, f"confirm the {subject} {kind} before quoting")
            for refs in choices.values():
                disputed.update(refs)
    return (
        [row for i, row in enumerate(scope) if ("scope", i) not in disputed],
        [row for i, row in enumerate(parts) if ("parts", i) not in disputed],
    )


def with_materials(title, scope, parts, review, restrictions=()):
    """Fold one corroborated part into its own scope. Never sum parallel reports."""
    result, parts = conflicting_specs(scope, parts, title, review)
    additional = []
    unique = {}
    restricted = set().union(*map(_hardware, restrictions))
    for count, part in parts:
        key = _label(part)
        if not key or restricted and (not _hardware(part) or restricted & _hardware(part)):
            continue
        if key in unique:
            prior = unique[key][0]
            if count and prior and count != prior:
                _warn(review, title, "verify the quantity of " + key + " before quoting")
                unique[key] = (None, part)
                continue
            if prior is None or prior:
                continue
        unique[key] = (count, part)
    for key, (count, part) in unique.items():
        if count is None:
            continue
        label = (f"({count}x) " if count else "") + part
        choices = []
        veto = False
        for index, line in enumerate(result):
            match = _STOCK.fullmatch(line.rstrip("."))
            if not match or _CONDITION.search(line):
                continue
            qty, item = _material(match[2])
            subject = _label(item)
            if _hardware(item) & _hardware(part):
                opposite = any(
                    re.search(rf"\b{side}\b", subject) and re.search(rf"\b{other}\b", key)
                    for side, other in (("left", "right"), ("right", "left"))
                )
                if opposite and len(parts) == 1 and len(scope) == 1:
                    _warn(review, title, "confirm left or right handing for the specified material")
                    veto = True
                    break
            suffix = key.endswith(" " + subject) and re.fullmatch(
                r"(?:(?:top|bottom|surface|upper|lower|brush) )?(?:closer|hinge|latch|lock|pivot|arm|sweep|threshold|strike|operator|controller)s?",
                subject,
            )
            if subject == key or (subject in ("sweep", "bottom sweep") and key == "brush sweep") or suffix:
                choices.append((index, match[1], qty, item))
        if veto:
            continue
        if len(choices) == 1:
            index, verb, qty, item = choices[0]
            if count and qty and count != qty:
                _warn(review, title, "verify the quantity of " + key + " before quoting")
                result[index] = ""
                continue
            quantity = count or qty
            prefix = f"({quantity}x) " if quantity else ""
            if _label(item) == key and not quantity:
                continue
            if (
                verb.lower() == "replace"
                and _label(item) in ("bottom sweep", "sweep")
                and key == "brush sweep"
            ):
                result[index] = (
                    "Furnish and install "
                    + prefix
                    + "new brush sweep in place of the existing "
                    + _label(item)
                    + "."
                )
            else:
                if verb.lower() == "replace" and _label(item) != key and not quantity:
                    result[index] = verb + " the " + item + " with " + part + "."
                else:
                    result[index] = verb + " " + prefix + (item if _label(item) == key else part) + "."
            continue
        if any(
            re.search(r"(?<![a-z0-9])" + re.escape(key) + r"(?![a-z0-9])", _label(line)) for line in result
        ):
            continue
        additional.append(label)
    # For a pair, merge "replace both" with the equivalent explicit supply
    # and installation scope. No inferred count or material specification.
    paired = {}
    for i, line in enumerate(result):
        m = re.fullmatch(
            r"replace both (sweeps|hinges|closers|pivots|locks) with (?:new )?([a-z -]{1,45})\.", line, re.I
        )
        if m and m[2].lower().split()[-1] == m[1].lower():
            paired[(i, m[1])] = _label(m[2])
    for (i, subject), target in paired.items():
        others = []
        for j, line in enumerate(result):
            match = _STOCK.fullmatch(line.rstrip("."))
            if (
                not match
                or _CONDITION.search(line)
                or match[1].lower()
                not in {"furnish and install", "supply and install", "provide and install"}
            ):
                continue
            count, item = _material(match[2])
            if count == "2" and re.fullmatch(
                r'(?:\d+(?:\.\d+)?(?:-inch| inch| in|") )?' + re.escape(target), _label(item)
            ):
                others.append(j)
        if len(others) == 1:
            j = others[0]
            result[min(i, j)] = result[j].rstrip(".") + " in place of both existing " + subject.lower() + "."
            result[max(i, j)] = ""
    result = [r for r in result if r]
    if additional:
        result.append("Proposed materials include " + ", ".join(additional) + ".")
    return result


_GENERAL_TEST = (
    r"(?:test (?:(?:the )?(?:door|opening|door operation|operation)|it)"
    r"(?: for proper operation| to make sure it works(?: properly)?|,? (?:and )?check for proper operation)?"
    r"|(?:test|check) for proper operation|(?:test|check|verify) (?:proper )?operation)"
)
_TEST_ADJUST = r"(?:test and adjust|adjust and test) (?:the )?(?:door|opening|it)(?: for proper operation)?"
_DIAGNOSTIC = re.compile(
    r"(?:test|inspect|check)(?: it| the door)?,? (?:and |to )?(?:see|determine|find out|identify|verify) "
    r"(?:what(?:['’]?s| is) wrong|(?:the )?(?:issue|problem|cause))(?: with (?:it|the door))?[.]?", re.I
)


def _consolidate_tests(items):
    """Keep one equivalent operational check per opening, never invent a test.

    Conditions, repeated cycle counts, named hardware, safety tests and
    adjustment limits remain separate scope. Never move between openings.
    """
    clauses = []
    general = diagnostic = adjust = ""
    for item in items:
        if _CONDITION.search(item) or re.search(r"\b(?:not|never|no|without|except)\b", item, re.I):
            clauses.append(item)
            continue
        paired = re.fullmatch(
            r"((?:replace|adjust|repair|install|furnish and install|supply and install|inspect) .{1,160}?)"
            r"(?:,? and (?:then )?|,? then |, )(" + _TEST_ADJUST + "|" + _GENERAL_TEST + r")\.", item, re.I
        )
        if paired:
            clauses.append(paired[1] + ".")
            item = paired[2] + "."
        if re.fullmatch(_TEST_ADJUST + r"\.", item, re.I):
            if not adjust:
                clauses.append("{adjust}")
            adjust = "door" if "door" in item.lower() or adjust == "door" else "opening"
        elif re.fullmatch(_GENERAL_TEST + r"\.", item, re.I):
            if not general:
                clauses.append("{general}")
            general = "Test" if "test" in item.lower() or general == "Test" else "Check"
        elif _DIAGNOSTIC.fullmatch(item):
            if not diagnostic:
                clauses.append("{diagnostic}")
            diagnostic = ("Test operation" if item.lower().startswith("test") or diagnostic == "Test operation"
                          else "Inspect the opening")
        else:
            clauses.append(item)
    resolved = {
        "{adjust}": f"Test and adjust the {adjust}.",
        "{general}": "" if adjust or diagnostic == "Test operation" else f"{general} operation.",
        "{diagnostic}": f"{diagnostic} to identify the reported problem.",
    }
    return [resolved.get(line, line) for line in clauses if resolved.get(line, line)]


def polished_actions(items):
    """Combine exact restatements while retaining conditions, handing and models."""
    result = []
    by_key = {}
    # Split an explicit final test from a repeat of a hardware action. Keep
    # conditions, exclusions and linked qualifications on their original line.
    clauses = []
    for action in _consolidate_tests(items):
        if _CONDITION.search(action):
            clauses.append(action)
            continue
        paired = re.fullmatch(
            r"((?:replace|adjust|repair|install) [^,.]{1,100}?) and (test (?:operation|the door|closing and latching))\.",
            action,
            re.I,
        )
        if paired:
            clauses.extend((paired[1] + ".", paired[2].capitalize() + "."))
        else:
            clauses.append(action)
    # A free-text "needs a new closer" often repeats an explicit replacement
    # on another form. Match only singular unqualified work on this opening.
    replacements = {
        finding_key(action).removeprefix("replace ").removeprefix("existing ") for action in clauses
        if re.fullmatch(r"replace (?:the )?(?:existing )?(?:door |top |bottom )?"
                        r"(?:closer|sweep|lock|strike|pivot|hinge|operator)\.", action, re.I)
    }
    # Prefer the named positions over a second report of the same pair.
    paired = {
        m[1].lower() for line in clauses
        if (m := re.fullmatch(r"replace (?:the )?top and bottom (pivot|hinge)s?\.", line, re.I))
    }
    for action in clauses:
        pair = re.fullmatch(r"replace both (pivot|hinge)s\.", action, re.I)
        if pair and pair[1].lower() in paired:
            continue
        action = re.sub(r"^replace (?:the )?top and bottom (pivot|hinge)s?\.$",
                        r"Replace the top and bottom \1s.", action, flags=re.I)
        key = finding_key(action)
        if key.startswith("provide new ") and key.removeprefix("provide new ") in replacements:
            continue
        if not _CONDITION.search(action):
            key = re.sub(
                r"^replace existing (?=(?:closer|hinge|sweep|pivot|lock|arm|strike|operator)s?$)",
                "replace ",
                key,
            )
        if key not in by_key:
            by_key[key] = len(result)
            result.append(action)
        elif len(action) > len(result[by_key[key]]):
            result[by_key[key]] = action
    for i, text in enumerate(result):
        text = re.sub(
            r"^(Furnish and install|Supply and install) (one|two|three|four|five|six) ",
            lambda m: m[1] + " (" + _COUNT[m[2].lower()] + "x) ",
            text,
            flags=re.I,
        )
        text = re.sub(
            r"^(Replace|Reuse|Adjust|Repair|Tighten|Align) ((?:(?:top|bottom|upper|lower|existing|damaged|"
            r"broken|leaking|worn|left|right) )?(?:arm|lock|pivot|hinge|sweep|strike|(?:door )?closer|"
            r"threshold|pin|door|operator|sensor|closer arm|latch))(?=[.,]| (?:only|and|if|as|on|at|after|before)\b)",
            r"\1 the \2",
            text,
            flags=re.I,
        )
        if text.lower().startswith("replace "):
            text = re.sub(
                r"^replace (?:the )?((?:bottom |door )?sweep) with (?:a|one|1x|\(1x\)) (?:new )?brush sweep\.$",
                r"Furnish and install (1x) new brush sweep in place of the existing \1.",
                text,
                flags=re.I,
            )
        result[i] = text
        m = re.fullmatch(
            r"(?:test and adjust|adjust and test) ((?:the )?(?:door|opening|operator)s?)(?: for proper operation)?[.]?",
            text,
            re.I,
        )
        if i and m:
            result[i] = (
                "Upon completion of work, technicians will test and adjust " + m[1] + " for proper operation."
            )
    return result


def later_repairs(groups, origins, forms, openings, materials_by_title, review):
    """Hold an earlier proposal if a later dated report records the same repair.

    Parallel notes often have the same date. Never use their position in the
    form list as a timeline. Conditions and different hardware remain separate.
    """
    from app.services.pds_field_visits import service_day

    days = {id(form): service_day(form) for form in forms}
    if len(set(days.values()) - {""}) < 2:
        return
    done = {}
    for form in forms:
        day = days[id(form)]
        if not day:
            continue
        for sentence in _phrases(field_note_text(form), _names({"completion_forms": [form]})):
            m = re.fullmatch(r"(replaced|installed|repaired|adjusted) (.{2,90})", sentence, re.I)
            if (
                not m
                or _CONDITION.search(sentence)
                or re.search(r"\b(?:failed|not|unable|but|and)\b", sentence, re.I)
            ):
                continue
            action = {
                "replaced": "replace",
                "installed": "install",
                "repaired": "repair",
                "adjusted": "adjust",
            }[m[1].lower()]
            key = (openings[id(form)], finding_key(action + " " + m[2]))
            done[key] = max(day, done.get(key, ""))
    for title, items in groups.items():
        for line in items.copy():
            recorded = done.get((title, finding_key(line)))
            proposed = [days.get(k) for k in origins.get((title, line), ())]
            if recorded and proposed and all(proposed) and max(proposed) < recorded:
                _warn(review, title, f"confirm whether the work reported on {recorded} is still required")
                items.remove(line)
                # Material rows do not carry a link to a particular action.
                materials_by_title[title] = []
