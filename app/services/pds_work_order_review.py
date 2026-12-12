"""Read a vendor dispatch for office review. Portal decisions stay with the reviewer."""
import re
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit

PORTALS = {'servicechannel.com':'ServiceChannel', 'officetrax.com':'OfficeTrax', 'truesource.com':'Affiliate Connect'}
DECISION = re.compile(r'\b(?:pending acceptance|acceptance required|requires? (?:your )?(?:acceptance|acknowledg(?:e)?ment)|(?:please|must) acknowledge (?:this |the |our )?(?:purchase order|work order|PO)|accept (?:or|/) (?:reject|decline)|accept/decline|(?:please|required to|must) (?:log in to )?accept|click .{0,45}to accept|accept (?:this|the) (?:work order|service request|purchase order))\b',re.I)
MONEY = r'\$?\s*(\d{1,9}(?:,\d{3})*(?:\.\d{2})?)(?!\d|\.\d)'
NTE = r'(?:N\.?T\.?E\.?|not[ -]to[ -]exceed)(?:\s+(?:amount|limit))?'
CAP_LINE = re.compile(r'^[ \t>*•-]*(?:authorized[ \t]+)?'+NTE+
    r'[ \t]*(?:[:=]|\r?\n|is[ \t]+|(?=\$))[ \t]*'+MONEY,re.I|re.M)
RESPONSE_PAGE = r'(?:accept\s*(?:/|or)\s*(?:decline|reject)(?: (?:this |the )?(?:work order|purchase order|dispatch))?|respond to (?:this |the )?(?:dispatch|work order))'
ACTION_LABEL = r'(?:'+RESPONSE_PAGE+r'|view (?:the )?(?:work order|purchase order|service request)|affiliate connect(?: app)?|(?:open|review) (?:the )?(?:portal|work order)|accept|decline|reject)'
LINK = re.compile(r'(?im)(?<![\w/])('+ACTION_LABEL+r')\s*(?:\]|:)?[ \t]*(?:<|\()?\s*(https://[^\s<>()\]]+)')
FINISHED = re.compile(r'\b(?:work order|purchase order|service request) (?:has (?:already )?been|was|is) (?:accepted|declined|rejected|cancelled|canceled|closed)\b',re.I)


def portal(url):
    try:
        parsed=urlsplit(url)
        if parsed.scheme!='https' or parsed.username or parsed.password or parsed.port not in (None,443):
            return ''
        host=(parsed.hostname or '').lower()
        return next((name for domain,name in PORTALS.items() if host==domain or host.endswith('.'+domain)),'')
    except ValueError:
        return ''


def visit_review(order, scope, rates):
    """Compare source authorization with a first-hour dispatch. Nothing here approves work."""
    try:
        trip, fuel, single, crew = (Decimal(str(rates[key])) for key in ('trip','fuel','labor','crew_labor'))
        if any(not n.is_finite() or n<0 for n in (trip,fuel,single,crew)):
            return {}
        cap = Decimal(order['nte']) if order.get('nte') and not order.get('nte_conflict') else None
    except (InvalidOperation, KeyError, TypeError):
        return {}
    minimum = max(Decimal('400'), trip+fuel+single)
    likely_crew = bool(re.search(r'\b(?:roll[ -]?up(?:s| doors?)?|rolling (?:door|grill[e]?|gate)|grill[e]?[ -]gate|(?:two|2)[ -](?:tech(?:nician)?s?|person|man|men)(?: crew)?)\b',scope,re.I))
    crew_minimum = max(minimum, trip+fuel+crew) if likely_crew else None
    def money(n):
        return f'${n:,.2f}'.removesuffix('.00')
    breakdown=f'{money(trip)} trip + {money(fuel)} fuel + {money(single)} first hour'
    crew_note=f'Confirm whether two technicians are needed. First hour with crew: {money(crew_minimum)}.' if likely_crew else ''
    if cap is None:
        comparison='Confirm the authorized NTE with the provider.' if order.get('nte_conflict') else 'Source NTE unavailable.'
    elif cap<minimum:
        comparison=f'{money(minimum-cap)} below the PDS single-tech minimum.'
    elif crew_minimum and cap<crew_minimum:
        comparison=f'Meets the single-tech minimum. If a crew is required, the limit is {money(crew_minimum-cap)} short.'
    else:
        comparison='Covers the first-hour minimum.'
    return dict(minimum=money(minimum),breakdown=breakdown,comparison=comparison,crew_note=crew_note,
                needs_review=cap is None or cap<minimum or bool(crew_minimum and cap<crew_minimum))


def value(text, heading, limit=300):
    match=re.search(r'(?im)^[ \t>*•-]*(?:'+heading+r')[ \t]*(?::[ \t]*|\r?\n[ \t]*)\s*([^\r\n]+)',text)
    if not match:
        return ''
    item=re.split(r'\s+[•*]\s+|\s*<https?://',match[1])[0].strip(' *•"')
    return item[:limit]


def inspect(subject,body,files=(),anchors=()):
    # Retain the latest structured dispatch as a unit, independent of later email signatures.
    blocks=re.split(r'(?im)^\s*(?:>\s*)?(?:from:[^\n]+|on [^\n]+ wrote:|--+original message--+)\s*$',body or '')
    docs=[f.get('excerpt','') for f in files if not f.get('signature_image')]
    evidence=next((b for b in [*blocks,*docs] if CAP_LINE.search(b) or re.search(
        r'(?im)^\s*[*•>-]?\s*(?:site address|service location|problem description|work order priority|location details)\s*(?::|$)',b)), '')
    candidate=evidence or next((part for part in [*blocks,*docs] if DECISION.search(part) or re.search(RESPONSE_PAGE,part,re.I)), '')
    decisions='\n'.join(dict.fromkeys([candidate,*docs]))
    # Do not treat an acceptance instruction in an unrelated quote or invoice as a work order.
    if not re.search(r'\b(?:work order|service request|purchase order|dispatch(?:ed)?|customer PO|WO[-# ]\d+)\b',subject+'\n'+candidate,re.I):
        return {}
    html_decisions={a.get('label','').strip().casefold() for a in anchors if portal(a.get('url',''))}
    paired_buttons='accept' in html_decisions and bool(html_decisions & {'reject','decline'})
    response_page=any(re.fullmatch(RESPONSE_PAGE,label,re.I) for label in html_decisions) or bool(re.search(RESPONSE_PAGE,decisions,re.I))
    if not candidate and not DECISION.search(subject) and not paired_buttons and not response_page:
        return {}
    current=next((b for b in blocks if re.search(r'\b(?:increase|raise|revise)\b',b,re.I)), '')
    raised=re.search(r'\b(?:increase|raise|revise)\s+(?:the\s+)?'+NTE+r'\s+to\s*'+MONEY,current,re.I)
    # Conflicting caps between the message and attached work orders need a human decision.
    limits={Decimal(m.replace(',','')) for source in [evidence,*docs] for m in CAP_LINE.findall(source)}
    required=bool(paired_buttons or response_page or DECISION.search(subject+'\n'+decisions) or
                  re.search(r'(?im)^\s*accept\s*[<\[]?https://',candidate) and re.search(r'(?im)^\s*(?:decline|reject)\b',candidate))
    if re.search(r"\b(?:no (?:acceptance|acknowledg(?:e)?ment) (?:is )?required|(?:do not|don['’]t) (?:need to )?accept)\b",decisions,re.I):
        required=False
    current_blocks=blocks[:blocks.index(candidate)+1] if candidate in blocks else [candidate]
    reported=None
    for line in '\n'.join([subject,*current_blocks]).splitlines():
        status=FINISHED.search(line)
        if status and '?' not in line and not re.search(r'\b(?:if|unless|whether|when|once|until)\b',line[:status.start()],re.I):
            reported=status
            break
    site=value(evidence,'location name|service location name|site name|customer name')
    address=value(evidence,'site address|jobsite address|service address|property address')
    location=value(evidence,'service location')
    if location:
        street=re.search(r'(?<![#\w])\d{1,6}\s+(?:[\w.-]+\s+){0,5}(?:street|avenue|road|drive|lane|boulevard|way|st|ave|rd|dr|blvd)\b',location,re.I)
        if street:
            address=address or location[street.start():]
            site=site or location[:street.start()].strip(' ,:-')
        else:
            site=site or location
            if not address:
                # Read the street immediately below this service location. A
                # footer or a later billing/sender address belongs elsewhere.
                street_line=re.search(r'(?im)^[ \t>*•-]*service location[ \t]*:[\s>*•-]*'
                    +re.escape(location)+r'[ \t]*\r?\n[ \t>]*(\d{1,7}[ \t]+[^\r\n<>]{3,140})\r?$',evidence)
                if street_line:address=street_line[1].strip()
    if not address and 'location details' in evidence.lower():
        address=value(re.split('location details',evidence,flags=re.I)[-1], 'address')
    instructions=value(evidence,'special instructions|site instructions|check-in instructions|service instructions',420)
    priority=value(evidence,'work order priority|priority')
    scope=value(evidence,'description of work|problem description|requested work|scope of work',1000)
    account=value(evidence,'property management company|management company|issued by|requesting company|billing customer|bill to company|account name')
    if not account:
        issuer=re.search(r'\bdispatch from ([^\n\[<>]{2,100}?) for (?:store |location |#|\d)',subject,re.I)
        if not issuer:
            issuer=re.search(r"(?i)(?:^|[-–] )([A-Z][\w .&,'-]{1,60}?) assigned work order\b",subject)
        if issuer:account=issuer[1].strip(' ,-')
    if address:
        extra=re.search(re.escape(address)+r'[^\S\n]*\n[ \t]*([A-Za-z][A-Za-z .-]{1,50},? [A-Z]{2} \d{5}(?:-\d{4})?)\b',evidence)
        if extra:address+=', '+extra[1]
    customer=value(evidence,'customer')
    service_site=site or customer
    targets={}
    supplied=[(m[1],m[2]) for m in LINK.finditer(decisions)]
    for label,url in [*supplied,*[(a.get('label',''),a.get('url','')) for a in anchors]]:
        if not re.fullmatch(ACTION_LABEL,label.strip(),re.I) or not portal(url):
            continue
        key='review' if re.fullmatch(RESPONSE_PAGE,label.strip(),re.I) else {'accept':'accept','decline':'decline','reject':'decline'}.get(label.strip().lower(),'portal')
        targets.setdefault(key,set()).add(url)
    links={key:next(iter(urls)) for key,urls in targets.items() if len(urls)==1}
    # A message may require an app login without including separate decision links.
    if required and 'portal' not in links:
        for url in re.findall(r'https://[^\s<>\]]+',candidate,re.I):
            if portal(url)=='Affiliate Connect' and not urlsplit(url).query and urlsplit(url).path.strip('/') in ('','login'):
                links['portal']=url
                break
    return {**{key:val for key,val in dict(site=service_site,address=address,account=account,customer=customer,
            scope=scope,priority=priority,instructions=instructions,portal_name=next((portal(url) for url in links.values()),''),
            nte=format(next(iter(limits)),'.2f') if len(limits)==1 else '',requested_nte=format(Decimal(raised[1].replace(',','')),'.2f') if raised else '',
            reported_status=reported[0] if reported else '').items() if val},
            'nte_conflict':len(limits)>1,'acceptance_required':required and not reported,'links':links}
