"""Read-only interpretation for the estimate editor. Never modify, approve or send a document."""
import re

from app.services.moses_office_documents import spoken_labor
from app.services.pds_estimate_replies import latest_response


REFERENCE = r"(?:(?:RE|EST-)\d{3,}|(?:estimate|quote|proposal)(?:\s*(?:number|no\.?|#)?\s*(?:RE|EST-)?\d{3,})?)"
CHANGE = (r"revise|change|swap|replace|remove|subtract|deduct|erase|drop|add|include|update|"
          r"take off|no longer need|increase|decrease|reduce|raise|lower|multiply|double|triple|set|adjust")
NUMBER = {word: i for i, word in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve".split())}
COUNT = r"(?:\d{1,3}|" + "|".join(NUMBER) + r")"
ALL = r"all (?:of )?(?:the |those |these |original )*parts"
HOLD = re.compile(
    r"\b(?:if|unless|pending|possibly|maybe|might|perhaps|either|or|about|around|roughly|approximately|"
    r"not|never|don['’]?t|wouldn['’]?t|shouldn['’]?t|except|without|instead|ignore|disregard|"
    r"cancel\w*|approved?|approval|accept(?:ed)?|sign(?:ed)?|proceed|send|submit|invoice|book|schedule|pay|discount|markup|budget|"
    r"rate|price|tax|credit|free|maximum|minimum|between|up to|as needed|at least)\b|"
    r"[$%~]|(?:^|\s)[+-]\d|\d\s*(?:[./–]|\s-\s)\s*\d|\b\d+-\d+\b|[½¼¾]", re.I)
LABOR = re.compile(r"\b(?:labor|hours?|hrs?|minutes?|mins?)\b", re.I)
POLITE = r"(?:(?:can|could|would|will) you |(?:i|we) (?:want|need|would like) (?:you )?to )?(?:please )?"


def revision_request(message):
    """Identify a revision even when its details need review. A revision is never approval."""
    text = " ".join(latest_response(message).split())
    if re.search(r'\b(?:create|start|build|make|add|prepare|write|draft|get|need|give|provide) (?:me )?(?:a |an |another |new )+'
                 r'(?:quote|estimate|proposal)\b|^(?:(?:can|could) you |please )?(?:quote|estimate) (?:to|for) ', text, re.I):
        return False
    if not re.search(rf'\b{REFERENCE}\b', text, re.I):
        return False
    # A request for an update on timing is not an instruction to change line items.
    if re.search(r'\b(?:an? |status )?update (?:on|regarding|about|for)\b', text, re.I):
        text = re.sub(r'\bupdate\b', '', text, flags=re.I)
    return bool(re.search(rf'\b(?:{CHANGE}|changes|revisions?|revised (?:estimate|quote|proposal))\b', text, re.I))


def _number(value):
    return int(value) if value.isascii() and value.isdigit() else NUMBER[value.lower()]


def _item(action, label, count=1, prior=None, direction=''):
    label = re.sub(r"^(?:of )?(?:the |our |my )?", "", label.strip(), flags=re.I).strip()
    if (not label or len(label) > 120 or not re.search(r"[a-z0-9]", label, re.I)
            or not 1 <= count <= 999 or prior is not None and prior < 1
            or re.search(rf"\b(?:or|and|but|then|all|by|from|qty|quantity|to|{CHANGE}|{REFERENCE})\b|[,;:?!]", label, re.I)
            or re.fullmatch(rf"{COUNT}|it|the|our|my|them|that|these|those|parts?|more|less|everything", label, re.I)):
        raise ValueError
    return dict(action=action, part=label, quantity=count, prior=prior, direction=direction)


def _counted(label):
    label = re.sub(r"^(?:the |our |my )", "", label, flags=re.I)
    label = re.sub(r"^\((\d{1,3})[x×]?\) +", r"\1 ", label, flags=re.I)
    if re.match(r"^an? ", label, re.I):
        return 1, label.split(' ', 1)[1]
    trailing = re.fullmatch(r"(.+?) +[x×] *(\d{1,3})", label, re.I)
    if trailing:
        if re.match(rf"^{COUNT} ", trailing[1], re.I):
            raise ValueError
        return int(trailing[2]), trailing[1]
    match = re.fullmatch(rf"(?:(?:qty|quantity)[: ]+)?({COUNT})(?:\s*[x×])?\s+"
                         r"(?:(?:more|additional|extra) )?(.+)", label, re.I)
    if match:
        return _number(match[1]), match[2]
    if re.match(r"^(?:\d{4,} |[0-9]+[x×]\d|\d+\.\d+ |[-+]\d|\(\d+)", label):
        raise ValueError
    return None, label


def _clause(text):
    """Parse an entire operation. Leave ambiguous changes and free-form text to the office."""
    text = re.sub(r"^(?:please |also |then )+", "", text.strip(), flags=re.I)
    if LABOR.search(text):
        value = re.fullmatch(r"(?:set|change|update|adjust|make) (?:the )?(?:(?:total )?labor(?: hours?)? to |"
                             r"(?:total )?hours? to )(.+)", text, re.I)
        if not value:
            raise ValueError
        duration = value[1]
        if re.fullmatch(COUNT, duration, re.I):
            duration += ' hours'
        if not re.fullmatch(r"(?:\d+(?:\.\d+)?|one|two|three|four|five|six|seven|eight|nine|ten)"
                            r"(?: and a half)? (?:hours?|hrs?|minutes?|mins?)", duration, re.I):
            raise ValueError
        hours, unclear = spoken_labor(duration)
        if unclear or hours is None or not 0 < hours <= 999:
            raise ValueError
        return [], hours

    text = re.sub(r"\b(?:quantity|qty|count|amount)(?: of| for| on)? +", "", text, flags=re.I)
    text = re.sub(r" +(?:quantity|qty|count)\b", "", text, flags=re.I)
    scale = re.fullmatch(r"(double|triple) (.+)", text, re.I)
    if scale:
        return [_item('multiply', scale[2], 2 if scale[1].lower() == 'double' else 3)], None
    change = re.fullmatch(
        rf"(increase|raise|reduce|decrease|lower|multiply|change|set|update|adjust|make) (.+?) "
        rf"(?:from ({COUNT}) )?(by|to|[x×]) ({COUNT})(?: times| units?)?", text, re.I)
    if change:
        verb, item, old, mode, amount = change.groups()
        verb, mode = verb.lower(), mode.lower()
        direction = ('up' if verb in ('increase', 'raise') else
                     'down' if verb in ('decrease', 'reduce', 'lower') else '')
        if mode == 'to' and verb != 'multiply':
            action = 'set'
            if old and ((direction == 'up' and _number(amount) <= _number(old)) or
                        (direction == 'down' and _number(amount) >= _number(old))):
                raise ValueError
        elif verb == 'multiply' and mode != 'to' and _number(amount)>1:
            action = 'multiply'
        elif mode == 'by' and direction:
            action = 'increase' if direction == 'up' else 'subtract'
        else:
            raise ValueError
        return [_item(action, item, _number(amount), _number(old) if old else None, direction)], None
    swap = re.fullmatch(r"(?:replace|swap|change) (.+?) (?:with|for|to) (.+)", text, re.I)
    if swap:
        old, new = swap.groups()
        if re.fullmatch(COUNT, new, re.I):
            raise ValueError
        return _clause('remove '+old)[0] + _clause('add '+new)[0], None
    edit = re.fullmatch(r"(add|include|remove|subtract|deduct|drop|erase|take off|no longer need) (.+)", text, re.I)
    if not edit:
        raise ValueError
    verb, item = edit[1].lower(), edit[2]
    if re.fullmatch(ALL, item, re.I) and verb in ('remove', 'drop', 'erase', 'take off'):
        return [dict(action='remove_all', part='', quantity=0, prior=None, direction='')], None
    count, label = _counted(item)
    if verb in ('add','include'):
        return [_item('add', label, 1 if count is None else count)], None
    if count is None and verb in ('subtract','deduct'):
        raise ValueError
    return [_item('remove' if count is None else 'subtract', label, 1 if count is None else count)], None


def plan(message):
    """Produce one complete, deterministic proposal or a clarification, never a partial revision."""
    text = " ".join(latest_response(message).split()).strip(" .!?")
    refs = set(re.findall(r"\b(?:RE|EST-)\d{3,}\b", text.upper()))
    refs.update('RE'+n for n in re.findall(
        r"\b(?:estimate|quote|proposal)\s*(?:number|no\.?|#)?\s*(\d{3,})\b", text, re.I))
    result = dict(add='', remove='', all_parts=False, quantity=1, hours=None,
                  operations=[], review=[], reference=next(iter(refs)) if len(refs) == 1 else '')
    # An editor request can omit the estimate number. Never select a different one automatically.
    if not text or len(message) > 1200 or len(refs) > 1 or HOLD.search(re.sub(r'\b\d+\.\d+ (?=hours?|hrs?)', '', text, flags=re.I)):
        result['review'] = ['Confirm the estimate, exact parts and quantities. Leave conditions and approvals for separate review.']
        return result
    text = re.sub(r"^(?:hi|hello|hey)(?: [a-z'-]+)?[,!]\s*", "", text, flags=re.I)
    text = re.sub(rf"^{POLITE}(?:(?:revise|change|update|adjust|on|for|in) )?"
                  rf"(?:(?:my|the|our|this|existing|saved) )*{REFERENCE}\b(?:\s+(?:to|changes?|and)\b)?[ .,:–-]*", "", text, flags=re.I)
    text = re.sub(rf"^{POLITE}", "", text, flags=re.I)
    text = re.sub(rf"\s+(?:on|to|from|for|in) (?:(?:this|the|my|our|existing|saved) )*{REFERENCE}(?=$|[,;]| (?:by|to|and) )", "", text, flags=re.I)
    clauses = re.split(r'\s*(?:[,;]|\.\s+|\s+and\s+(?!a half\b)|\s+then\s+)\s*(?:and\s+)?', text, flags=re.I)
    operations, hours = [], None
    try:
        if len(clauses) > 10:
            raise ValueError
        continuation = None
        for clause in clauses:
            # "Add two hinges and three pivots" has one explicit shared verb.
            if continuation and re.match(rf"^{COUNT}\s+", clause, re.I):
                clause = continuation+' '+clause
            shared = re.match(r'^(add|remove|include|subtract) ', clause, re.I)
            continuation = shared[1] if shared else None
            ops, duration = _clause(clause)
            if duration is not None:
                if hours is not None:
                    raise ValueError
                hours = duration
            operations.extend(ops)
        keys = [row['part'].casefold() for row in operations]
        if len(set(keys)) != len(keys) or ('' in keys and any(op['action'] not in ('remove_all','add') for op in operations)):
            raise ValueError
    except (KeyError, ValueError):
        result['review'] = ['Specify one change per part, for example “add two hinges and double the rollers”. Use “to” for a total or “by” for an increase or decrease.']
        return result
    result.update(operations=operations, hours=hours)
    # Legacy fields remain available for older open editors.
    for row in operations:
        if row['action'] == 'add':
            result.update(add=row['part'], quantity=row['quantity'])
        if row['action'] == 'remove':
            result['remove'] = row['part']
        if row['action'] == 'remove_all':
            result['all_parts'] = True
    return result
