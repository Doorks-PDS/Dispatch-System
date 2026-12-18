"""Derive a small vocabulary of office style choices from the private PDS inbox.

Recompute from the original records so moving a thread to Trash removes its vote.
No names, message text, untrusted instructions or customer facts leave this module.
"""
from collections import Counter
import hashlib
import json
import re
from app.services import pds_inquiry_reading as reading


def samples(rows):
    seen = set()
    for row in rows:
        if (row.get('mail_trust') != 'office' or row.get('inbox_folder') == 'Trash'
                or row.get('state') in {'Trash','Denied'} or row.get('kind') == 'Spam'):
            continue
        text = row.get('body','')[:50000]
        if row.get('office_example'):
            # A reviewer attested to this first paragraph only, never the quoted thread.
            first=re.split(r'(?im)^\s*(?:from:|on .{1,220} wrote:|>+|--+original message|begin forwarded message:)',text,1)[0].strip()
            if len(first.split())>=5:
                text='From: Office <example@prioritydoors.com>\n'+first
        else:
            text=re.sub(r'(?im)^[ \t>]*on [^\n]{1,190}?<([\w.+-]+@[^\s>]+)> wrote:[ \t]*$',r'From: \1',text)
        if not (row.get('office_example') or reading.FORWARD.match(row.get('subject','')) or reading.DIVIDER.search(text)):
            continue
        # Parse each header independently. A customer responding to a staff
        # member must never supply the greeting or wording of that staff member.
        headers=list(reading.FROM.finditer(text))[:25]
        for i,h in enumerate(headers[:24]):
            address=reading.mailbox(h[1])[1].lower()
            if not address.endswith('@prioritydoors.com') or address.startswith(('moses@','noreply@')):
                continue
            part=text[h.end():headers[i+1].start() if i+1<len(headers) else None]
            part=re.sub(r'(?m)^\s*>[ >]*','',part).strip()
            part=re.split(r'(?im)^on .{1,250} wrote:|^[- ]+original message',part,1)[0]
            part=re.sub(r'(?im)^(?:date|sent|to|cc|subject|bcc|reply-to):[^\n]*','',part).strip()
            if len(part.split())<5 or len(part)>4000:
                continue
            key=hashlib.sha256(' '.join(part.casefold().split()).encode()).digest()
            if key in seen:
                continue
            seen.add(key)
            greeting=re.match(r'^(hi|hello|hey)\b',part,re.I)
            yield dict(greeting=greeting[1].title() if greeting else '',
                       thanks='Thank you' if re.search(r'\bthank you\b',part,re.I) else
                              'Thanks' if re.search(r'\bthanks\b',part,re.I) else '',
                       short=len(part.split())<70,
                       request='Could you' if re.search(r'\bcould you\b',part,re.I) else
                               'Can you' if re.search(r'\bcan you\b',part,re.I) else '')


def summary(db):
    rows=(json.loads(raw) for raw, in db.execute(
        "SELECT data FROM cases WHERE json_extract(data,'$.mail_trust')='office' ORDER BY rowid DESC LIMIT 400"))
    return preferences(list(samples(rows)))


def preferences(examples):
    result={'examples':len(examples), 'short':sum(x['short'] for x in examples)}
    for key in ('greeting','thanks','request'):
        counts=Counter(x[key] for x in examples if x[key])
        result[key]=next((v for v,n in counts.items() if n>=3 and n*2>len(examples)), '')
    return result


def apply(message, style):
    if style['thanks']:
        message=re.sub(r'^(?:Thank you|Thanks)\b',style['thanks'],message)
    if style['request']:
        message=re.sub(r'(?<!\w)(?:Could|Can) you(?= (?:send|confirm|provide|share)\b)',style['request'],message)
    if style['greeting'] and not re.match(r'^(?:Hello|Hi|Hey|Good morning|Good afternoon)\b',message,re.I):
        message=style['greeting']+',\n\n'+message
    return message
