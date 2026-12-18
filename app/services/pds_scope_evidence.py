"""Compare simple hardware actions within a selected opening, without changing field records."""
import re
from collections import defaultdict

# Restrict comparisons to bare actions. Dimensions, mixed work, installation
# conditions and left/right qualifiers must not become interchangeable.
_COUNTS = {word: str(n) for n, word in enumerate(
    'one two three four five six seven eight nine ten'.split(), 1)}
_ACTION = re.compile(
    r'(?P<action>replaced?|install(?:ed)?|adjust(?:ed)?|repair(?:ed)?|'
    r'furnish and install|removed?|inspect(?:ed)?|test(?:ed)?) '
    r'(?:(?P<count>\(\d{1,2}[x×]?\)|\d{1,2}[x×]?|' + '|'.join(_COUNTS) + r'|a|an|the) )?'
    r'(?P<qualifiers>(?:(?:new|existing|left|right|upper|lower|top|bottom|rear|front|'
    r'inner|outer|inside|outside|guide|surface[- ]mounted|overhead concealed) )*)'
    r'(?:(?P<model>(?=[\w-]*[a-z])(?=[\w-]*\d)[\w-]{3,24}) )?'
    r'(?P<part>(?:door )?(?:closer|hinge|pivot|roller|sweep|seal|latch|lock|lock ?set|'
    r'operator|sensor|strike|threshold|spring|motor|controller|exit device|panic bar|photo[ -]eye))s?')
_NEGATIVE = re.compile(
    r"\b(?:(?:(?:do|would|should) not|(?:do|would|should)n['’]t|never|not to) "
    r"(?:recommend(?: that we)? )?|(?:did not|didn['’]t) recommend |recommend(?:ed)? (?:against|not) )"
    r"(?:replac(?:e|ing)|install(?:ing)?|repair(?:ing)?|adjust(?:ing)?)\b", re.I)

_PROTECTED = set(
    "left right lh rh lhr rhr upper lower inside outside front rear interior exterior "
    "if unless pending only may might possible required subject failed unable not never no cannot "
    "hinge closer pivot lockset roller threshold sweep sensor strike seal motor latch operator "
    "inch foot mm cm hours minutes pair".split())
_ALIASES = {'feet':'foot', 'ft':'foot', 'inches':'inch', 'hr':'hours', 'hrs':'hours', 'hour':'hours',
            'min':'minutes', 'mins':'minutes', 'minute':'minutes', '"':'inch', "'":'foot'}


def protected_details(text):
    """Keep quantities, models and limits in evidence order when a model rewrites the scope."""
    text = text.casefold().replace('’', "'").replace('″', '"').replace('′', "'")
    text = re.sub(r"\b(\d+)[x×](?=\s|\)|$)", r"\1", text)
    text = re.sub(r"\b([a-z]+)n't\b", r"\1 not", text)
    details = []
    for token in re.findall(r"""[a-z0-9]+(?:[./-][a-z0-9]+)*|(?<=\d)['"]""", text):
        if token in _COUNTS:
            details.append(_COUNTS[token])
        elif any(ch.isdigit() for ch in token):
            details.append(token)
        elif token in _ALIASES:
            details.append(_ALIASES[token])
        elif token in _PROTECTED:
            details.append(token)
        elif token.removesuffix("s") in _PROTECTED:
            details.append(token[:-1])
    return details


def _action(sentence):
    text = ' '.join(sentence.casefold().strip(' .').split())
    match = _ACTION.fullmatch(re.sub(r'(?<=\d) [×x] ', 'x ', text))
    if not match:
        return None
    action, count, qualifiers, model, part = match.groups()
    count = (count or '').strip('()x×')
    if count in ('a', 'an'):
        count = '1'
    count = _COUNTS.get(count, count)
    part = part.replace('photo-eye', 'photo eye').replace('lock set', 'lockset')
    return action, count, qualifiers, model, part


def quantity_key(text):
    """Match 'two', '(2x)' and '2 ×' counts only on a fully recognized action."""
    parsed = _action(text)
    if not parsed:
        return text
    action, count, qualifiers, model, part = parsed
    if not count or count == 'the':
        return text
    # A single hinge can also be documented as "a hinge" or "the hinge".
    return ' '.join(filter(None, (action, '' if count == '1' else count, qualifiers.strip(), model, part)))


def discouraged(sentence):
    return bool(_NEGATIVE.search(sentence))


def _disagreements(items, *, completed=False):
    subjects = defaultdict(list)
    for item in items:
        parsed = _action(item)
        if not parsed:
            continue
        action, count, qualifiers, model, part = parsed
        placement = re.sub(r'\b(?:new|existing) ', '', qualifiers)
        subject = placement + part.removeprefix('door ')
        subjects[subject].append((item, action, count, model))
    for subject, reports in subjects.items():
        proposals = [row for row in reports if row[1] in ('replace', 'adjust', 'repair')]
        if {'adjust', 'repair'} & {row[1] for row in proposals} and any(row[1] == 'replace' for row in proposals):
            yield subject, 'repair or replacement', proposals
        # Testing two hinges after replacing one is not a quantity conflict.
        by_action = defaultdict(list)
        for row in reports:
            # Different models can legitimately have been installed during a visit.
            by_action[row[1], row[3] if completed else None].append(row)
        for rows in by_action.values():
            counts = {row[2] for row in rows if row[2] not in ('', 'the')}
            models = {row[3] for row in rows if row[3]}
            if len(counts) > 1:
                yield subject, 'quantity (' + ' or '.join(sorted(counts, key=int)) + ')', rows
            elif len(models) > 1:
                yield subject, 'model (' + ' or '.join(sorted(m.upper() for m in models)) + ')', rows


def invoice_checks(source):
    """Keep completed facts intact and ask the office to verify conflicting counts per visit."""
    for record in source['openings']:
        for subject, reason, _ in _disagreements(record['completed_work'], completed=True):
            yield f'{record["opening"] or "Selected opening"} — verify {subject} {reason} before invoicing.'


def reconcile(groups, origins, objections, review):
    """Withhold disputed proposals and leave unrelated work in the editable draft."""
    for title in list(groups):
        blocked = set()
        for subject, reason, rows in _disagreements(groups[title]):
            # A single technician can specify both replacement and final
            # adjustment in sequence. Distinct plans need office review.
            if reason == 'repair or replacement' and set.intersection(
                    *(origins.get((title, row[0]), set()) for row in rows)):
                continue
            review.append(f'{title or "Selected opening"} — confirm {subject} {reason} before quoting.')
            blocked.update(row[0] for row in rows)
        if title.casefold() in objections:
            # A technician explicitly advised against work. A free-form veto
            # can apply to a compound action, not just a recognizable part.
            blocked.update(groups[title])
        if blocked:
            groups[title] = [item for item in groups[title] if item not in blocked
                             and not item.startswith('Materials requested:')]
            if not groups[title]:
                del groups[title]
    for title in objections.values():
        review.append(f'{title or "Selected opening"} — check the recommendation against the field restriction before quoting.')
