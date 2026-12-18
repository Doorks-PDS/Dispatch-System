"""Turn a request for correspondence into the same editable draft used by the office."""
import re
from app.services import pds_business_mail as mail

PRICE = r'(?:an? (?:supplier |vendor )?(?:quote|estimate)|(?:a )?(?:price quote|quotation|pricing|price|lead time)|an? RFQ)'
SPLIT_BODY = re.compile(r'\s+(?:(?:asking|requesting|to request|to ask)\s+|(?:and )?(?:tell(?:ing)? (?:him|her|them)|let(?:ting)? (?:him|her|them) know|say(?:ing)?)\s+(?:that\s+)?|(?:that|about|regarding)\s+|for\s+)', re.I)
CC = re.compile(r'[,; ]+\b(?:and\s+)?(?:cc|copy|carbon copy)\s*[: ]\s*(.+?)(?=[, ]+(?:asking|requesting|saying|telling|letting)\b|$)', re.I)
PREFIX = r'(?:(?:hey|okay|ok|moses)[, ]+)*(?:(?:please|can you|could you|would you|can we|help me|i need (?:you )?to|i want (?:you )?to)\s+)*'
EMAIL = r"(?:email|e-mail)"
REQUEST = re.compile(r'^'+PREFIX+r'(?:(?:write|draft|prepare|compose|send|start|put together)\s+(?:(?:me|a|an|the|new|business|supplier|vendor|customer|quick)\s+)*'+EMAIL+r'\b|(?:'+EMAIL+r'|ask|contact|request|get|reach out to)\s+)', re.I)
REFERS_TO_FILE = re.compile(r'\b(?:attach(?:ed|ment)?|enclose|include (?:the |this |my |a )?(?:pdf|drawing|takeoff|photo|file))\b', re.I)


RFQ_REQUEST = re.compile(r'^'+PREFIX+r'(?:draft|prepare|send|write|make|start)\s+(?:me |a |an |the |new )*(?:(?:supplier|vendor) )?(?:quote request|estimate request|request for (?:quotation|pricing)|RFQ)\b', re.I)


NAMED_EMAIL = re.compile(r'^'+PREFIX+r'(?:send|write|draft)\s+(.+?)\s+(?:a quick |a |an )?e-?mail\b', re.I)
FOLLOW_UP = re.compile(r'^'+PREFIX+r'(?:(?:draft|write|send|prepare) (?:a |an )?)?follow[ -]?up(?: e-?mail)? (?:to|with) (.+?) (?:on|about|regarding) (.+)$', re.I)


def matches(message):
    if not (REQUEST.match(message) or RFQ_REQUEST.match(message) or FOLLOW_UP.match(message) or NAMED_EMAIL.match(message)) or re.search(r"\b(?:don't|do not|how do i|what if|can i)\b", message[:45], re.I):
        return False
    rfq = re.search(r'\b(?:request|ask|asking|requesting|for|need|get)\s+'+PRICE+r'\b|\b(?:rfq|quote request|pricing (?:on|for))\b', message, re.I)
    if FOLLOW_UP.match(message) or rfq or RFQ_REQUEST.match(message) or re.search(r'\b(?:get me (?:a quote|pricing)|to quote|to price)\b', message, re.I):
        return True
    document = re.search(r'\b(?:invoice|estimate|proposal|purchase order|RE\d{3,}|JS\d{3,})\b',message,re.I)
    narrative = re.search(r'\b(?:saying|telling|about|regarding|that)\s+',message,re.I)
    if document and (not narrative or re.search(r'\b(?:attach|forward|enclose)\b',message,re.I)):
        return False
    visit = re.search(r'\b(?:itinerar\w+|schedules?|scheduled|ETA|first job|second job|arrival|on site|on the way|running late)\b',message,re.I)
    if visit and not re.search(r'\b(?:supplier|vendor)\b',message,re.I):
        return False
    if re.search(r'\b(?:tomorrow|today)\b',message,re.I) and re.search(r'\b(?:job|visit|customer|contact|notify)\b',message,re.I):
        return False
    return bool(re.search(r'\be-?mail\b', message, re.I))


def parts(message):
    """Separate addressing from content before formatting any recipient-facing text."""
    fields = {}
    text = message.strip().rstrip(' .!?')
    named_email = NAMED_EMAIL.match(text)
    if named_email and named_email[1].strip().lower() not in {'a','an','the','new','me','me a','me an','a quick'}:
        text = 'Email '+named_email[1]+text[named_email.end():]
    text = re.sub(r'\basking (?:them|him|her) (?:for|to provide) ', 'asking for ', text, flags=re.I)
    cc = CC.search(text)
    if cc:
        fields['cc'] = cc[1]
        text = (text[:cc.start()]+' '+text[cc.end():]).strip()
    # A dictation pause is not an address separator when introducing the message.
    text = re.sub(r',\s*(?=(?:asking|requesting|saying|telling|letting|about)\b)', ' ', text, flags=re.I)
    follow_up = FOLLOW_UP.match(text)
    if follow_up:
        topic = follow_up[2].strip(' .')
        fields.update(to=follow_up[1], subject='Following up – '+topic[:110],
                      body='Hello,\n\nCould you give us an update on '+topic+'?\n\nThank you,\nPriority Door Systems')
        return fields
    named = RFQ_REQUEST.match(text)
    if named:
        tail = re.sub(r'^\s*(?:to|from)\s+', '', text[named.end():], flags=re.I).strip()
        halves = re.split(r'\s+(?:for|on|about)\s+', tail, maxsplit=1, flags=re.I)
        fields.update(to=halves[0], rfq=True, topic=halves[1] if len(halves)>1 else '')
        return fields
    direct = re.search(r'\b(?:ask|email|contact)\s+(.+?)\s+to (?:quote|price)\s+(.+)$', text, re.I)
    if direct:
        fields.update(to=direct[1], rfq=True, topic=direct[2])
        return fields
    rfq = re.search(r'\b(?:request|get|send)\s+(?:me )?'+PRICE+r'\s+(?:from|to)\s+(.+?)(?:\s+(?:for|on|about)\s+(.+))?$', text, re.I)
    if rfq:
        fields.update(to=rfq[1], topic=rfq[2] or '', rfq=True)
        return fields
    rfq = re.search(r'\b(?:request|get)\s+'+PRICE+r'\s+(?:on|for)\s+(.+?)\s+from\s+(.+)$', text, re.I)
    if rfq:
        fields.update(to=rfq[2], topic=rfq[1], rfq=True)
        return fields
    matched = REQUEST.match(text)
    if not matched:
        return fields
    tail = re.sub(r'^\s*(?:to|for)\s+', '', text[matched.end():], flags=re.I).strip()
    halves = SPLIT_BODY.split(tail, maxsplit=1)
    fields['to'] = halves[0].strip(' ,:')
    body = halves[1].strip() if len(halves)>1 else ''
    spoken=re.search(r'\b(?:saying|telling them|letting them know)\s+(.+)',text,re.I|re.S)
    if spoken:
        body=spoken[1].strip()
    quote = re.match(r'(?:(?:for|about)\s+)?'+PRICE+r'(?:\s+(?:for|on|of|about)\s+|$)(.*)', body, re.I)
    if quote:
        fields.update(rfq=True, topic=quote[1])
    elif body:
        fields['body'] = body[0].upper()+body[1:]
    return fields


def resolve(raw, directory):
    """Accept typed addresses, or one unambiguous address per spoken name."""
    addresses = []
    issues = []
    def match(token):
        token = re.sub(r'^(?:our |the )?(?:supplier|vendor|customer|contact|technician|tech)\s+', '', token.strip(), flags=re.I)
        if '@' in token:
            named = re.fullmatch(r"[^@;,]+?\s+at\s+([^\s@,;]+@[^\s@,;]+)", token, re.I)
            if named:
                token = named[1]
            return mail._mailboxes(token, field='Recipient')
        key = ' '.join(token.casefold().split())
        exact = [r for r in directory if r['name'].casefold() == key]
        possible = exact or [r for r in directory if key and r['name'].casefold().startswith(key+' ')]
        return list(dict((r['email'].casefold(),r['email']) for r in possible).values())
    for group in re.split(r'\s*[;,]\s*', raw.strip(' .')):
        if not group:
            continue
        result = match(group) if ' and ' not in group.lower() else []
        if not result and ' and ' in group.lower():
            # Try the entire company name before treating "and" as two people.
            result = match(group) if '@' not in group else []
            if not result:
                more, missing = resolve(';'.join(re.split(r'\s+and\s+', group, flags=re.I)), directory)
                addresses.extend(more)
                issues.extend(missing)
                continue
        if len(result)==1:
            addresses.extend(result)
        else:
            issues.append(group + (' ('+', '.join(result[:4])+')' if result else ''))
    return addresses, issues


def rfq_body(topic):
    return 'Hello,\n\nCould you please quote the following?\n\n'+topic.strip()+'\n\nPlease include pricing, availability and lead time.\n\nThank you,\nPriority Door Systems'


def draft_correction(message):
    # Only a whole addressing command can change a recipient. Leave quoted body text alone.
    words = re.sub(r"^(?:(?:yeah|yes|wait|actually|no|um+|uh+|i meant|please)\b[,.! ]+)+", "", message.strip(), flags=re.I)
    if re.fullmatch(r"(?:(?:please )?(?:do not|don't|don’t) send(?: (?:it|that|this|the email|the message))?(?: (?:just )?yet)?|hold on|hold off|wait)[.! ]*", words or message, re.I):
        return {"hold": True}
    if re.fullmatch(r"(?:clear|remove) (?:the |all )?(?:cc|copies|cc recipients)[.! ]*", words, re.I):
        return {"cc": ""}
    recipient = re.fullmatch(r"(?:send|address) (?:it|this|that|the email|the message) to (.+?)(?: instead)?[.! ]*", words, re.I)
    if recipient:
        return {"to": recipient[1]}
    return {}


def advance(request, task, message, confirm):
    from app.services.pds_conversation_tasks import ask, review
    mail.guard(request)
    ident = task['id']
    f = task['fields']
    if 'mail_version' in task:
        saved = mail.load(request, ident)
        if saved['version'] != task['mail_version'] or saved['status'] != 'draft':
            task['finished'] = True
            return ('This email was already submitted to Resend.' if saved['status']=='submitted' else
                    'This email changed outside chat. Open the saved email to review its current version.')
    if confirm:
        row = mail.submit(request, ident, task['mail_version'])
        return 'Email submitted to Resend for '+', '.join(row['to'])+'.'
    first = 'mail_version' not in task
    if first:
        pending = parts(message)
        # Use the language reader only for a request the local parser could not split.
        if not (pending.get('body') or pending.get('topic')):
            from app.services.moses_office_documents import exact_words
            extra = exact_words(message, 'Extract to, cc, and body or topic for this standalone office email. Use topic only for a supplier pricing request. Use exact excerpts. Do not infer recipients, attachments, prices or wording.')
            for key in ('to','cc','topic','body'):
                if extra.get(key) and (not pending.get(key) or key=='to'):
                    pending[key] = extra[key]
        if REFERS_TO_FILE.search(message) and not task.get('file'):
            f['await_file'] = True
    else:
        correction = draft_correction(message)
        if correction.get("hold"):
            return ask(task, "edit", "The email is still a draft. Say “show draft” to review it again, or tell me what to change.")
        extra_cc = re.fullmatch(r'(?:please |also |actually[, ]+)*(?:add|include|copy) (.+?) (?:to|on|in) (?:the )?(?:cc|copy list)[.!]?',message,re.I)
        edit = re.match(r'^(?:(?:please|actually)[, ]+)?(?:(?:change|set|replace|update|add)\s+(?:the )?)?(to|recipient|cc|copy|subject|body|message)\s*(?::\s*|\s+to\s+|\s+)(.+)$', message, re.I)
        if correction:
            pending = correction
            if correction.get("cc")=="":f["cc_reviewed"]=True
        elif extra_cc:
            pending = {'cc':extra_cc[1], 'append_cc':True}
        elif edit:
            field = {'recipient':'to','copy':'cc','message':'body'}.get(edit[1].lower(), edit[1].lower())
            pending = {field:edit[2].strip().rstrip('.') if field in {'to','cc'} else edit[2].strip()}
            if field=='cc' and not re.search(r'\b(?:change|replace|set)\b', message[:22], re.I):
                pending['append_cc'] = True
        elif task.get('wait') in {'to','cc','body','topic'}:
            pending = {task['wait']:message}
        else:
            pending = {}
            if not task.get('file') and not re.fullmatch(r'(?:review|preview|show (?:the )?draft)[.!]?', message, re.I):
                if re.fullmatch(r'(?:without (?:the |an? )?attachment|skip (?:the )?(?:file|attachment))[.!]?', message, re.I):
                    f.pop('await_file',None)
                else:
                    return ask(task,'edit','What should change? Say “CC Jason”, “subject …” or “message …”, or open the email draft.')
    if pending.get('rfq') or pending.get('topic') or re.search(r'\b(?:request for quote|supplier quote request|request a supplier quote)\b',message,re.I):
        f['rfq'] = True
    directory = mail.directory(request) if pending.get('to') or pending.get('cc') else []
    if any(re.search(r'(?<!\w)(?:me|myself)(?!\w)',pending.get(k,''),re.I) for k in ('to','cc')):
        own = next((row['email'] for row in mail.account_directory(request)['items']
                    if str(row['employee_id'])==mail.guard(request)), '')
        if own:
            directory = directory + [dict(name=word,email=own,kind='Staff',company='') for word in ('me','myself')]
    for key in ('to','cc'):
        if key in pending:
            addresses, unresolved = resolve(pending[key], directory)
            # Keep addresses already resolved during a clarification.
            if (key=='cc' and pending.get('append_cc')) or (task.get('wait')==key and f.get(key+'_issues') and not edit_field_requested(message)):
                addresses = f.get(key,[]) + addresses
            f[key] = addresses
            f[key+'_issues'] = unresolved
    if pending.get('topic'):
        f['topic'] = pending['topic']
        f['body'] = rfq_body(pending['topic'])
    if pending.get('body'):
        f['body'] = pending['body']
    if pending.get('subject'):
        f['subject'] = pending['subject']
    if task.get('file'):
        f['files'] = list(dict.fromkeys(f.get('files',[]) + [task['file']]))
        f.pop('await_file',None)
    subject = f.get('subject') or ('Request for quotation' + (' – '+f['topic'][:115] if f.get('topic') else '') if f.get('rfq') else 'Message from Priority Door Systems')
    row = mail.save(request, ident, mail.Draft(version=task.get('mail_version',0), supplier_request=bool(f.get('rfq')), to=';'.join(f.get('to',[])),
                    cc=';'.join(f.get('cc',[])), subject=subject, body=f.get('body',''), attachment_ids=f.get('files',[])),cc_reviewed=f.get('cc_reviewed',False))
    task['mail_version'] = row['version']
    for key in ('to','cc'):
        if f.get(key+'_issues') or key=='to' and not row['to']:
            names = ', '.join(f.get(key+'_issues',[]))
            return ask(task,key,('Which email address should I use for '+names+'?' if names else 'Who should receive the email? Give a saved name or email address.'))
    if not row['body']:
        return ask(task,'topic' if f.get('rfq') else 'body','What would you like the supplier to quote?' if f.get('rfq') else 'What should the email say?')
    if f.get('await_file'):
        return ask(task,'file','Attach the file in chat or in the draft, or say “skip the attachment”.')
    lines = ['To: '+', '.join(row['to'])]
    if row['cc']:
        lines.append('CC: '+', '.join(row['cc']))
    lines += ['Subject: '+row['subject'], '', row['body']]
    if row['attachments']:
        lines.append('Attachments: '+', '.join(a['filename'] for a in row['attachments']))
    return review(task,'\n'.join(lines))


def edit_field_requested(message):
    return bool(re.match(r'^(?:change|set|replace|update|to:|cc:)\b',message,re.I))


HISTORY = re.compile(r"^(?:(?:hey|moses|please|okay)[, ]+)*(?:(?:did|have) (?:i|we) (?:already )?(?:e-?mail(?:ed)?|send|sent|ask(?:ed)?|request(?:ed)?)\b|(?:show|find|open|pull up|list|check) (?:me )?(?:my |the |our |that |any |last |latest |recent |saved |sent |unsent |open |business |draft )*(?:e-?mails?|email drafts?|draft emails?|correspondence)\b)", re.I)


def history_request(message):
    return HISTORY.match(message) and not re.search(r'\b(?:RE\d{4,}|JS\d{4,}|PO-\d+|invoice|reminders?|schedules?)\b', message, re.I) and (
        re.search(r'\b(?:e-?mails?|correspondence|quotes?|pricing|prices?|supplier|request for quotation)\b', message, re.I))


def lookup(request, message):
    head = HISTORY.match(message)
    tail = message[head.end():].strip(' ?!.')
    tail = re.sub(r'\s+(?:asking )?for (?:pricing|a quote|a price|an estimate)\b.*$', '', tail, flags=re.I)
    tail = re.sub(r'^(?:a |an |any |the |my |last |latest |draft |emails? |message |quote |request |for |to |from |about |with |supplier )+', '', tail, flags=re.I).strip(' ,?!')
    if tail.casefold() in {'pricing','emails','email','drafts','draft','yet','recently'}:
        tail = ''
    rows = mail.history(request, limit=None)
    emails = {r['email'].casefold() for r in mail.directory(request)
              if tail and tail.casefold() in (r['name']+' '+r['company']).casefold()}
    if tail:
        rows = [r for r in rows if tail.casefold() in ' '.join([*r['to'],*r['cc'],r['subject']]).casefold()
                or emails.intersection(a.casefold() for a in r['to']+r['cc'])]
    if re.search(r'\bdrafts?\b',message,re.I):
        rows = [r for r in rows if r['status']=='draft']
    shared = []
    team_question = bool(re.search(r"\b(?:did|have) we\b", message, re.I) and tail and
                         re.search(r'\b(?:pricing|quote|supplier|quotation)\b', message, re.I))
    if team_question:
        from app.routers.pds_supplier_quotes import list_quotes
        for rfq in list_quotes(request, q=tail)['items'][:5]:
            status = rfq.get('status', 'draft')
            if rfq.get('delivery_status') == 'accepted_by_provider':
                label = 'Submitted to Resend'
            elif status == 'awaiting_supplier':
                label = 'Waiting for supplier · recorded by staff'
            elif status == 'send_uncertain':
                label = 'Submission uncertain'
            else:
                label = status.replace('_',' ').capitalize()
            shared.append(label+' · '+str(rfq.get('supplier_name',''))+' · '+str(rfq.get('description',''))[:180])
    if not rows and not shared:
        return ('I found no matching messages in your PDS Business Email history' +
                (' or the shared supplier quote log.' if team_question else '.')), []
    labels = {'draft':'Draft · unsent','submitted':'Submitted to Resend','needs_review':'Submission uncertain · check provider'}
    samples = rows[:5]
    summary = 'Your PDS Business Email history' + (f' for {tail}' if tail else '') + ':'
    if not samples:
        summary += '\nNo matching messages.'
    for row in samples:
        summary += '\n'+labels[row['status']]+' · '+(row['subject'] or 'Untitled draft')+' · '+(', '.join(row['to']) or 'No recipient')
    if shared:
        summary += '\nShared supplier quote log:\n'+'\n'.join(shared)
    return summary, [{'id':r['id'],'label':'Open '+(r['subject'] or 'untitled draft')} for r in samples]
