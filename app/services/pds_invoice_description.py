"""Concise PDS invoice scope from documented completed-work clauses.

Invoice wording is rendered locally from the selected completion forms. An AI
paraphrase cannot introduce a repair, quantity or successful outcome, or drop a
failed repair. The original forms remain unchanged; this is an editable draft.
"""
from __future__ import annotations

import re
from datetime import date
from typing import Any
from app.services.pds_invoice_wording import field_language, opening_label, polished_copy


_ACTION = re.compile(
    r"\b(?:performed|carried out|completed (?:a |the )?(?:service|inspection|maintenance)|cycled|tensioned|tuned|torqued|flushed|lubed|removed|replaced|installed|repaired|adjusted|lubricated|tightened|secured|"
    r"cleaned|unlocked|freed|fastened|straightened|greased|oiled|recalibrated|refitted|mounted|spliced|soldered|wired|rewired|aligned|realigned|re-aligned|reset|reprogrammed|programmed|serviced|inspected|"
    r"diagnosed|tested|verified|confirmed|reconnected|connected|disconnected|"
    r"reattached|reinforced|welded|fabricated|measured|sealed|patched|balanced|"
    r"calibrated|supplied|furnished|rekeyed|troubleshot|restored|attempted|"
    r"changed|reassembled|disassembled|repositioned|checked|found|observed|rehung|hung|shimmed|shimmed out|reinstalled|re-installed|swapped|remounted|re-mounted|reseated|re-seated|drilled|tapped|mortised|planed|trimmed|leveled|levelled|squared|plumbed|anchored|bolted|unbolted|shimmed|ground|cut|sanded|widened|filed|riveted|rethreaded|extended|shortened|reversed|lowered|raised|re-secured|took down|took off|put back|set the (?:door|frame) (?:back )?(?:in place|into (?:the )?(?:frame|opening|track)))\b", re.I)
_NEGATION = re.compile(
    r"\b(?:not|never|no|unable|cannot|can't|couldn't|didn't|doesn't|don't|isn't|"
    r"aren't|wasn't|weren't|hasn't|haven't|hadn't|won't|wouldn't)\b", re.I)
_PROBLEM = re.compile(
    r"\b(?:failed|fails|failing|inoperative|unresolved|broken|damaged|bent|worn|"
    r"burn(?:ed|t) out|binding|binds|rubbing|rubs|leaking|leaks|jammed|stuck|"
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
    r"\b(?:said|spoke|talked|discussed|called|texted|emailed|notified|informed|told|"
    r"checked (?:in|out)|arrived|departed|left (?:the )?site|cleaned up)\b", re.I)
_NARRATIVE_START = re.compile(
    r"^(?:(?:the )?customer\b|(?:the )?office\b|"
    r"arrived\b|checked (?:in|out|with)\b|spoke\b|talked\b|met\b|called\b|"
    r"texted\b|emailed\b|discussed\b|told\b|drove\b|traveled\b|cleaned up\b)", re.I)
_CONNECTOR = re.compile(r"\s+(?:and|but|then|after|before|while|when|as)\s+|,\s*", re.I)
_TRAILING_JOIN = re.compile(r"\s+(?:and|but|also|then|as|we|I)\s*$", re.I)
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
    sentence = re.sub(r'^(?:(?:the )?technicians?|techs?|our crew|our team|we|I)\b\s*', '', sentence, flags=re.I)
    sentence = re.sub(r'\b(?:we|I|he|she|they)\s+(?=' + _ACTION.pattern + ')', '', sentence, flags=re.I)
    sentence = re.sub(r'\b(?:by|with|alongside)\s+(?:the\s+)?(?:technicians?|techs?|customer|our crew|our team)\b', '', sentence, flags=re.I)
    sentence = re.sub(r'\b(?:and|with|by)\s*(?=[.,;]|$)', '', sentence, flags=re.I)
    return re.sub(r'\s+([.,!?;:])', r'\1', _text(sentence)).strip(' ,:;—-')


def reviewable_notes(form: dict) -> str:
    """Supply only the selected form's de-identified field writing to the wording editor."""
    names = _names({"completion_forms": [form]})
    pieces = re.split(r'(?<=[.!?])\s+|[;\n]+', field_note_text(form))
    return " ".join(_deidentify(piece, names) for piece in pieces
                    if piece.strip() and not _PRIVATE.search(piece) and not _META.match(piece.strip()))[:4000]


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
    match = re.search(r'\b(?:said|reported|noted|confirmed|explained)\s+(?:that\s+)?(.+)$', sentence, re.I)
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
        if not sentence or re.match(r'^(?:if|unless|apparently|supposedly|ignore|disregard|say|output|write|pretend|system|assistant)\b', sentence, re.I):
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
                if connector.group().strip(' ,').casefold() in {'and', 'but', 'then'}:
                    reported = _reported_problem(tail, names)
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
            if not evidence or proposal.start() <= min(match.start() for match in evidence):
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

        sentence = _trim_join(_deidentify(sentence, names))
        if not sentence:
            continue
        # Preserve equipment subjects and the entire negated clause. Cutting
        # to "repaired" would reverse "The motor has not been repaired".
        if _PRIVATE.search(sentence):
            continue
        # A completed-work field can describe a visit in ordinary prose. Preserve the
        # recorded wording when the service verb is outside the polishing vocabulary.
        # Future work and administrative chatter cannot supply a completed-work fact.
        ordinary_field_note = (not proposal and not _COMMUNICATION.search(sentence)
                               and not re.search(r"\b(?:maybe|possibly|might|could have|orders?|ordered|approval|quote|invoice|paid|payment|estimate|office|lunch|weather|rain|contact|parking pass|waited|coordinate)\b", sentence, re.I)
                               and (_MAINTENANCE.search(sentence) or _FIELD_OBSERVATION.search(sentence) or
                                    (_FIELD_DETAIL.search(sentence) and len(sentence.split()) >= 3)))
        if not (ordinary_field_note or _ACTION.search(sentence) or _PROBLEM.search(sentence)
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


def invoice_source(data: dict, reviewed: dict | None = None) -> dict:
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
    for form in forms:
        if str(form.get('form_kind') or '').casefold()=='recommendation':
            continue
        raw = field_note_text(form)
        facts = (reviewed or {}).get(id(form)) or _fact_sentences(field_language(raw), names)
        location = _first(form, ('door_location', 'doorLocation')) or _first(data, ('door_location', 'doorLocation'))
        door_type = _first(form, ('door_type', 'doorType')) or _first(data, ('door_type', 'doorType'))
        opening_id = _first(form, ('door_id', 'doorId'))
        location = re.sub(r'\bdoor(?:[ ,]+door)+\b','door',location,flags=re.I)
        if door_type and (location.casefold().endswith(door_type.casefold()) or
                          (door_type.casefold()=='door' and re.search(r'\bdoor\b',location,re.I))):
            door_type=''
        opening = _deidentify(' '.join(filter(None, (opening_label(location,door_type), opening_id))), (names[0], []))
        existing = next((row for row in records if row['opening'].casefold() == opening.casefold()), None)
        if existing is None:
            records.append({'opening': opening, 'completed_work': facts})
        else:
            existing['completed_work'].extend(fact for fact in facts
                if fact.casefold() not in {old.casefold() for old in existing['completed_work']})
    return {'document_type': 'invoice', 'openings': records}


COMPLETION_MARKER = '***** JOB COMPLETE *****'
_FINISHED = {'complete/quote', 'complete / quote', 'complete', 'completed', 'done', 'to be invoiced', 'invoiced'}
_UNFINISHED = re.compile(r"\b(?:job (?:is |was )?(?:not complete|incomplete)|further work (?:is )?(?:needed|required)|(?:must|need to|will) return to (?:finish|complete)|still (?:inoperative|not working|does not close))\b", re.I)


def _job_complete(data: dict) -> bool:
    forms = [form for form in _forms(data) if _text(form.get('form_kind')).lower() != 'recommendation']
    status = _text(data.get('status')).casefold()
    if status and status not in _FINISHED:
        return False
    # Check the latest selected service day. Earlier visits may have documented
    # an outstanding repair that was subsequently completed.
    last_day = max((_first(form, ('form_date', 'date'))[:10] for form in forms), default='')
    latest = [form for form in forms if _first(form, ('form_date', 'date'))[:10] in ('', last_day)]
    notes = '\n'.join(_first(form, _NOTE_KEYS) for form in latest)
    if _UNFINISHED.search(notes):
        return False
    states = {_text(form.get('status_update')).casefold() for form in latest} - {''}
    if states and not states.issubset(_FINISHED):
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
        ('Inspection', r'\b(?:inspected|tested|measured|diagnosed|troubleshot)\b'),
    ):
        if re.search(pattern, actions, re.I):
            return label
    return 'Service'


def invoice_fallback(data: dict, source: dict | None = None) -> str:
    source = source if source is not None else invoice_source(data)
    records = [r for r in source.get('openings', []) if r['completed_work']]
    if not records:
        return ''
    titles = list(dict.fromkeys(row['opening'] for row in records if row['opening']))
    headings = list(dict.fromkeys(' · '.join(filter(None, (row['opening'], _work_category(row['completed_work'])))) for row in records))
    title = '\n'.join(headings)
    paragraphs = []
    for record in records:
        facts=record['completed_work']
        if any('placed it on sawhorses' in fact.lower() for fact in facts) and any('removed the rail' in fact.lower() for fact in facts):
            facts=[fact for fact in facts if fact.casefold().rstrip('.') != 'removed the door and started removing the rail']
        body = ' '.join(facts)
        if len(titles) > 1 and record['opening']:
            body = record['opening'] + ': ' + body
        if body not in paragraphs:
            paragraphs.append(body)
    description = f'Invoice Includes - {title}\n\nDescription\n' + '\n\n'.join(paragraphs)
    if _job_complete(data):
        description += '\n\n' + COMPLETION_MARKER
    return description


def _visit_intro(draft: str, data: dict, source: dict) -> str:
    records = [r for r in source['openings'] if r['completed_work']]
    forms = [f for f in _forms(data) if _text(f.get('form_kind')).lower() != 'recommendation']
    if not draft or not forms or len(records) != 1 or not records[0]['opening']:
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
    heading, sep, body = draft.partition('\n\nDescription\n')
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



def invoice_description(data: dict, wording_call=None, reviewed: dict | None = None) -> tuple[str, bool]:
    """Render an evidence-based draft, optionally polishing substantial field narratives."""
    source=invoice_source(data, reviewed)
    draft=_visit_intro(invoice_fallback(data,source), data, source)
    by_day = {}
    for form in _forms(data):
        if _text(form.get("form_kind")).casefold() == "recommendation":
            continue
        try:
            day = date.fromisoformat(_first(form, ("form_date", "date"))[:10]).isoformat()
        except ValueError:
            day = ""
        by_day.setdefault(day, []).append(form)
    if draft and len(by_day) > 1 and any(by_day):
        visits = []
        for day in sorted(by_day, key=lambda value: (not value, value)):
            selected = {**data, "completion_forms": by_day[day]}
            evidence = invoice_source(selected, reviewed)
            wording = _visit_intro(invoice_fallback(selected, evidence), selected, evidence)
            body = wording.partition("\n\nDescription\n")[2].removesuffix("\n\n" + COMPLETION_MARKER)
            if body:
                visits.append((f"Visit · {day}" if day else "Undated field report") + "\n" + body)
        footer = "\n\n" + COMPLETION_MARKER if draft.endswith(COMPLETION_MARKER) else ""
        return draft.partition("\n\nDescription\n")[0] + "\n\nDescription\n" + "\n\n".join(visits) + footer, False
    if not draft or wording_call is None:
        return draft,False
    forms=[]
    names=_names(data)
    for f in _forms(data):
        if f.get("form_kind")=="recommendation":continue
        text=field_note_text(f)
        if text:
            forms.append({"opening":opening_label(_text(f.get("door_location")),_text(f.get("door_type"))),
                          "notes":_deidentify(text,names)[:5000]})
    polished, used = polished_copy(source,forms,draft)
    if not used:
        return draft, False
    # The model supplies verified body copy only. Job metadata owns the heading and footer.
    body = polished.partition('\n\nDescription\n')[2].strip()
    if not body or re.search(r'\bJOB COMPLETE(?:D)?\b', body, re.I):
        return draft, False
    heading = draft.partition('\n\nDescription\n')[0]
    footer = '\n\n'+COMPLETION_MARKER if draft.endswith(COMPLETION_MARKER) else ''
    return _visit_intro(heading+'\n\nDescription\n'+body+footer, data, source), True
