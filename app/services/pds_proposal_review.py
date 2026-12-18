"""Normalize proposal evidence without changing the original forms or pricing."""
import re

from app.services.pds_invoice_description import field_note_text
from app.services.pds_invoice_wording import opening_label


def proposal_opening(location, door_type):
    # Keep named parking entrances; discard setup instructions appended to a location.
    location = re.split(r"\s*[,;]?\s*\b(?:parking (?:is|will be|only)|power (?:is|available|\d)|"
                        r"wait(?:ed)? for (?:the )?contact)\b", location, maxsplit=1, flags=re.I)[0].strip(" ,.-")
    location = re.sub(r"\bfront(?: pair)? (?:and|&) (?:rear|back) pairs?\b",
                      "Front and rear pairs", location, flags=re.I)
    return opening_label(location, door_type)


def field_tool(value):
    """Recognize equipment lists, while keeping installed door blades and fasteners."""
    return bool(re.fullmatch(r"(?:(?:angle |hand )?grinder(?: with blades?)?|(?:diamond |grinding )blades?"
                             r"(?:\s+\S+)?|blades?\s+[\d./\"′″ -]+diamond|(?:cordless )?drill|"
                             r"hammer drill|extension cord|step ?ladder)[. ]*", value.strip(), re.I))


def paired_threshold_scope(forms):
    """Resolve two field reports covering the same front and rear openings.

    A threshold-only plan needs evidence for both locations. Leave mixed hardware,
    different locations, or uncertain replacement authority to the ordinary scope editor.
    """
    if len(forms)<2:
        return None
    titles = {proposal_opening(str(f.get("door_location") or f.get("doorLocation") or ""),
                               str(f.get("door_type") or f.get("doorType") or "")) for f in forms}
    if len(titles)!=1 or not re.search(r"\bfront and rear pairs\b", next(iter(titles)), re.I):
        return None
    def evidence(form):
        return " ".join(str(s or "") for s in (field_note_text(form),form.get("recommendations"),
                        form.get("additional_recommendations"),form.get("recommendation")))
    notes = [evidence(f).casefold() for f in forms]
    if not all("threshold" in n for n in notes):
        return None
    raw = " ".join(notes)
    if re.search(r"\b(?:closer|operator|pivot|hinge|lock|exit device|sensor|roller|strike)s?\b|"
                 r"\b(?:declined|cancelled|do not replace|don't replace|not approved|already replaced)\b",raw):
        return None
    if not re.search(r"\b(?:back|rear) (?:door|pair|opening)\b[^.;]{0,65}\b(?:needs? (?:a )?new|replac\w*)\b[^.;]{0,30}\bthreshold",raw):
        return None
    if not (re.search(r"\b(?:front (?:pair|door)[^.;]{0,110}(?:special|specific) threshold|"
                      r"(?:special|specific) threshold for (?:the )?front)",raw)
            and re.search(r"\b(?:replac\w*|new|needs?)\b",raw)):
        return None
    rear="We are proposing to replace the damaged rear threshold." if re.search(
        r"\b(?:back|rear)\b[^.;]{0,160}\b(?:damaged|banged up)",raw) else "We are proposing to replace the rear threshold."
    special_order = any(re.search(r"\bspecial[- ]order\b", str(f.get("parts_required") or ""), re.I) for f in forms)
    front = "a special-order threshold" if special_order else "a specific threshold profile"
    scope=[rear, f"The front doors require {front}. Front threshold replacement is subject to confirmation of the correct profile and availability."]
    if re.search(r"\bremove (?:both|the) doors\b.{0,45}\bthreshold",raw):
        scope.append("The doors will need to be removed to access the thresholds.")
    if re.search(r"\b(?:grind|gri\s*d)\b.{0,25}\b(?:groove|grove)\b.{0,20}\bconcrete",raw):
        scope.append("Threshold installation requires a groove in the concrete.")
    if re.search(r"\b(?:seal|weatherstrip)\w* for (?:the )?front doors?\b",raw):
        scope.append("Confirm availability of the front door seal before including it.")
    if re.search(r"\b(?:work|job)\b.{0,40}\b(?:on (?:the |a )?weekend|a weekend for the job)\b",raw):
        scope.append("Weekend scheduling is required.")
    return next(iter(titles))+" · Threshold Replacement", " ".join(scope)


_CONDITION = re.compile(
    r"\b(?:rubb(?:ing|ed)|bind(?:ing|s)|obstruct(?:ed|ing)|drag(?:ging|s)|leak(?:ing|s)|"
    r"failed|inoperative|not working|(?:did|does|would)n['’]?t work|cracked|bent|misaligned|broken|worn|damaged|interfer(?:es|ing)|would(?: not|n['’]t) "
    r"(?:open|close|latch)|does(?: not|n['’]t) (?:open|close|latch))\b",re.I)
_HARDWARE = re.compile(r"\b(?:door|sweep|closer|operator|hinge|track|pivot|guide|roller|threshold|seal|latch|lock|sensor|strike|gate|leaf|frame|lockset|weatherstrip|relay|controller|motor)s?\b",re.I)
_PLAN = re.compile(r"\b(?:and |so )?(?:(?:I|we|the technician) )?(?:recommend(?:ed)?\b|quote to\b|propos(?:e|ed) to\b)",re.I)


def specific_action(scope, finding):
    """Resolve 'replace it' only from one explicit subject in the same field report."""
    subject = re.match(
        r"^(?:the |a |an )?((?:(?:door|surface[- ]mounted|top|bottom|left|right|upper|lower|brush|"
        r"guide|rear|front|exit|overhead|concealed|automatic) )*(?:sweep|closer|operator|hinge|track|"
        r"pivot|guide|roller|threshold|seal|latch|lock|sensor|strike|gate|door|frame)) "
        r"(?:is|was|had|has|leaks|binds|rubs|does|would|failed)\b", finding, re.I)
    if subject and not _HARDWARE.search(finding[subject.end():]):
        return re.sub(r"\b(replac(?:e|ing)|adjust(?:ing)?|repair(?:ing)?) it\b",
                      lambda m: m[1]+" the "+subject[1].lower(), scope, flags=re.I)
    return scope


def relevant_findings(observations, scope, description):
    """Prioritize the customer's reported equipment when several conditions were found."""
    def equipment(text):
        return {m[0].lower().removesuffix('s') for m in _HARDWARE.finditer(text)} - {'door', 'gate'}
    reported, proposed = equipment(description), equipment(scope)
    def rank(observation):
        parts = equipment(observation)
        return bool(parts & proposed), bool(parts & reported)
    return sorted(observations, key=rank, reverse=True)[:2]


def visit_finding(sentence):
    """Separate a documented physical condition from any proposed action in the same sentence."""
    if re.search(r"\b(?:code|password|keypad|contact (?:name|number)|alarm|access instructions)\b|https?://|@",sentence,re.I):
        return '',sentence
    plan=_PLAN.search(sentence)
    observation=sentence[:plan.start()] if plan else sentence
    if plan and re.search(r"\b(?:if|unless|pending|may|might|would consider|not|never|didn['’]t)\b[^.,;]{0,32}$",observation,re.I):
        return '',sentence
    if not (_CONDITION.search(observation) and _HARDWARE.search(observation)):
        return '',sentence
    if re.match(r"^(?:if|unless|replace|adjust|install|inspect|repair|furnish|provide|quote|recommend|should|may)\b",observation,re.I):
        return '',sentence
    found=re.search(r"\b(?:found|observed|noticed|determined)\s+(?:that\s+)?",observation,re.I)
    if found:observation=observation[found.end():]
    observation=observation.strip(' .,;:-')
    if not observation:return '',sentence
    finding=observation[:1].upper()+observation[1:]+'.'
    scope=sentence[plan.start():] if plan else ''
    scope=re.sub(r'^(?:and|so)\s+','',scope,flags=re.I)
    return finding, specific_action(scope, finding)
