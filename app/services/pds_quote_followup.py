"""Identify outstanding recommendations independently of billing for the completed visit."""
from hashlib import sha256
import json
import re

_EMPTY = re.compile(
    r"(?:n[0o9]ne(?: required| needed)?|n\s*/?\s*a|no|nothing(?: else)?|"
    r"no (?:additional |further )?(?:work|repairs?|recommendations?)(?: required| needed| recommended)?|"
    r"not applicable)(?: at this time| at present| for now)?[. !]*", re.I)



def has_scope(text):
    return bool(text and text not in ('-', '—') and not _EMPTY.fullmatch(text))


def scope(job):
    items = set()
    forms = [*list(job.get('completion_forms') or []), *list(job.get('recommendation_forms') or [])]
    for row in [job, *forms]:
        if not isinstance(row, dict):
            continue
        location = ' '.join(str(row.get('door_location') or '').split())
        for name in ('additional_recommendations', 'recommendations', 'parts_required'):
            value = row.get(name)
            if not isinstance(value, str):
                continue
            text = ' '.join(value.split())
            if has_scope(text):
                items.add((location.casefold(), text.casefold()))
    if items:
        return sha256(json.dumps(sorted(items)).encode()).hexdigest()
    if job.get('invoice_quote_followup') or job.get('status') == 'Complete/Quote':
        return 'status-followup'
    return ''
