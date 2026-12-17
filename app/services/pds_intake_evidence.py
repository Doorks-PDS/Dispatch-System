"""Extract the service request and its parties from office mail."""
import re
from email.utils import parseaddr

from app.services import pds_inquiry_reading as reading


def followup_kind(subject, newest, files=()):
    """Identify changes to existing work from the sender's own words only."""
    reply = bool(re.match(r'^\s*(?:(?:fw|fwd)\s*:\s*)*re\s*:', subject, re.I))
    topic = re.sub(r'^\s*(?:(?:re|fw|fwd)\s*:\s*)+', '', subject, flags=re.I)
    text = ' '.join(newest.split())
    work = r'\b(?:work order|WO[-# ]+\d+|dispatch|service (?:request|call)|job|ticket|appointment|visit|repair)\b'
    purchase = r'\b(?:purchase order|PO\s*[-#:]?\s*\d+)\b'
    is_work = re.search(work, topic, re.I)
    is_po = re.search(purchase, topic, re.I)
    other_document = re.search(r'\b(?:invoice|JS\d{4,}|estimate|RE\d{4,}|quote|bill|shipment|tracking|payment)\b',topic,re.I)
    # Only direct requests or status notices, not cancellation policies in a footer.
    cancel = (r'(?:^|[.!?]\s+|,\s+)(?:please |(?:can|could|would) you (?:please )?)?'
              r'cancel (?:this|our|the|my|that|it|work order|visit|appointment|purchase order|PO|WO)\b'
              r'|\b(?:work order|service request|visit|appointment|purchase order|order|WO|PO|job)'
              r'(?:[ \t]*[-#:]?[ \t]*[\w-]{0,32}\d[\w-]{0,32})?\s+(?:(?:has been|was|is) )?cancel(?:led|ed)\b')
    notice = text if reply else topic + '\n' + text
    stopped = (re.search(cancel, text, re.I)
               or not reply and re.search(cancel, topic, re.I)
               or not reply and re.match(r'^(?:cancelled|canceled|cancellation)\b',topic,re.I))
    if stopped and (is_po or re.search(purchase, text, re.I)) and not re.search(r'\b(?:work order|WO[-# ]+\d+|service request)\b',topic,re.I):
        return 'Purchase order correspondence'
    if re.search(r"\b(?:do not|don['’]t|no need to) (?:dispatch|send (?:out )?(?:someone|a tech(?:nician)?))\b", notice, re.I):
        return 'Work order correspondence'
    if not (is_work or re.search(work, text, re.I)) or other_document or is_po:
        return ''
    if stopped or is_work and '?' not in text and re.search(r'\b(?:assigned to another vendor|(?:job|work order|service request) '
                            r'(?:is|was|has been) (?:already )?(?:completed|closed))\b', notice, re.I):
        return 'Work order correspondence'
    if re.search(r"\b(?:(?:can|could) (?:we|you)|please|need to|would like to) (?:please )?reschedule\b"
                 r"|\b(?:reschedule|move) (?:the |our |this |my )?(?:appointment|visit|service call)\b"
                 r"|\b(?:can|could) you confirm (?:the |our |your )?(?:technician|tech)(?:['’]s)? arrival time\b", text, re.I):
        return 'Schedule inquiry'
    # A bare acknowledgment or empty reply must not reissue the quoted request.
    if reply and is_work and not files and (not text or re.fullmatch(
            r'(?:(?:got it|thanks|thank you|received|understood|sounds good|ok(?:ay)?)[,!. ]*)+', text, re.I)):
        return 'Work order correspondence'
    return ''


def provider_dispatch(subject, body, order):
    if not order or not (order.get("address") or order.get("site")):
        return False
    # Only inspect the current request. Replies may quote an entire previous dispatch.
    _, original, _ = reading.forward(subject, body, "")
    current = re.split(r"(?im)^\s*(?:from:|on .+ wrote:|--+original message--+)", original or body, 1)[0]
    return bool(re.search(r"\b(?:dispatched|assigned|issued)\s+(?:(?:you|a|an|the|new)\s+)*work order\b", current, re.I)
                or re.search(r"\bwork order(?:\s+[#\w-]+){0,3}\s+(?:(?:has been|was|is)\s+)?(?:assigned|dispatched) to (?:you|your (?:team|company))\b",current,re.I)
                or (re.search(r"\bdispatch from\b", subject, re.I) and order.get("acceptance_required")
                    and not re.match(r"(?i)^\s*re\s*:", subject)))


def dispatch_scope(body, order):
    lines = [re.sub(r"^[\s>*•-]+", "", ln).strip() for ln in body.splitlines()]
    labels = r"(?:problem(?: description)?|description(?: of work)?|issue(?: description)?|work (?:requested|description)|requested work|scope(?: of work)?|service requested)"
    for i, line in enumerate(lines):
        match = re.match(labels + r"\s*:\s*(.*)$", line, re.I)
        if not match:
            continue
        parts = [match[1]] if match[1] else []
        for following in lines[i+1:]:
            if not following and not parts:
                continue
            if not following or re.match(r"[\w /-]{2,45}:|(?:accept|decline|reject|click here|tracking notifications?|thank you|regards)\b", following, re.I) or "http" in following:
                break
            parts.append(following)
        value = " ".join(parts).strip()
        if value and not re.search(r"https?://|\bclick (?:here|the link)", value, re.I):
            return value[:2500]
    scope = order.get("scope") or ""
    if scope and not re.search(r"https?://|accept.{0,35}decline", scope, re.I):
        return scope
    trade = next((ln.split(":", 1)[1].strip() for ln in lines if re.match(r"trade\s*:", ln, re.I)), "")
    if trade and len(trade) < 60 and not re.search(r"https?://|<|>",trade,re.I):
        return f"{trade} service" + (f" at {order['site']}" if order.get("site") else "") + "."
    return ""


def signed_copy(subject, body, sender):
    source, original, _ = reading.forward(subject, body, sender)
    author = source.get("original_sender") if source else sender
    if not parseaddr(author or "")[1].casefold().endswith("@prioritydoors.com"):
        return False
    latest = re.split(r"(?im)^\s*(?:from:|on .+ wrote:|--+original message--+)", original or body, 1)[0]
    work_site,work_scope=topic_fields(subject)
    if not (work_site and work_scope or re.search(r"\bcustomer(?:'s)? (?:purchase order|PO)\b",subject+" "+latest,re.I)):
        return False
    return bool(re.search(r"\b(?:PO|purchase order)\s*#?\s*\d+", subject, re.I)
                and re.search(r"\b(?:signed|executed)\s+(?:customer\s+)?(?:PO|purchase order)\b", latest, re.I))


def returned_customer_po(subject, body, sender, files):
    if not all(topic_fields(subject)) or not re.search(r'\bPO\s*#?\s*\d+\b',subject,re.I):
        return False
    source, original, _ = reading.forward(subject,body,sender)
    author = parseaddr(source.get('original_sender') or sender)[1].casefold()
    if '@' not in author or author.endswith('@prioritydoors.com') or not any(f.lower().endswith('.pdf') for f in files):
        return False
    newest = re.split(r'(?im)^\s*(?:>|from:|on .+ wrote:|begin forwarded message:|[- ]*(?:original message|forwarded message)[- ]*)',original or body,1)[0]
    message = ' '.join(reading.email_request_text(newest).split())
    if re.search(r'\b(?:disregard|ignore|void(?:ed)?|cancel(?:led|ed)?|on hold|do not proceed)\b',message,re.I):
        return False
    return bool(re.search(
        r'(?:^|[.!]\s+|(?:hi|hello|good morning|good afternoon)(?: [\w -]{1,40})?,\s+)'
        r'(?:the|our) (?:fully executed|countersigned) (?:copy|PO|purchase order) is attached\b(?!\s*\?)',
        message,re.I))


def topic_fields(subject):
    chunks = [part.strip() for part in subject.split("|")]
    address = next((part for part in chunks if re.fullmatch(r"\d{1,7}\s+[\w .,'#-]{2,100}", part)), "")
    scope = re.sub(r"^priority\s*[-–]\s*", "", chunks[-1], flags=re.I) if address and len(chunks) >= 3 and chunks[-1] != address else ""
    return address, scope
