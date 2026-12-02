"""Customer message edits are reviewed against a single saved ticket and delivery channel."""
import re

ORDERS={"first":1, "one":1, "1":1, "second":2, "two":2, "2":2, "third":3, "three":3, "3":3}
ORDINAL=("","first","second","third")
STOP=re.compile(r"\b(?:(first|second|third) (?:job|stop)|(?:job|stop) (?:number |#\s*)?(one|two|three|[123]))\b",re.I)
CHANNEL=re.compile(r"\b(by text|via text|by sms|via sms|sms|text message|send (?:a |the )?text|text (?!(?:will|should|are)\b)(?:the |this |that |our |their |them|him|her)|by email|via email|email(?: (?:the |them|him|her))?)\b",re.I)
ATTACH=re.compile(r"\b(?:attach(?:ing|ed)?|enclos(?:e|ing)|include|with)\s+(?:(?:a|the|their|our|saved|signed|latest|copy of|PDF of)\s+)*(estimate|quote|proposal|invoice|RE\d{5,}|JS\d{5,})\b(?:\s*#?\s*((?:RE|JS)\d{5,}))?",re.I)


def channel(message,previous):
    if re.fullmatch(r"(?:actually[, ]+)?(?:use |by |via )?(?:text|sms)(?: instead)?[.!]?",message,re.I):
        return "sms"
    instruction=re.split(r"[,;]?\s+(?:saying|letting|and tell|and let|that (?:we|they|the|our|your)|(?:our|the) (?:techs|technicians) will)\b",message,maxsplit=1,flags=re.I)[0]
    if re.search(r"\b(?:send (?:a |the )?text|(?:^|please |you |and )text\s+(?!will\b|should\b|are\b))",instruction,re.I):
        return "sms"
    choices=CHANNEL.findall(instruction)
    if not choices:
        return previous or "email"
    return "email" if "email" in choices[-1].lower() else "sms"


def wording(message,body,previous):
    if re.match(r"^(?:actually[, ]+|make (?:that|it) |change .{0,30} to |say )",message,re.I):
        changed=re.search(r"\b(?:after lunch|before lunch|around midday|midday|around noon|noon|(?:around|at|after|before) \d{1,2}(?::\d\d)?\s*(?:[ap]\.?m\.?)?|tomorrow morning|early afternoon|late afternoon)\b",message,re.I)
        if changed and previous:
            timing = re.compile(r"\b(?:around midday|midday|around noon|noon|after lunch|before lunch|early afternoon|late afternoon|(?:around|at|after|before) \d{1,2}(?::\d\d)?\s*(?:[ap]\.?m\.?)?)\b",re.I)
            if timing.search(previous):
                return timing.sub(lambda _:changed[0],previous,count=1)
    if not body:
        clause=re.search(r"\b(?:say(?:ing)?|let .{1,60}? know|tell (?:them|the contact)|(?:contact|customer) .{0,70}?(?:that|they(?:'re| are| will)))\s+(?:that\s+)?(.+)",message,re.I)
        if clause:
            body=clause[1]
        elif (start:=re.search(r"\b(?:the (?:techs|technicians)|techs|they(?:'re| are| will)|we(?:'re| will))\b",message,re.I)):
            body=message[start.start():]
    body=re.sub(r"^[, :.-]+","",body or "")
    body=re.sub(r"\b(?:and |please )?$","",body,flags=re.I).strip(" ,;")
    stop=STOP.search(body)
    if stop and (stop[1] or stop[2]).lower() not in {"first","one","1"}:
        order=ORDERS[(stop[1] or stop[2]).lower()]
        if re.fullmatch(r"(?:they(?:'re| are| will be)|you(?:'re| are)|we(?:'re| are)|your (?:visit|service visit) is)?\s*(?:schedule[d]?\s*)?(?:for |as |the |our )*(?:first|second|third) (?:job|stop)|(?:.*?)\b(?:job|stop) number (?:one|two|three)",body[:stop.end()],re.I):
            body=f"Your service visit is our {ORDINAL[order]} stop"+body[stop.end():]
    body=re.sub(r"[ ,;]*(?:and |\. )?(?:the )?(?:text|techs|technicians) will be (?:on ?site|there)\b", ". Our technicians expect to arrive",body,flags=re.I).lstrip(". ")
    body=re.sub(r"^(?:they(?:'re| are| will be)) scheduled", "Your service visit is scheduled",body,flags=re.I)
    return body.strip().rstrip("?")
