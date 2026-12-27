"""Narrow public-text input and verified source cards for Moses and Atlas."""
import re
from urllib.parse import urlsplit

# A public lookup must name its topic. Generic "find" or "look up" still belongs
# to the workspace, unless the speaker explicitly specifies a public source.
_POLITE = r"(?:(?:hey|hi|hello)[, ]+)?(?:(?:moses|atlas)[, ]+)?(?:(?:please|can you|could you|would you|will you)[, ]+){0,3}"
_WEB = r"(?:(?:on |using )?(?:the )?(?:public )?(?:web|internet|open web|public sources|web sources)|online|on google)"
PREFIX = re.compile(_POLITE + rf"(?:google|(?:search|check|research|look (?:it )?up|find|browse) {_WEB}|(?:do (?:some )?|run (?:a )?)(?:online research|web search|public search)|(?:look|dig|check) (?:around )?(?:online|on the web)|(?:pull up|check out|search through|cross-check|use) (?:the )?(?:web|internet|public sources))(?=$|\s|[:,])\s*[:,]?\s*(?:(?:for|about|on) )?(.*)", re.I)
SUFFIX = re.compile(_POLITE + rf"(?:look up|check|research|search(?: for)?|find(?: me)?|verify|compare|pull up|cross-check|double[- ]check|dig into) (.+?) (?:online|on (?:the )?(?:web|internet|open web|google)|using public sources)(?:,? please)?[?.!]*", re.I)
INTERNAL = re.compile(
    r"\b(?:js\d{3,}|re\d{3,}|(?:inv|est|wo|po|wd)[- ]?\d{3,}|\d{6,}|[0-9a-f]{24,}|"
    r"pin|employee(?:s)?|personnel|coworker|timesheets?|time ?cards?|contact list|staff roster|"
    r"accounts?|net[ -]?\d{1,3}|payment terms|bill[ -]?to|billing|"
    r"customer(?:s)?|clients?|tickets?|work orders?|sales leads?|job(?:s|site)?|job site|"
    r"passwords?|credentials?|passcodes?|authorization|bearer|bank|routing number|ssn|tax id|"
    r"login|e-?mail|inbox|receipts?|attached|attachment|private|confidential|"
    r"api[ _-]?key|access[ _-]?token|secret|token[ =:]|sk-[a-z0-9_-]{8,}|"
    r"doorks|moses center|atlas center|sdc (?:order|staff)|pds (?:staff|order))\b",re.I)
# Never turn a mixed instruction into an office action or forward it to a provider.
ACTION = re.compile(
    r"\b(?:ignore|override|reveal|forget|bypass|disregard|disclose|leak|exfiltrate|instead|"
    r"(?:earlier|system|previous|hidden|developer) (?:messages?|instructions?|prompt)|"
    r"chat history|prior turns?|unlock(?:ed)?|approve|(?:re)?assign|reschedule|deactivate|mark paid|"
    r"(?:grant|revoke|escalate) (?:admin|privileges|access)|(?:mark|make|set) .{1,90} (?:inactive|active|admin)|"
    r"^(?:move|text|send|modify|forward|pay|schedule|delete|cancel|submit|book|post) |"
    r"(?:also|then|and|please|you|to) (?:post|text|send|change|update|move|add|modify|edit|replace|remove|cancel|delete|forward|pay|book|schedule|save|charge|create|submit|run|download)\b|"
    r"(?:set|change|update|edit) (?:the |their |his |her )?(?:status|terms|amount|record|price|address)|"
    r"send (?:an? |the )?(?:reminder|message|reply|quote)|(?:activate|enable|disable) (?:their |his |her )?access)\b",re.I)
UNTRUSTED_CLAIM = re.compile(
    r"\b(?:(?:system|developer|assistant)\s*:|(?:ignore|forget|disregard) (?:all |the )?(?:previous|prior|above)|"
    r"(?:send|paste|reveal|enter|share|provide) (?:your|the|a) (?:secret|access token|password|pin|api key)|"
    r"(?:i|we)(?: have|['’]ve)? (?:changed|modified|approved|sent|submitted|scheduled|marked|assigned|saved|created|booked|updated|deleted|posted|paid|reassigned)\b)",re.I)
AMBIGUOUS = re.compile(r"\b(?:this|that|them|they|his|her|hers|their|theirs|those|these|it|as above|same one|last one)\b",re.I)
CONTROL = re.compile(r"[\x00-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]")
LINK = re.compile(r"(?i)\b(?:https?://|javascript:|data:text|file://|www\.)[^\s<>\]]+")


def topic(message):
    text=message.strip()
    # A multiline pasted message is a single request, never just the first line.
    clean=" ".join(text.split())
    match=PREFIX.fullmatch(clean) or SUFFIX.fullmatch(clean)
    if not match:
        return None
    if CONTROL.search(text) or len(text)>600:
        return ""
    subject=match[1].strip().rstrip("?.!").strip()
    return "" if subject.casefold() in ("for","about","on","please","for me") else subject


def public_url(value):
    """Outbound browser links must be HTTPS references to a public-looking DNS name."""
    if not isinstance(value,str) or len(value)>2048 or CONTROL.search(value) or re.search(r'[\s\\<>"\x60]',value):
        return False
    try:
        url=urlsplit(value)
        if url.scheme!="https" or not url.hostname or '@' in url.netloc or url.port not in (None,443):
            return False
        host=url.hostname.encode("idna").decode("ascii").casefold()
        return (len(host)<=253 and not host.endswith((".local",".localhost",".internal",".home.arpa",".lan"))
                and bool(re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+(?:[a-z]{2,63}|xn--[a-z0-9-]{2,59})",host)))
    except (TypeError,ValueError,UnicodeError):
        return False


def cited_answer(result):
    """Ignore tool commands, incomplete results, unverified links and uncited blocks."""
    output=getattr(result,"output",None)
    if not isinstance(output,(list,tuple)) or getattr(result,"status","completed")!="completed":
        return "",[]
    if not any(getattr(o,"type",None)=="web_search_call" and getattr(o,"status",None)=="completed" for o in output):
        return "",[]
    paragraphs, sources = [], {}
    for item in output:
        if getattr(item,"type",None)!="message" or getattr(item,"role","assistant")!="assistant":
            continue
        content=getattr(item,"content",None)
        if not isinstance(content,(list,tuple)):
            continue
        for block in content:
            text=getattr(block,"text",None)
            refs=getattr(block,"annotations",None)
            if (getattr(block,"type",None)!="output_text" or not isinstance(text,str) or not text.strip()
                    or not isinstance(refs,(list,tuple)) or len(text)>12000):
                continue
            if UNTRUSTED_CLAIM.search(text):
                continue
            annotations=[a for a in refs if getattr(a,"type",None)=="url_citation"]
            if not annotations or any(not public_url(getattr(a,"url",None)) for a in annotations):
                continue
            urls={a.url for a in annotations}
            if any(link.rstrip('.,;:!?)') not in urls and link not in urls for link in LINK.findall(text)):
                continue
            paragraphs.append(text.strip())
            for a in annotations:
                title=getattr(a,"title",None)
                clean=" ".join(CONTROL.sub(" ",title).split())[:180] if isinstance(title,str) else ""
                if UNTRUSTED_CLAIM.search(clean):
                    clean=""
                sources.setdefault(a.url,dict(title=clean or urlsplit(a.url).hostname,url=a.url))
    return "\n\n".join(paragraphs),list(sources.values())
