"""Office review for customer paperwork and vendor registration requests."""
import re
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime


def match(pattern, text):
    found = re.search(pattern, text, re.I | re.M)
    return found[1].strip() if found else ""


def application_deadline(message, original):
    days = match(r'\bwithin (\d{1,3}) (?:calendar )?days of (?:this|the) (?:e-?mail|notice)\b', message)
    if not days:
        return "", ""
    envelope = re.split(r'(?im)^\s*(?:subject|from):', original.lstrip(), maxsplit=1)[0]
    header = match(r'^[ \t>]*(?:sent|date):[ \t]*([^\r\n]+)', envelope)
    try:
        sent = parsedate_to_datetime(header)
    except (ValueError, TypeError, OverflowError):
        return days, ""
    return days, (sent.date() + timedelta(days=int(days))).isoformat()


def review(subject, message, original, documents):
    registration = bool(re.search(r'\b(?:registration (?:application|packet)|vendor (?:re)?registration|register as (?:a |an )?vendor)\b', subject+'\n'+message, re.I))
    partnership = bool(re.search(r'\b(?:vendor (?:partnership|relationship|setup|set[- ]up|onboarding)|new vendor packet|onboard\w* (?:you|your company) as)\b', subject+'\n'+message, re.I))
    if not (registration or partnership or documents):
        return {}
    items = list(documents)
    if registration:
        items.insert(0, 'Registration application')
        for label, pattern in (
            ('List onsite employees', r'employees.{0,75}(?:on[- ]?site|at the (?:site|property))'),
            ('Identify owners and principals', r'\b(?:owners|principals|shareholders)\b'),
            ('Notarized certification', r'\bnotariz(?:ed|ation)\b'),
            ('Organizational chart', r'\borgani[sz]ation(?:al)? chart\b'),
            ('Business license', r'\bbusiness licen[sc]e\b'),
            ('Contracts or agreements', r'\bcontracts[/ ](?:or |and )?agreements\b|\bcopy of (?:the |any )?contracts?\b'),
        ):
            if re.search(pattern, message, re.I):
                items.append(label)
    if partnership and re.search(r'\b(?:we require|please (?:send|provide)|copy of your)\b[^.!?\n]{0,130}\bW[ -]?9\b', message, re.I) and 'W-9' not in items:
        items.append('W-9')
    terms = match(r'\b(NET[ -]?\d{1,3})\s+(?:payment )?terms\b', message)
    if terms and (registration or partnership):
        items.append('Confirm '+terms.upper()+' terms')
    if not items:
        return {}
    account = match(r'(?:^|\n)\s*([A-Z][^.!?\n<>]{1,70}?) has notified (?:the )?', message) or match(r'\bon behalf of ([^.!?\n<>]{2,75})[.!?\n]', message)
    days, due = application_deadline(message, original) if registration else ('', '')
    expired = match(r'\b(?:registration|certificate)\s+expire[ds]?\s+(?:on\s+)?(\d{1,2}/\d{1,2}/\d{4})', message)
    if expired:
        try:
            expired = datetime.strptime(expired, '%m/%d/%Y').date().isoformat()
        except ValueError:
            expired = ''
    term = match(r'\b(?:register|cover) (?:the |your )?company for (\d{1,2} years?)\b', message)
    fee = match(r'\bregistration fee (?:of|is)\s*(\$[\d,]+(?:\.\d\d)?)', message)
    visit = bool(partnership and re.search(r'\b(?:on[- ]site assessment|site assessment|initial site visit)\b', message, re.I))
    scope = match(r'\b(?:we have a pressing need to|we need to|please)\s+((?:inspect|assess|repair|replace|service)[^.!?\n]{3,360})', message) if visit else ''
    if scope:
        scope = re.split(r'\s+to ensure\b', scope, maxsplit=1, flags=re.I)[0].strip()
        scope = scope[:1].upper()+scope[1:]+'.'
    return dict(items=items, account=account, previous_expiry=expired, term=term, fee=fee, deadline_days=days, due=due,
                initial=bool(re.search(r'considered an initial registration', message, re.I)), site_visit=visit, visit_scope=scope)
