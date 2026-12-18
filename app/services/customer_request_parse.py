"""Extract a single direct customer instruction for office review. No identity or write authority."""
import re

from app.services import pds_billing_replies as billing, pds_inquiry_reading as reading
from app.services.pds_estimate_replies import latest_response


# Match the entire current request. Reject conditional language, competing destinations,
# new payment instructions, commentary and historical examples by default.
INTRO = re.compile(
    r"^(?:(?:hi|hello|hey|good (?:morning|afternoon))(?: [a-z'-]{1,32})?[,!.] +)?"
    r"(?:(?:can|could|would|will) you |(?:i|we) (?:need|want|would like) you to )?"
    r"(?:please )?(?:(?:going forward|from now on)[, ]+)?", re.I)
TERM = r"net[ -]?([1-9]\d{0,2})"
TERMS = re.compile(
    r"(?:(?:update|change|correct|set|switch|adjust) (?:our |my |the )?(?:payment |invoice |billing )?terms? "
    rf"(?:from {TERM} )?to |(?:our |my |the )?(?:payment |invoice |billing )terms? (?:should|need to) be )"
    rf"{TERM}(?:,? (?:instead of|rather than|not) {TERM})?", re.I)
TARGET = rf"(?:(?:this e-?mail(?: address)?|this address)(?:[: ]+{billing.ADDRESS.pattern})?|{billing.ADDRESS.pattern})"
INVOICES = r"(?:(?:all|our|my|the|your|future|new) ){0,4}invoices"
EMAIL = re.compile(
    rf"(?:(?:send|submit|e-?mail|direct|route) {INVOICES} (?:directly )?to {TARGET}|"
    rf"(?:update|correct|change|set) (?:our |the |my )?(?:invoicing|billing|invoice|a/?p) "
    rf"e-?mail(?: address)? to {TARGET}|use {TARGET} for {INVOICES}|"
    rf"{INVOICES} (?:should|must) (?:go|be (?:sent|emailed)) to {TARGET})"
    r"(?: (?:going forward|from now on))?", re.I | re.ASCII)
RISK = re.compile(
    r"\b(?:fraud|spoof\w*|suspicious|wire|bank\w*|ach|routing|remit\w*|refund|redirect|urgent|confidential|"
    r"phish\w*|do not|don['’]t|ignore|disregard|cancel\w*|old|incorrect|wrong)\b|https?://", re.I)


def parse(subject: str, body: str) -> dict | None:
    """Read the latest direct message only. A 'sender' target still requires verification."""
    if reading.FORWARD.match(subject) or RISK.search(subject):
        return None
    head = latest_response(body)
    if not head.strip() or len(head) > 4000:
        return None
    # Keep negations and caveats, even if they appear on a separate line.
    text = " ".join(head.split()).rstrip(" .!?")
    text = re.sub(r"[,!.? ]+(?:many )?(?:thanks|thank you)$", "", text, flags=re.I)
    if RISK.search(text):
        return None
    from app.services.document_requests import default_address
    if address_change:=default_address(subject,head):
        return address_change
    request = INTRO.sub("", text, count=1)
    terms = TERMS.fullmatch(request)
    if terms:
        before, value, after = terms.groups()
        if (before and after) or value in (before, after):
            return None
        previous = before or after
        return dict(field="payment_terms", value=f"Net {value}", previous=f"Net {previous}" if previous else "")
    if EMAIL.fullmatch(request):
        found = billing.ADDRESS.search(request)
        if found and (".." in found[0] or re.search(r"(?:^|[.@])[-.]|[-.][.@]", found[0])):
            return None
        return dict(field="invoice_email", value=found[0].casefold() if found else "sender", previous="")
    return None


def forwarded(subject, body, sender):
    """Extract a single office-forwarded request. The caller must separately verify the envelope."""
    source, original, cover = reading.forward(subject, body, sender)
    if not source.get("original_sender") or len(reading.FROM.findall(body))!=1:
        return None
    if reading.DIVIDER.sub("",cover).strip() or not reading.FORWARD.match(subject):
        return None
    if RISK.search(subject) or RISK.search(original[:1500]):
        return None
    clean = re.sub(r"(?im)^[ \t>]*(?:sent|date|cc|subject|to):[^\n]*", "", original).strip()
    clean = re.sub(r"(?m)^[ \t]*>[ \t]?", "", clean)
    return parse(reading.FORWARD.sub("",subject),clean)
