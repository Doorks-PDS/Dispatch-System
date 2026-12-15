"""PDS proposal headings and scopes for common intake requests."""
import re


def heading(scope):
    patterns = [
        (r'\bautomatic(?: caution| sliding| swing(?:ing)?)? doors?\b', 'Automatic door service'),
        (r'\bpatio doors?\b', 'Patio door repairs'),
        (r'\b(?:overhead concealed|surface[- ]mounted|door) closer\b', 'Door closer service'),
        (r'\b(?:panic hardware|exit device|panic bar)\b', 'Exit hardware'),
        (r'\b(?:brush (?:seal|sweep)|door sweep|weatherstripping)\b', 'Door seals and sweeps'),
        (r'\bfence\b.*\bgate\b|\bgate\b.*\bfence\b', 'Fence and gate repairs'),
        (r'\bgates?\b', 'Gate service'), (r'\bstorefront\b', 'Storefront door service'),
        (r'\bpivots?\b', 'Door pivot service'), (r'\bhinges?\b', 'Door hinge service'),
        (r'\b(?:locksets?|locks?|rekey)\b', 'Door lock service'),
    ]
    return next((title for pattern,title in patterns if re.search(pattern,scope,re.I)), '')


def service_plan(scope):
    text = ' '.join(scope.casefold().split())
    model = re.fullmatch(
        r'furnish and install (?:a |one |the )?(?:new )?'
        r'([a-z0-9-]{2,18}) overhead[- ]concealed (?:door )?closer[.!]?', text)
    if model and any(ch.isdigit() for ch in model[1]) and (not model[1].isdigit() or len(model[1])>=3):
        return ('Overhead concealed closer replacement',
                f'We are proposing to furnish and install (1x) new {model[1].upper()} overhead concealed door closer. '
                'The technician will adjust the closing speed and test the opening and closing cycle.', None)
    # A second instruction, quantity, model or condition belongs in the detailed scope.
    if re.search(r'\b(?:unless|except|if|only|not|without|supplied|provided|furnished|will supply|by others|two|three|four|pair|both|each|also|including|after hours)\b|\d|[;\n]|[.!?]\s+\w', text):
        return None
    if re.search(r'\b(?:hinges?|panic|pivots?|threshold|locksmith|gates?|fence|glass|locks?|operators?|controller|motor|sensor|wiring|damaged|leaking|sticking|intermittent|slamming)\b', text):
        return None
    closer = re.search(r'\boverhead[- ]concealed (?:door )?closer\b', text)
    auto = re.search(r'\bautomatic(?: caution| sliding| swing(?:ing)?)? door\b', text)
    if closer and not auto and re.search(r'\b(?:replace|replacement|install)\b', text):
        if re.search(r'\band\s+(?:repair|replace|install|remove|supply)\b',text):
            return None
        if not re.fullmatch(r'(?:replace|install|replacement of) (?:the |an? |one |existing |new )*overhead[- ]concealed (?:door )?closer(?: (?:on|for) (?:one of |the |an? |our |my |their |existing |exterior |interior |patio )*doors?)?[.!]?',text):
            return None
        where = ' '.join([qualifier for qualifier in ('exterior','interior','patio') if qualifier in text]+['door'])
        return (where.capitalize()+' closer replacement',
                f'We are proposing to furnish and install (1x) new overhead concealed closer on the {where}. '
                'After installation, the technician will test the door and adjust closing speed and latching for proper operation.', None)
    if auto and re.search(r'\b(?:inspect|service|repair|troubleshoot|diagnos\w*)\b', text):
        if not re.fullmatch(r'(?:(?:inspect|service|repair|troubleshoot|diagnose|adjust|check|and|or|an?|the|our|please|to|,)[ ,]+)+automatic(?: caution| sliding| swing(?:ing)?)? door(?: at (?:one of )?(?:our|their|the) (?:locations?|site))?[.!]?',text):
            return None
        opening=auto[0].replace(' caution','')
        return ('Automatic door service',
                f'We are proposing to inspect and troubleshoot the {opening}. The technician will check activation and door travel, adjust operating settings as needed, and test the opening and closing cycle.', 1)
    return None


def proposal(plan):
    title, scope, _ = plan
    return (f'Proposal Includes - {title}\n\n{scope}\n\n'
            'Please allow 1-3 weeks for material delivery and scheduling.\n\n'
            '*EXCLUDES: HIDDEN CONDITIONS OR SPECIAL SCHEDULING ARRANGEMENTS*')
