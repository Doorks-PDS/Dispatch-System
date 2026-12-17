"""One reviewable allowance per draft. No inventory, price book or field-note mutations."""
import re

MATERIAL = re.compile(r'\b(?:lubricants?|lubrication|lube|shims?|screws?|fasteners?|dolphin connectors?|(?:a little |short (?:length of )?|small amount of )wire|wire materials?|misc(?:ellaneous)?\.? parts?)\b',re.I)
OTHER = re.compile(r'\b(?:a|an|the|some|and|of|for|with|we|i|used|installed|added|applied|supplied|fitted|supply|install|apply|need(?:ed|s)?|recommend(?:ed)?|replace|new|small|little|few|assorted|miscellaneous|parts used|other parts used|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|zero|x|qty|quantity)\b',re.I)
NO = re.compile(r"\b(?:no|not|none|never|reused?|without|didn.t|existing|unused|customer supplied|owner supplied|free|included|may|might|if|possibly|removed|failed)\b|\?",re.I)
PLAN = re.compile(r'\b(?:recommend\w*|needs?|future|will|quote|should|return to|propos\w*)\b',re.I)
BULK = re.compile(r'\b(?:box(?:es)?|bulk|rolls?|feet|ft|spool|pack(?:age)?s?|bags?|excessive|heavy|large|hundred|dozen|many|extra|lots?|multiple|several)\b',re.I)
CODE = re.compile(r'misc(?:ellaneous)?(?:[ ._-]+parts?)?\.?',re.I)


def amounts(text):
    words="zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty".split()
    return [int(n) if n.isdigit() else words.index(n) for n in re.findall(r'\d{1,9}|\b(?:'+'|'.join(words)+r')\b',text.lower())]


def classify(text, invoice):
    text = text.strip()
    if not MATERIAL.search(text) or NO.search(text) or (invoice and PLAN.search(text)):
        return ''
    text=re.sub(r'(\d+)\s*x\b',r'\1 ',text,flags=re.I)
    if re.search(r'\[|\$|#|\d[./-]\d|\d\s*["\x27]|\b\w+\d+[a-z]+\b',text,re.I):
        return ''
    rest = OTHER.sub(' ',MATERIAL.sub(' ',text))
    if re.search('[a-z]',BULK.sub(' ',rest),re.I):
        return ''
    counts = amounts(text)
    return 'review' if BULK.search(rest) or 0 in counts or sum(counts)>12 else 'routine'


def summary(lines, invoice):
    seen={}
    for raw in lines:
        kind=classify(raw, invoice)
        if kind:
            seen.setdefault(raw.strip().casefold(),kind)
    if not seen:return None
    large='review' in seen.values() or sum(sum(amounts(s)) for s in seen)>12
    return dict(evidence=list(seen),large=large,rate=None if large else 25,
                reason='Check quantities and enter the actual material charge.' if large else
                       'Confirm one $25 miscellaneous parts charge for the small supplies.')


def for_forms(forms, invoice):
    lines=[]
    for form in forms:
        if invoice and form.get('form_kind')=='recommendation':continue
        keys=('parts_used',) if invoice else ('parts_required','recommendations','additional_recommendations')
        for key in keys:
            lines.extend(re.split(r'[;\n]|(?<=[.!?])\s+',str(form.get(key) or '')))
        for note in re.split(r'[;\n]|(?<=[.!?])\s+',str(form.get('tech_notes') or '')):
            if (re.search(r'\b(?:used|installed|applied|supplied|added|fitted)\b',note,re.I) if invoice else PLAN.search(note)):
                lines.append(note)
    return summary(lines,invoice)
