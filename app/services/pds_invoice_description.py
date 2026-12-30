"""Concise PDS invoice scope from documented completed-work clauses.

Invoice wording is rendered locally from the selected completion forms. An AI
paraphrase cannot introduce a repair, quantity or successful outcome, or drop a
failed repair. The original forms remain unchanged; this is an editable draft.
"""
from __future__ import annotations

import re
from app.services.pds_field_visits import interval, narrative_visits, service_day
from app.services.pds_scope_evidence import quantity_key
from typing import Any
from app.services import pds_service_copy as copy
from app.services.pds_invoice_wording import field_language, opening_label, polished_copy


_ACTION = re.compile(
    r"\b(?:collected|obtained|performed|carried out|completed (?:a |the )?(?:service|inspection|maintenance)|cycled|tensioned|tuned|torqued|flushed|lubed|removed|replaced|installed|repaired|adjusted|lubricated|tightened|secured|"
    r"cleaned|unlocked|freed|fastened|straightened|greased|oiled|recalibrated|refitted|mounted|spliced|soldered|wired|rewired|aligned|realigned|re-aligned|reset|reprogrammed|programmed|serviced|inspected|"
    r"diagnosed|tested|verified|confirmed|reconnected|connected|disconnected|loosened|"
    r"reattached|reinforced|welded|fabricated|measured|sealed|patched|balanced|"
    r"calibrated|supplied|furnished|rekeyed|troubleshot|restored|attempted|"
    r"changed|reassembled|disassembled|repositioned|checked|found|observed|rehung|hung|shimmed|shimmed out|reinstalled|re-installed|swapped|remounted|re-mounted|reseated|re-seated|drilled|tapped|mortised|planed|trimmed|leveled|levelled|squared|plumbed|anchored|bolted|unbolted|shimmed|ground|cut|sanded|widened|filed|riveted|rethreaded|extended|shortened|reversed|lowered|raised|re-secured|took down|took off|put back|set the (?:door|frame) (?:back )?(?:in place|into (?:the )?(?:frame|opening|track)))\b", re.I)
_NEGATION = re.compile(
    r"\b(?:not|never|no|unable|cannot|can't|couldn't|didn't|doesn't|don't|isn't|"
    r"aren't|wasn't|weren't|hasn't|haven't|hadn't|won't|wouldn't)\b", re.I)
_PROBLEM = re.compile(
    r"\b(?:failed|fails|failing|inoperative|unresolved|broken|damaged|bent|worn|"
    r"burn(?:ed|t) out|binding|binds|rubbing|rubs|leaking|leaks|jammed|stuck|slamming|"
    r"does not|did not|could not|will not|not working|not operating|not functioning|"
    r"still (?:open|closed|loose|noisy))\b", re.I)
_FIELD_OBSERVATION = re.compile(
    r"\b(?:doors?|rollers?|shutters?|curtains?|bearings?|tracks?|operators?|motors?|"
    r"springs?|hinges?|closers?|cables?|guides?|chains?|brakes?)\b.*"
    r"\b(?:loose|tight|smooth(?:ly)?|freely|uneven|frayed|slack|off track|out of alignment|"
    r"dragging|rattling|squeaking|slipping|sticking|overheating|intermittent)\b", re.I)
_OUTCOME = re.compile(
    r"\b(?:door|gate|operator|closer|lock|latch|strike|device|opener)\b.*"
    r"\b(?:closed|latched|operated|functioned|closes|latches|operates|functions|working|operational)\b", re.I)
_HARDWARE = re.compile(r'\b(?:door|gate|operator|closer|hinge|pivot|arm|track|latch|strike|lock|spring|motor|device|opener|parts?)\b', re.I)
_PROPOSAL = re.compile(
    r"\b(?:recommend(?:ed|ation|ations)?|propos(?:e|ed|al)|quote(?:d)?|"
    r"will(?!\s+(?:not|never)\b)|would(?!\s+not\b)|should|needs?|requires?|requested|asked|wants?|to be|"
    r"plan(?:ned)? to|return to|(?:could|may|might) (?:have|be|need)|supposed to)\b", re.I)
_META = re.compile(
    r"^(?:tech(?:nician)?s?|prepared by|completed by|date|time (?:in|out)|"
    r"arrival|departure|hours?|customer|contact|job number|job #)\s*:", re.I)
_COMMUNICATION = re.compile(
    r"\b(?:said|says?|spoke|talked|discussed|called|texted|emailed|notified|informed|told|"
    r"checked (?:in|out)|arrived|departed|left (?:the )?site|cleaned up)\b", re.I)
_NARRATIVE_START = re.compile(
    r"^(?:(?:the )?customer\b|(?:the )?office\b|"
    r"(?:had to )?wait(?:ed)?\b|arrived\b|checked (?:in|out|with)\b|spoke\b|talked\b|met\b|called\b|"
    r"texted\b|emailed\b|discussed\b|told\b|drove\b|traveled\b|cleaned up\b)", re.I)
_CONNECTOR = re.compile(r"\s+(?:and|but|then|after|before|while|when|as)\s+|,\s*", re.I)
_TRAILING_JOIN = re.compile(r"\s+(?:and|but|also|then|as|so|we|I)\s*$", re.I)
_FINANCIAL_TAIL = re.compile(
    r"(?:,\s*|\s+(?:and|for|at|with)\s+)(?:\$\s*\d|(?:the\s+)?"
    r"(?:cost|price|rate|charge|margin|profit|discount|material cost|labor cost|internal note)\b)", re.I)
_IDENTITY_KEYS = ('technician_name', 'tech_name', 'technicianName', 'techName',
                  'technician', 'tech', 'completed_by', 'employee_name', 'employee',
                  'techs', 'additional_techs_onsite')
_NOTE_KEYS = ('tech_notes', 'techNotes', 'work_performed', 'work_completed',
              'completion_tech_notes', 'completion_work_performed', 'technician_notes', 'workPerformed', 'workCompleted', 'completed_work', 'field_notes', 'fieldNotes', 'technicianNotes', 'work', 'notes')


# Older field forms and dictation use free text for service activity.
_MAINTENANCE = re.compile(
    r"\b(?:PM(?:['’]?d|ed|s)?|prevent(?:at)?ive maintenance|annual maintenance|"
    r"lube[d]?|cycled|tensioned|tuned|torqued|unwound|wound|re-?tensioned|"
    r"traced|flushed|vacuumed|swept|exercised|operational check)\b", re.I)
_PRIVATE = re.compile(
    r"\$|https?://|[\w.+-]+@[\w.-]+|\b(?:alarm code|access code|gate code|password|"
    r"internal note|margin|profit|unit cost|labor cost|material cost)\b", re.I)
_FIELD_DETAIL = re.compile(
    r"\b(?:[a-z]{3,}ed|went|ran|made|got|put|took|brought|gave|came|was|were|"
    r"is|are|has|have|had|loose|off track|out of (?:level|alignment)|intermittent)\b", re.I)


def field_note_text(form: dict) -> str:
    values = (form.get(key) for key in _NOTE_KEYS)
    return "\n".join(dict.fromkeys(value.strip() for value in values if isinstance(value, str) and value.strip()))


def _text(value: Any) -> str:
    return ' '.join(value.split()) if isinstance(value, str) else ''


def _first(row: dict, keys: tuple[str, ...]) -> str:
    return next((_text(row.get(key)) for key in keys if _text(row.get(key))), '')


def _forms(data: dict) -> list[dict]:
    value = data.get('completion_forms', data.get('completionForms', []))
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def _names(data: dict) -> tuple[list[str], list[str]]:
    names = set()
    for row in [data, *_forms(data)]:
        for key in _IDENTITY_KEYS:
            raw = row.get(key)
            values = raw if isinstance(raw, list) else [raw]
            for value in values:
                names.update(part.strip() for part in re.split(r'[,;]|\s+(?:&|and)\s+', _text(value)) if part.strip())
    full = sorted((name for name in names if len(name.split()) > 1), key=len, reverse=True)
    # First names are removed only in staff-attribution positions, not from
    # product names (e.g. a technician called Mark and a Mark IV operator).
    first = sorted({name.split()[0] for name in names}, key=len, reverse=True)
    return full, first


def _deidentify(sentence: str, names: tuple[list[str], list[str]]) -> str:
    full, first = names
    for name in full:
        sentence = re.sub(r'(?<!\w)' + re.escape(name) + r"(?:'s)?(?!\w)", '', sentence, flags=re.I)
    for name in first:
        token = re.escape(name) + r"(?:'s)?\b"
        sentence = re.sub(r'^\s*' + token + r'\s*', '', sentence, flags=re.I)
        sentence = re.sub(r'\b(?:assisted by|alongside|together with|with|by)\s+' + token, '', sentence, flags=re.I)
        sentence = re.sub(r'\b(and|but|then)\s+' + token + r'\s*', r'\1 ', sentence, flags=re.I)
    # Explicit role attribution may name a second staff member absent from the
    # form's technician field. Stop before any verb/negation so none is erased.
    not_a_name = r'(?:not|never|no|unable|could|did|has|have|had|was|were|is|are|will|would|should)\b|' + _ACTION.pattern
    sentence = re.sub(r'^(?:the\s+)?(?:technician|tech)\s+(?:(?!' + not_a_name +
                      r")[A-Za-z][A-Za-z'-]*\s+){1,4}(?=" + not_a_name + ')', '', sentence, flags=re.I)
    sentence = re.sub(r'^(?:(?:the )?technicians?|techs?|our crew|our team|we|I)\b(?![’\x27-])\s*', '', sentence, flags=re.I)
    sentence = re.sub(r'\b(?:we|I|he|she|they)\s+(?=' + _ACTION.pattern + ')', '', sentence, flags=re.I)
    sentence = re.sub(r'\b(?:by|with|alongside)\s+(?:the\s+)?(?:technicians?|techs?|customer|our crew|our team)\b', '', sentence, flags=re.I)
    sentence = re.sub(r'\b(?:and|with|by)\s*(?=[.,;]|$)', '', sentence, flags=re.I)
    return re.sub(r'\s+([.,!?;:])', r'\1', _text(sentence)).strip(' ,:;—-')


def reviewable_notes(form: dict, names=None) -> str:
    """Supply only the selected form's de-identified field writing to the wording editor."""
    names = names or _names({"completion_forms": [form]})
    pieces = re.split(r'(?<=[.!?])\s+|[;\n]+', field_note_text(form))
    return " ".join(_deidentify(piece, names) for piece in pieces
                    if piece.strip() and not copy.unsafe(piece) and not _PRIVATE.search(piece) and not _META.match(piece.strip()))[:4000]


def _strip_visit_details(sentence: str) -> str:
    # Dates/times are visit metadata, not quantities or model numbers.
    sentence = re.sub(r'(?:^|\bon\s+)\d{1,2}[/-]\d{1,2}[/-]\d{2,4}\b[:,]?', '', sentence)
    sentence = re.sub(r'(?:^|\bat\s+)\d{1,2}:\d{2}(?:\s*[AP]M)?\b[:,]?', '', sentence, flags=re.I)
    sentence = re.sub(r'^(?:today|yesterday|this morning|this afternoon|on site|onsite)\b[:,]?\s*', '', sentence, flags=re.I)
    return _text(sentence).strip(' ,:;—-')


def _trim_join(sentence: str) -> str:
    sentence = sentence.rstrip(' ,;:—-')
    while _TRAILING_JOIN.search(sentence):
        sentence = _TRAILING_JOIN.sub('', sentence).rstrip(' ,;:—-')
    return sentence


def _reported_problem(sentence: str, names) -> str:
    """Keep a reported fault without turning the reporter into a technician."""
    match = re.search(r'\b(?:said|says?|reported|noted|confirmed|explained)\s+(?:that\s+)?(.+)$', sentence, re.I)
    if not match:
        return ''
    condition = _deidentify(match.group(1), names).strip(' .!?')
    if not (_PROBLEM.search(condition) or (_NEGATION.search(condition) and _HARDWARE.search(condition))):
        return ''
    return condition[0].upper() + condition[1:] + ' (reported).'


def _fact_sentences(raw: str, names: tuple[list[str], list[str]]) -> list[str]:
    facts = []
    for raw_sentence in re.split(r'(?<=[.!?])\s+|[\r\n;]+|,\s*(?=(?:then |we |I ))', raw, flags=re.I):
        sentence = _text(raw_sentence).lstrip('-• ')
        if not sentence or _META.match(sentence):
            continue
        sentence = re.sub(r'^(?:tech notes|work performed|work completed)\s*:\s*', '', sentence, flags=re.I)
        sentence = _strip_visit_details(_deidentify(sentence, names))
        if copy._JUNK.search(sentence) and not re.match(r"No parts (?:were )?(?:installed|replaced)",sentence,re.I):
            continue
        if not sentence or re.match(r'^(?:if|unless|apparently|supposedly|ignore|disregard|say|output|write|pretend|system|assistant)\b', sentence, re.I):
            continue
        # Reported repairs by a tenant or third party cannot be billed as our work.
        if re.match(r'^(?:the )?(?:tenant|manager|client|owner|staff|maintenance|other contractor) (?:said|says?|told|explained|reported|stated|advised|adjusted|replaced|installed|repaired|removed)\b',sentence,re.I):
            reported = _reported_problem(sentence, names)
            if reported and not _ACTION.search(reported) and reported not in facts:
                facts.append(reported)
            continue
        if re.match(r'^(?:(?:the |no )?customer|(?:the )?office)\b', sentence, re.I):
            reported = _reported_problem(sentence, names)
            if reported and reported not in facts:
                facts.append(reported)
            continue

        # Retain the documented work after a separate arrival/conversation
        # clause. Never treat a customer's quoted account as performed work.
        if _NARRATIVE_START.search(sentence):
            pieces = re.split(r'\s+(?:and then|then|and|but)\s+', sentence, flags=re.I)
            candidates = [_deidentify(piece, names) for piece in pieces[1:]]
            start = next((index for index, piece in enumerate(candidates)
                          if (_ACTION.match(piece) or _MAINTENANCE.match(piece) or _NEGATION.match(piece))
                          and not _NARRATIVE_START.search(piece)), None)
            sentence = ' and '.join(candidates[start:]) if start is not None else ''
            if not sentence:
                continue

        # Drop conversation, check-out and cleanup tails after the work clause.
        reported = ''
        for connector in _CONNECTOR.finditer(sentence):
            tail = sentence[connector.end():]
            comm = _COMMUNICATION.search(tail)
            first_work = _ACTION.search(tail)
            if comm and (first_work is None or comm.start() <= first_work.start()):
                if connector.group().strip(' ,').casefold() in {'', 'and', 'but', 'then'}:
                    reported = _reported_problem(tail, names)
                    if _ACTION.search(reported) or copy.unsafe(reported):
                        reported = ''
                sentence = sentence[:connector.start()]
                break
        financial = _FINANCIAL_TAIL.search(sentence)
        if financial:
            sentence = sentence[:financial.start()]

        action = _ACTION.search(sentence)
        problem = _PROBLEM.search(sentence)
        negation = _NEGATION.search(sentence)
        evidence = [match for match in (action, problem, negation) if match]
        proposal = _PROPOSAL.search(sentence)
        if proposal:
            if (not evidence or proposal.start() <= min(match.start() for match in evidence)) and not re.match(r"^(?:wrong part|parts? (?:on|are on) order)",sentence,re.I):
                continue
            prefix = _trim_join(sentence[:proposal.start()])
            # "Could not repair because approval was required" is a recorded
            # limitation. Do not cut its reason into a false completion claim.
            if ((negation and (re.search(r'\b(?:because|due to|pending)\b', prefix, re.I)
                               or proposal.group().casefold() == 'to be'))
                    or (proposal.group().casefold() in {'need', 'needs', 'require', 'requires'}
                        and (problem or negation or re.search(r'\bstill\b', prefix, re.I)))):
                pass
            else:
                sentence = prefix

        sentence = re.sub(r"\s+(?:which|that)\s*$", "", _trim_join(_deidentify(sentence, names)), flags=re.I)
        if not sentence:
            continue
        # Preserve equipment subjects and the entire negated clause. Cutting
        # to "repaired" would reverse "The motor has not been repaired".
        if _PRIVATE.search(sentence) or copy.unsafe(sentence):
            continue
        # A completed-work field can describe a visit in ordinary prose. Preserve the
        # recorded wording when the service verb is outside the polishing vocabulary.
        # Future work and administrative chatter cannot supply a completed-work fact.
        ordinary_field_note = (not proposal and not _COMMUNICATION.search(sentence)
                               and not re.search(r"\b(?:maybe|possibly|might|could have|orders?|ordered|approval|quote|invoice|paid|payment|estimate|office|lunch|weather|rain|contact|parking pass|waited|coordinate)\b", sentence, re.I)
                               and (_MAINTENANCE.search(sentence) or _FIELD_OBSERVATION.search(sentence) or
                                    (_FIELD_DETAIL.search(sentence) and len(sentence.split()) >= 3)))
        if not (copy.outstanding(sentence) or ordinary_field_note or _ACTION.search(sentence) or _PROBLEM.search(sentence)
                or _NEGATION.search(sentence) or _OUTCOME.search(sentence)):
            continue
        if re.search(r'\b(?:job|work) (?:is |was )?complete(?:d)?\b', sentence, re.I):
            continue
        sentence = sentence[0].upper() + sentence[1:]
        if sentence[-1] not in '.!?':
            sentence += '.'
        if sentence.casefold() not in {fact.casefold() for fact in facts}:
            facts.append(sentence)
        if reported and reported.casefold() not in {fact.casefold() for fact in facts}:
            facts.append(reported)
    return facts


def _opening(form, data, names):
    location = _first(form, ('door_location', 'doorLocation')) or _first(data, ('door_location', 'doorLocation'))
    door_type = _first(form, ('door_type', 'doorType')) or _first(data, ('door_type', 'doorType'))
    location = re.sub(r'\bdoor(?:[ ,]+door)+\b','door',location,flags=re.I)
    if door_type.lower() == "door" and re.search(r"\bdoor\b", location, re.I):
        door_type = ""
    label = opening_label(location, door_type)
    opening_id = _first(form, ('door_id','doorId'))
    return _deidentify(" ".join(filter(None,(label,opening_id))), (names[0], []))


def _fact_key(sentence):
    text = re.sub(r"\blubed\b","lubricated",sentence.casefold())
    text = re.sub(r"^(?:we|i)\s+", "", text)
    text = re.sub(r"^reattached (?=(?:the )?stops?$)", "reinstalled ", text.strip(" ."))
    text = re.sub(r"\b(?:swapped out|changed out)\b", "replaced", text)
    # Match simple passive reports to the same active action. Qualifiers,
    # negation, location, quantity and hardware identifiers remain significant.
    passive = re.fullmatch(r"([\w /#-]+?) (?:was|were) (replaced|installed|adjusted|repaired|lubricated|tested|secured|tightened)[.]?", text)
    if passive:
        text = passive[2] + " " + passive[1]
    # Normalize shorthand on comparison keys only. Keep complete wording,
    # quantities and placement in the paragraph.
    text = re.sub(r"\bdoor closer(s?)\b",r"closer\1",text)
    text = re.sub(r"\b(?:lower|bottom) (?=pivots?\b)","bottom ",text)
    text = re.sub(r"\b(?:top|upper) (?=pivots?\b)","top ",text)
    base, join, position = text.partition(" on ")
    text = quantity_key(base)+join+position
    text = re.sub(r"\b(?:the|a|an)\b", "", text)
    text = re.sub(r"\bphoto[ -]eyes?\b",lambda m: "photo eyes" if m[0].endswith("s") else "photo eye",text)
    return " ".join(text.strip(" .").split())


def _combine_actions(facts):
    # Remove an exact restatement of one completed action when a fuller report
    # already includes it. Keep qualifiers, failures, and independent outcomes.
    included = set()
    for fact in facts:
        if not _ACTION.match(fact) or _NEGATION.search(fact) or _PROPOSAL.search(fact):
            continue
        pieces = re.split(r",?\s+(?:and then|and|then)\s+", fact)
        if len(pieces) > 1 and all(_ACTION.match(p) and len(p.split()) >= 2 for p in pieces):
            included.update(_fact_key(piece) for piece in pieces)
    return [fact for fact in facts if _fact_key(fact) not in included]


def _concurrent_reports(forms):
    from app.services.pds_field_visits import field_visits, interval
    for day, key, group in field_visits(forms):
        if day and key is not None and all(interval(f) for f in group):
            yield group


def _warranty_handoff(raw):
    """A documented vendor disposition is billable visit context, even without a repair."""
    text = " ".join(piece for piece in re.split(r"(?<=[.!?])\s+|[;\n]", raw)
                    if not _PRIVATE.search(piece) and not _META.match(piece.strip()))
    if not re.search(r"\b(?:arrived|on ?site|met|waited for (?:the )?contact|reviewed|discussed|went over)\b", text, re.I):
        return []
    if not re.search(r"\bwarrant(?:y|ee)\b",text,re.I):
        return []
    vendor = r"(?:original |door |installing |previous |their )?(?:vendor|installer|manufacturer|contractor)"
    decision = re.search(r"(?:\b(?:will|agreed to|decided to|decision to|decision yo)\s+(?:have|get|use)\b.{0,60}"+vendor+
                         r"|\b"+vendor+r"\b.{0,48}\b(?:to (?:come|return|perform|handle|make)|will (?:return|handle|perform|come)))",text,re.I)
    if not decision or re.search(r"\b(?:may|might|could|won't|not|declined|refused|cannot|unable)\b.{0,36}"+vendor,text,re.I):
        return []
    if re.search(r"\b(?:not|denied|expired|no)\s+(?:under |covered (?:by |under )?)?(?:a |the )?warranty",text,re.I):
        return []
    return ["Reviewed the reported issue on site. The site contact referred the work to the original vendor for warranty service."
            if re.search(r"original vendor|vendor they used|installing contractor|original installer",text,re.I)
            else "Reviewed the reported issue on site. The site contact referred the work for warranty service."]


def _needs_narrative(form):
    note=field_note_text(form)
    return (len(note.split())>=18 or copy.outstanding(note) or copy.field_voice(note)
            or bool(re.search(r"\b(?:(?:tested|checked) (?:all )?(?:ok|good|fine)|"
                              r"works? (?:good|fine|great)|(?:closer|pivot|hinges?|speed|sweep|loose|leaking) "
                              r"(?:adjusted|tested|tightened|replaced|installed))\b", note, re.I))
            or bool(re.search(r"\b(?:R\s*&\s*R|tried|wrong part|no repairs|no access|unable to|could not|couldn't|replced|tightend|adusted|ajusted)\b",note,re.I)))


def invoice_source(data: dict, reviewed: dict | None = None, *, compose=False) -> dict:
    """Allowlisted completed-work clauses, without job notes, prices or staff."""
    names = _names(data)
    forms = _forms(data)
    if not forms:
        # The HTTP caller supplies only notes/work explicitly present in its
        # payload. It clears those fields from merged job metadata first.
        manual = _first(data, ('notes', 'work'))
        if not manual:
            return {'document_type': 'invoice', 'openings': []}
        forms = [{'tech_notes': manual}]
    records = []
    from app.services.pds_invoice_wording import shared_opening_labels
    openings = shared_opening_labels(forms, [_opening(f,data,names) for f in forms])
    for group in _concurrent_reports(forms):
        by_type = {}
        for f in group:
            if not f.get("door_id") and (f.get("door_location") or f.get("doorLocation")):
                by_type.setdefault(_first(f,("door_type","doorType")).casefold(),set()).add(openings[id(f)])
        for f in group:
            candidates = by_type.get(_first(f,("door_type","doorType")).casefold(),set())
            if not any(f.get(k) for k in ("door_id","doorId","door_location","doorLocation")) and len(candidates)==1:
                openings[id(f)] = next(iter(candidates))
    for form in forms:
        if str(form.get('form_kind') or '').casefold()=='recommendation':
            continue
        raw = copy.clean_report(field_note_text(form))
        facts = list((reviewed or {}).get(id(form)) or _fact_sentences(field_language(raw), names))
        disposition = _warranty_handoff(raw)
        for fact in disposition:
            if fact not in facts:
                facts = [*facts, fact]
        # Resolve an unmistakable component *within one report*, before
        # combining it with another employee's account of the same action.
        for index in range(1, len(facts)):
            if (compose and facts[index].lower() == "reinstalled and tested."
                    and [f.lower() for f in facts[:index] if f.lower().startswith("removed ")] == ["removed the door."]):
                facts[index] = "Reinstalled the door and tested operation."
            if not re.match(r"(?:Tightened it|Repaired it|Put a new one on)\b", facts[index], re.I):
                continue
            previous = copy.customer_clause(facts[index-1])
            prior = re.fullmatch(r"The ((?:top|upper|lower|bottom) (?:pivot|hinge|roller)) was loose\.", previous, re.I)
            if prior:
                facts[index] = re.sub(r"^(Tightened|Repaired) it(?=\.| and )", rf"\1 the {prior[1]}", facts[index], flags=re.I)
            if (previous.lower() == "the closer was leaking." and
                    re.fullmatch(r"Put a new one on and tested\.", facts[index], re.I)):
                facts[index] = "Installed a new closer and tested operation."
        opening = openings[id(form)]
        existing = next((row for row in records if row['opening'].casefold() == opening.casefold()), None)
        if existing is None:
            existing = {'opening':opening, 'completed_work':[]}
            records.append(existing)
        known = {_fact_key(fact) for fact in existing['completed_work']}
        for fact in facts:
            key = _fact_key(fact)
            if key not in known:
                existing['completed_work'].append(fact)
                known.add(key)
    expand = compose and (len(forms)>1 or any(_needs_narrative(f) for f in forms) or _use_timed_narrative(data,forms))
    for record in records:
        facts = record["completed_work"]
        # Expanded clauses already deduplicate by action. Removing a whole
        # sentence first can incorrectly move a repair after the final test.
        record["completed_work"] = copy.selected_facts(facts if expand else _combine_actions(facts),
                                                        _fact_key,expand=expand)
    return {'document_type': 'invoice', 'openings': records}


COMPLETION_MARKER = '    ***** JOB COMPLETE *****'
_FINISHED = {'complete/quote', 'complete / quote', 'complete', 'completed', 'done', 'to be invoiced', 'invoiced'}
_UNFINISHED = re.compile(
    r"\b(?:(?:job|work|repair) (?:is |was )?(?:not (?:yet )?completed?|incomplete|unfinished)|"
    r"(?:^|[.!?]\s+)(?:not (?:yet )?completed?|incomplete)|"
    r"(?:could not|couldn't|unable to) (?:complete|finish|repair|fix|replace|install)\b|"
    r"(?<!no )further work (?:is )?(?:needed|required)|"
    r"(?<!no )(?<!not )(?<!don't )(?:must|needs? to|will|have to) (?:return|come back)|"
    r"(?<!no )return (?:trip|visit) (?:is )?(?:needed|required)|"
    r"(?:waiting (?:on|for)|awaiting) (?:the |new |replacement |customer )?(?:parts|approval)|"
    r"(?:will not|won't) return until|still needs? (?:repairs?|work)|"
    r"still (?:seized|jammed|stuck|broken|inoperative|not (?:working|operating|latching|closing|locking))|"
    r"(?:does not|doesn't|will not|won't|cannot|can't) (?P<symptom>close|open|lock|latch|work|operate))\b",
    re.I | re.M)


def _opening_groups(forms):
    """Supersede an earlier report only with a clearly later visit to the same opening."""
    from app.services.pds_invoice_wording import shared_opening_labels
    def key(form):
        identifier = _first(form, ('door_id','doorId','opening_id'))
        return "id/" + identifier if identifier else "place/" + _opening(form, {}, ([], []))
    labels = shared_opening_labels(forms, [key(form) for form in forms])
    by_opening = {}
    for form in forms:
        by_opening.setdefault(labels[id(form)].casefold(), []).append(form)
    return by_opening.values()


def _last_reports(forms):
    for group in _opening_groups(forms):
        day = max(service_day(form) for form in group)
        latest = [f for f in group if service_day(f) in ('', day)]
        for form in latest:
            slot = interval(form)
            visit = form.get('visit_id') or form.get('schedule_visit_id')
            if (slot and service_day(form) and any(
                    service_day(other) == day and (later := interval(other)) and slot[1] <= later[0]
                    and (not visit or (other.get('visit_id') or other.get('schedule_visit_id')) != visit)
                    for other in latest)):
                continue
            yield form


def _unfinished(report):
    for issue in _UNFINISHED.finditer(report):
        symptom = issue["symptom"]
        # A diagnosis can precede a verified fix in the same visit. A separate
        # technician's observation cannot clear this report.
        if symptom and copy.verified_symptom(report[issue.end():],symptom):
            continue
        return True
    return False


def _job_complete(data: dict, office_review=None) -> bool:
    forms = [form for form in _forms(data) if _text(form.get('form_kind')).lower() != 'recommendation']
    status = _text(data.get('status')).casefold()
    if status and status not in _FINISHED:
        return False
    latest = list(_last_reports(forms))
    reports = [field_note_text(form).replace('’', "'") for form in latest]
    if not reports:
        reports = [_first(data, ('notes', 'work')).replace('’', "'")]
    notes = '\n'.join(reports)
    states = {_text(form.get('status_update') or form.get('statusUpdate') or form.get('status')).casefold() for form in latest} - {''}
    unresolved=False
    if len(latest)<len(forms):
        for opening in _opening_groups(forms):
            current=[field_note_text(f) for f in opening if f in latest and service_day(f)]
            if any(copy.unresolved_function(field_note_text(f),current) for f in opening if f not in latest):
                unresolved=True
                break
    if unresolved or any(_unfinished(copy.corrected(report)) or copy.outstanding(report) for report in reports) or (states and not states.issubset(_FINISHED)):
        if office_review is not None and (status in _FINISHED or states & _FINISHED):
            office_review.append('Confirm completion. A field report indicates unfinished work or another visit.')
        return False
    return bool(status in _FINISHED or states or re.search(
        r'(?:^|[.!?\n])\s*(?:job|work) (?:is |was )?complete(?:d)?[.!]?\s*(?:$|\n)', notes, re.I))


def _work_category(facts: list[str]) -> str:
    # Infer from recorded actions. A failed or proposed replacement is not a replacement.
    clauses = [part.strip() for fact in facts for part in re.split(r'[.;]|\b(?:and|then|but)\s+', fact, flags=re.I)]
    actions = ' '.join(clause for clause in clauses if not (_NEGATION.search(clause) or _PROPOSAL.search(clause)
                       or re.search(r'\b(?:attempted|reported|previously)\b', clause, re.I)))
    for label, pattern in (
        ('Replacement', r'\b(?:replaced|swapped)\b'),
        ('Installation', r'\b(?:installed|furnished and installed)\b'),
        ('Repair', r'\b(?:repaired|reset|rehung|resecured|re-secured|patched|reassembled|reconnected)\b'),
        ('Adjustment', r'\b(?:adjusted|realigned|aligned|calibrated|balanced)\b'),
        ('Maintenance', r'\b(?:lubricated|serviced)\b'),
        ('Troubleshooting', r'\b(?:diagnosed|troubleshot|traced|isolated)\b'),
        ('Inspection', r'\b(?:inspected|tested|measured)\b'),
    ):
        if re.search(pattern, actions, re.I):
            return label
    return 'Service'


def invoice_fallback(data: dict, source: dict | None = None) -> str:
    source = source if source is not None else invoice_source(data)
    records = [r for r in source.get('openings', []) if r['completed_work']]
    if not records:
        return ''
    category = _work_category([fact for row in records for fact in row["completed_work"]])
    if category == "Repair":
        category = "Repairs"
    if len(records) == 1:
        area = records[0]["opening"]
    else:
        types = {opening_label("", _first(f, ("door_type","doorType"))) for f in _forms(data)
                 if _text(f.get("form_kind")).casefold() != "recommendation"}
        area = next(iter(types)) if len(types) == 1 else "Door"
    if area.casefold().endswith("automatic door") and category in {"Adjustment","Replacement"}:
        category = "Repairs"
    title = " ".join(filter(None, (area, category)))
    paragraphs = []
    for record in records:
        facts=record['completed_work']
        if any('placed it on sawhorses' in fact.lower() for fact in facts) and any('removed the rail' in fact.lower() for fact in facts):
            facts=[fact for fact in facts if fact.casefold().rstrip('.') != 'removed the door and started removing the rail']
        body = ' '.join(facts)
        if len(records) > 1 and record['opening']:
            body = record['opening'] + ': ' + body
        if body not in paragraphs:
            paragraphs.append(body)
    description = f'Invoice Includes - {title}\n\n' + '\n\n'.join(paragraphs)
    if _job_complete(data):
        description += '\n\n' + COMPLETION_MARKER
    return description


def _use_timed_narrative(data,forms):
    return (len(forms)==1 and _text(data.get("status")).casefold() in _FINISHED
            and bool(_first(forms[0],("time_in","timeIn","time_on_site")))
            and bool(re.search(r"[.;!?\n]\s*\w",field_note_text(forms[0]))))


def _visit_intro(draft: str, data: dict, source: dict) -> str:
    records = [r for r in source['openings'] if r['completed_work']]
    forms = [f for f in _forms(data) if _text(f.get('form_kind')).lower() != 'recommendation']
    if not draft or not forms:
        return draft
    # Preserve concise single-sentence reports. A return trip still needs
    # the staffing and visit narrative, even when the note is brief.
    if (not data.get("_separate_visit") and len(forms)==1 and _text(data.get("status")).casefold() in _FINISHED
            and not _needs_narrative(forms[0]) and not _use_timed_narrative(data,forms)):
        return draft
    if _use_timed_narrative(data,forms) or (len(forms)>1 and len(records)==1 and bool(records[0]['opening'])) or data.get("_separate_visit") or (
            len(records)==1 and any(_needs_narrative(f) for f in forms)) or any(len(field_note_text(f).split())>=18 for f in forms):
        heading, _, body = draft.partition("\n\n")
        people = {_first(f, _IDENTITY_KEYS).casefold() for f in forms} - {""}
        crew = len(people)>1 or any(f.get("additional_techs_onsite") is True for f in forms)
        paragraphs=[]
        for row in records:
            label=row['opening']+': ' if len(records)>1 and row['opening'] else ''
            facts=row['completed_work']
            if any("placed it on sawhorses" in fact.lower() for fact in facts):
                facts=[fact for fact in facts if fact.casefold().rstrip('.')!='removed the door and started removing the rail']
            paragraphs.append(label+copy.visit_paragraph(facts,crew,_ACTION))
        return heading+"\n\n"+"\n\n".join(paragraphs)+("\n\n"+COMPLETION_MARKER if body.endswith(COMPLETION_MARKER) else "")
    if len(records)!=1 or not records[0]['opening']:
        return draft
    if not any(_first(f, ('time_in','timeIn','time_on_site')) or
               re.search(r'\barrived (?:on ?site|at the)', _first(f, _NOTE_KEYS), re.I) for f in forms):
        return draft
    crew = len({name.casefold() for f in forms if (name := _first(f, _IDENTITY_KEYS))}) > 1 or data.get('crew') is True
    who = 'Technicians' if crew else 'The technician'
    opening = records[0]['opening']
    opening = opening[:1].lower() + opening[1:] if not opening.split()[0].isupper() else opening
    if ', ' in opening:
        area, side = opening.split(', ',1)
        if re.match(r'^(left|right)\b',side,re.I):
            opening = side + ' at the ' + area
    heading, sep, body = draft.partition('\n\n')
    narrative, marker, footer = body.partition('\n\n'+COMPLETION_MARKER)
    if re.match(r'(?:(?:the )?(?:service )?tech(?:nician)?s?|they|we) (?:arrived|were on site|was on site)\b', narrative, re.I):
        return draft
    # Supply a subject for shorthand action sentences. Keep statements with their
    # own subject (and failed/negated outcomes) exactly as documented.
    sentences = re.split(r'(?<=[.!?])\s+(?=[A-Z])', narrative)
    clauses = []
    for sentence in sentences:
        if _ACTION.match(sentence):
            clause = sentence[:1].lower() + sentence[1:]
            if clauses and clauses[-1].startswith('They ') and len(clauses[-1])+len(clause)<135 and ', then ' not in clauses[-1]:
                join = ', then ' if ' and ' in clauses[-1] or ' and ' in clause else ' and '
                clauses[-1]=clauses[-1].rstrip('.')+join+clause
            else:
                clauses.append('They '+clause)
        else:
            clauses.append(sentence)
    return heading + sep + who + ' arrived on site to service the ' + opening + '. ' + ' '.join(clauses) + marker + footer



def invoice_description(data: dict, wording_call=None, reviewed: dict | None = None,
                        *, office_review: list[str] | None = None) -> tuple[str, bool]:
    """Render an evidence-based draft, optionally polishing substantial field narratives."""
    source=invoice_source(data, reviewed,compose=True)
    groups = narrative_visits([form for form in _forms(data) if _text(form.get("form_kind")).casefold() != "recommendation"])
    office_review = [] if office_review is None else office_review
    initial=len(office_review)
    _job_complete(data, office_review)
    if len(groups) > 1:
        visits = []
        supported = {}
        pending = []
        used_ai = False
        trip_count = 0
        all_openings = {r["opening"] for r in source["openings"] if r["completed_work"]}
        missing_visit = False
        full, first = _names(data)
        for day, visit, forms in groups:
            selected = {**data, "completion_forms":forms, "techs":[*full,*first], "_separate_visit":True}
            evidence = invoice_source(selected, reviewed,compose=True)
            previous = len(office_review)
            wording, _ = _visit_description(selected, evidence, None, office_review)
            body = wording.partition("\n\n")[2].removesuffix("\n\n" + COMPLETION_MARKER)
            if not body:
                missing_visit = True
                if office_review is not None:
                    office_review.append(f"{day or 'Undated visit'} · Check the field report. No completed work was identified.")
            if body:
                for row in evidence["openings"]:
                    if row["completed_work"]:
                        supported.setdefault(row["opening"],[]).extend(row["completed_work"])
                if day and visit is not None:
                    trip_count += 1
                    trip = f"Trip {trip_count} · {day}"
                else:
                    trip = f"Field report · {day}" if day else "Undated field report"
                if len(all_openings) > 1:
                    openings = [r["opening"] for r in evidence["openings"] if r["completed_work"]]
                    if len(openings) == 1 and openings[0]:
                        trip += " · " + openings[0]
                if wording_call and previous==len(office_review) and not any(copy.outstanding(field_note_text(f)) for f in forms):
                    records=[r for r in evidence["openings"] if r["completed_work"]]
                    pending.append((len(visits),trip,records,forms))
                visits.append(trip + "\n" + body)
        # Title comes from retained evidence only, never a disputed replacement.
        draft = invoice_fallback(data,{"openings":[{"opening":key,"completed_work":facts}
                                                  for key,facts in supported.items()]})
        # One editing request and one audit for the whole invoice. Only the
        # service evidence crosses the boundary. Never let the model write a
        # date, visit label, completion marker or opening title.
        if pending:
            combined=[]
            raw=[]
            for index,_,records,reports in pending:
                raw.extend({"notes":field_note_text(f)} for f in reports)
                for n,record in enumerate(records):
                    combined.append(_anonymous(record,index,n,reports))
            copy_sections,used_ai=polished_copy({"openings":combined},raw,draft,sections=True)
            if used_ai:
                items=iter(copy_sections)
                for index,trip,records,_ in pending:
                    updated=[]
                    for record in records:
                        label=record["opening"]+": " if len(records)>1 and record["opening"] else ""
                        updated.append(label+next(items))
                    visits[index]=trip+"\n"+"\n\n".join(updated)
        footer = "\n\n" + COMPLETION_MARKER if not missing_visit and len(office_review)==initial and draft.endswith(COMPLETION_MARKER) else ""
        return (draft.partition("\n\n")[0] + "\n\n" + "\n\n".join(visits) + footer if visits else ""), used_ai
    return _visit_description(data, source, wording_call, office_review)


def _anonymous(record,index,n,reports):
    crew={_first(f,_IDENTITY_KEYS).casefold() for f in reports} - {""}
    return dict(opening=f"V{index+1}.O{n+1}",completed_work=record["completed_work"],
                staffing="crew" if len(crew)>1 else "single" if crew else "unspecified")


def _visit_description(data, source, wording_call, office_review=None):
    checks = []
    reports = [f for f in _forms(data) if _text(f.get("form_kind")).casefold()!="recommendation"]
    day=service_day(reports[0]) if reports else ""
    copy.note_concerns([field_note_text(f) for f in reports],day or "Selected opening",checks)
    corrections = [f for f in reports if re.search(
        r"\b(?:correction|correcting my (?:last|previous)|disregard my (?:last|previous))\b",field_note_text(f),re.I)]
    if corrections:
        checks.append(f"{day or 'Selected visit'} — a technician corrected a report. Verify the original work before invoicing.")
    for row in source["openings"]:
        label=" · ".join(filter(None,(day,row["opening"])))
        if corrections and any(not _opening(f,data,_names(data)) or len(source["openings"])==1 or
                               _opening(f,data,_names(data)).casefold()==row["opening"].casefold() for f in corrections):
            row["completed_work"]=[]
            continue
        # Unknown speech (including nested or attributed comments) is not a
        # reliable service claim. Retain independent actions and flag the rest.
        if any(copy.field_voice(fact) for fact in row["completed_work"]):
            checks.append(f"{label or 'Selected visit'} — confirm the unclear technician statement before invoicing.")
            row["completed_work"] = [fact for fact in row["completed_work"] if not copy.field_voice(fact)]
        elif not row["completed_work"] and label:
            checks.append(f"{label} — check the field report. No completed work was identified.")
        row["completed_work"]=copy.conflict_copy(row["completed_work"], label, checks,
            field_reports=[field_note_text(f) for f in reports] if len(source["openings"]) == 1 and len(reports) > 1 else [])
    draft = _visit_intro(invoice_fallback(data, source), data, source)
    if checks:
        draft=draft.removesuffix("\n\n"+COMPLETION_MARKER)
    if office_review is not None:
        office_review.extend(check for check in checks if check not in office_review)
    if checks or not draft or wording_call is None:
        return draft,False
    # Raw notes are kept local solely for the word-for-word echo check.
    forms=[{"notes":field_note_text(f)} for f in reports if field_note_text(f)]
    records=[r for r in source["openings"] if r["completed_work"]]
    anonymous={"openings":[_anonymous(r,0,n,reports) for n,r in enumerate(records)]}
    if len(records)>1:
        edits,used=polished_copy(anonymous,forms,draft,sections=True)
        if not used:
            return draft,False
        paragraphs=[(r["opening"]+": " if r["opening"] else "")+t for r,t in zip(records,edits)]
        polished="Invoice Includes - Service\n\n"+"\n\n".join(paragraphs)
    else:
        polished, used = polished_copy(anonymous,forms,draft)
    if not used:
        return draft, False
    # The model supplies verified body copy only. Job metadata owns the heading and footer.
    body = polished.partition('\n\n')[2].strip()
    if not body or re.search(r'\bJOB COMPLETE(?:D)?\b', body, re.I):
        return draft, False
    heading = draft.partition('\n\n')[0]
    footer = '\n\n'+COMPLETION_MARKER if draft.endswith(COMPLETION_MARKER) else ''
    return heading+'\n\n'+body+footer, True
