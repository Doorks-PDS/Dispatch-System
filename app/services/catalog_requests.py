"""Explicitly scoped, single-product catalog commands shared by Moses and Atlas."""
import re

SKU = r"[A-Za-z0-9][A-Za-z0-9._/-]{0,79}"
INTRO = re.compile(r"^(?:(?:hey[, ]+)?(?:moses|atlas)[, ]+)?(?:(?:can|could|would|will) you |(?:i )?(?:need|want) (?:you )?to )?(?:please )?",re.I)
ADD = re.compile(r"^(?:add|create|make|register|set up) (?:me )?(?:(?:a|an|the|another) )?(?:new )?(?:catalog )?(?:part|product|sku|catalog item)\b",re.I)
CHANGE = re.compile(r"^(?:change|update|edit|set|replace|rewrite|correct)\b",re.I)
ENTITY = re.compile(r"\b(?:part|product|catalog|parts list|sku|model)\b",re.I)
OTHER = re.compile(r"\b(?:job|ticket|dispatch|scope of work|quote|estimate|invoice|purchase order|po|line item|receipt|warehouse|van|inventory|stock|quantity|received|delivery|work order|restock|shipment)\b",re.I)
UNSAFE = re.compile(r"\b(?:if|unless|never|maybe|possibly|not|skip|except|hold off|don['’]t|instead of|ignore|disregard|cancel|either|or|price|cost|markup|delete|archive|remove|send|email|publish|quickbooks|charge|discount|approved?|confirm)\b|(?:\band |\bthen |; )(?:(?:please |also )*)(?:create|add|change|update|replace|set|make|move|order)\b|[$@<>]|https?://",re.I)


def plain(text):
    return INTRO.sub('', ' '.join(text.split()), count=1).strip(' .!?')


def clean(value):
    value=value.strip(' ,;')
    if value and (value[0],value[-1]) in [('"','"'),("'", "'"), ('“','”'), ('‘','’')]:
        value=value[1:-1].strip()
    return value


def safe_words(text):
    return bool(text and len(text)<=500 and not UNSAFE.search(text) and not OTHER.search(text)
                and not re.search(r"\bdescription (?:of|for|on|to|is)\b|\b(?:and|also|but) (?:part |sku |product )?[a-z]+-?\d+\b",text,re.I)
                and not re.fullmatch(r"(?:yes|no|ok(?:ay)?|save|sure|none|n/?a|unknown|tbd|do it|go ahead)",text,re.I))


def replacement(text):
    """A full replacement is explicit. Existing additive edits use a separate parser."""
    command=plain(text)
    if len(command)>1000 or not CHANGE.match(command) or OTHER.search(command) or UNSAFE.search(command):
        return
    if not ENTITY.search(command) and not re.search(r"\b[a-z]+[- ]?\d+",command,re.I):
        return
    command=CHANGE.sub('',command).strip()
    for pattern in (
        r"(?:the )?(?:(?:part|product|catalog) )?description (?:of|for|on|in) (.+?)",
        r"(.+?)(?:['’]s)? description",
    ):
        match=re.fullmatch(pattern+r"(?: (?:to|with|to read) |\s*[:=]\s*)(.+)",command,re.I)
        if match:
            target=clean(match[1])
            words=clean(re.sub(r'^read ', '', match[2],flags=re.I))
            if re.match(r"^(?:include|add|append|mention) ",words,re.I):
                return
            if not safe_words(words) or re.search(r"\b(?:and|from|but|also|for all|all|each)\b|[,;&]",target,re.I):
                return
            return dict(target=target,words=words,replace=True)


def create(text):
    """Copy only a supplied model and labeled fields. No inferred prices, quantities or URLs."""
    command=plain(text)
    if len(command)>1200 or not (start:=ADD.match(command)) or OTHER.search(command) or UNSAFE.search(command):
        return
    rest=command[start.end():].strip(' ,:')
    rest=re.sub(r"^(?:(?:number|no\.?|model|sku|part number|is going to be|is)\s*[:=#]?\s+|#\s*)", "",rest,flags=re.I)
    code=re.match(r"("+SKU+r")(?=$|[\s,:;])",rest)
    if not code or not any(x.isdigit() for x in code[1]):
        return
    fields={'part_number':code[1].rstrip('.')}
    tail=rest[code.end():].strip(' ,;')
    tail=re.sub(r"^to (?:the |our )?(?:catalog|parts list)\b[, ]*", "",tail,flags=re.I)
    if tail.startswith((':','—','–','- ')):
        tail='description '+tail[1:].strip()
    elif tail:
        tail=re.sub(r"^(?:with (?:a |the )?|the )", "",tail,flags=re.I)
    for item in re.split(r"[,;]\s*(?=(?:manufacturer|maker|brand|supplier|vendor|description|it['’]s|it is)\b)",tail,flags=re.I):
        if not item:
            continue
        match=re.fullmatch(r"(manufacturer|maker|brand|supplier|vendor|description|it['’]s|it is)(?: is)?(?:\s*[:=]\s*|\s+)(.+)",item,re.I)
        if not match:
            return
        key=match[1].lower()
        key='manufacturer' if key in ('manufacturer','maker','brand') else 'supplier' if key in ('supplier','vendor') else 'description'
        value=clean(match[2])
        if key in fields or not safe_words(value) or re.search(r'\b(?:manufacturer|supplier|description|vendor|part number)\s*(?:is |:|=)|[;]',value,re.I):
            return
        fields[key]=value
    return fields


def exact_sku(target):
    return re.sub(r'^(?:the )?(?:catalog )?(?:(?:part number|part|product|model|sku|item)\b\s*)?#?\s*','',target,flags=re.I).strip()
