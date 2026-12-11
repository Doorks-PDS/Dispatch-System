"""Append the PDS AI disclosure without changing the message's reply routing."""
from email.utils import parseaddr
from html import escape
import re

from app.services.pds_mail_routing import MOSES

SIGN_OFF = "Thank you,\nPriority Door Systems"
DEPARTMENTS = {
    "estimate": "estimates@prioritydoors.com",
    "invoice": "invoice@prioritydoors.com",
    "reception": "reception@prioritydoors.com",
}


def disclosure(department):
    return ("(Reply here to Moses, the AI assistant built by our owner Jason and monitored daily by our office, "
            f"or email {DEPARTMENTS[department]} to reach our team directly.)")


def split_disclosure(text):
    body, _, last = text.rstrip().rpartition("\n\n")
    for department in DEPARTMENTS:
        note = disclosure(department)
        previous = note.replace("built by our owner Jason and monitored daily by our office", "Jason Brewster built and our office monitors")
        if last in (note, previous):
            return body, department
    return text.rstrip(), None


def signed_text(text, department=None):
    body, previous = split_disclosure(text)
    if not body:
        return ""
    # Preserve departmental and personal sign-offs, including the contact block below them.
    if not re.search(r"(?im)^(?:priority door systems|moses|thank you,|thanks,|regards,|best,)\s*$", body):
        body += "\n\n" + SIGN_OFF
    return body + "\n\n" + disclosure(department or previous or "reception")


def apply(payload):
    if parseaddr(payload.get("from") or "")[1].casefold() != MOSES:
        return
    original = payload["text"]
    text = signed_text(original)
    if not text:
        return
    payload["text"] = text
    html = payload.get("html")
    if not html:
        return
    body, department = split_disclosure(text)
    address = DEPARTMENTS[department]
    note = escape(disclosure(department)).replace(address, f'<a href="mailto:{address}">{address}</a>')
    footer = f'<p data-pds-moses-disclosure="1" style="font-size:12px;line-height:1.45;color:#4b5563">{note}</p>'
    existing = re.search(r'<p\b[^>]*\bdata-pds-moses-disclosure="1"[^>]*>.*?</p>',html,re.I|re.S)
    if existing:
        payload["html"] = html[:existing.start()] + footer + html[existing.end():]
        return
    if body != split_disclosure(original)[0]:
        footer = "<p>" + escape(SIGN_OFF).replace("\n", "<br>") + "</p>" + footer
    end = re.search(r"</body\s*>", html, re.I)
    at = end.start() if end else len(html)
    payload["html"] = html[:at] + footer + html[at:]
