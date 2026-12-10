"""Inspect implemented PDS workflows for Atlas without opening a customer workspace."""
import re
from starlette.routing import NoMatchFound

# Route names and placeholders only. The review never invokes an operational route.
CHECKS = (
    ("Dispatch and work orders", r"dispatch|work orders?", (
        ("create_job", {}, "Dispatch intake saves the ticket and assigns its job number."),
        ("update_job", {"job_id": "example"}, "Scheduling edits the existing ticket."),
        ("add_completion", {"job_id": "example"}, "Field paperwork attaches to that same job."))),
    ("Estimates, invoices and customer communication", r"estimat|invoic|communicat|email", (
        ("read_document_routing", {}, "Business Settings controls invoice ownership, door specialties and estimate rotation."),
        ("billing_tickets", {}, "My Draft Board shows assigned work and drafts the signed-in employee created."),
        ("prepare_ticket", {"kind":"invoice","job_id":"example"}, "The Draft Board prepares an editable working copy."),
        ("review_ticket_email", {"kind":"invoice","job_id":"example"}, "Office can review recipients and the saved document."),
        ("confirm_ticket_email", {"kind":"invoice","job_id":"example"}, "Sending uses a separate confirmation."))),
    ("Purchase orders and receiving", r"inventory|receiv|purchase orders?", (
        ("list_receiving", {"platform":"pds"}, "Receiving lists purchase orders and their outstanding quantities."),
        ("receive_po", {"platform":"pds","po_id":"example"}, "Receiving records incoming quantities against the purchase order."),
        ("preview_service_parts", {}, "Data Import previews commercial service parts before they are added."))),
)
PLAN = "1. Review dispatch and work orders.\n2. Review estimates, invoices and customer communication.\n3. Review purchase orders and receiving."
FOLLOW = re.compile(r"(?:(?:yeah|yes|okay|ok|please|sure|go ahead|and|with|do|start|check|review|run|let.s)[, ]+)*(?:step|item|number) (one|two|three|[1-9])(?:\s*(?:,|and)?\s*(?:lmk|let me know|please|now|first))?[.!? ]*", re.I)


def review(request, payload):
    text = payload.message.strip()
    if re.search(r"recommend|what.*improv|what.*automat", text, re.I) and re.search(r"doorks|dorks|PDS", text, re.I) and re.search(r"work ?flow|office|dispatch|automation", text, re.I):
        return PLAN + "\nI’d start by checking the dispatch path already installed in Doorks."
    ordinal = re.fullmatch(r"(?:(?:actually|no|sorry|please|let.s|go with|do|try|the)[, ]+)*(first|second|third)(?: one| step| item)?(?: instead| please)?[.!? ]*", text, re.I)
    match = FOLLOW.fullmatch(text)
    if not payload.saved_thread:
        return None
    recent = payload.history[-8:]
    if not any(re.search(r"\b(?:pds|doorks|dorks)\b", t.get("content",""), re.I) for t in recent):
        return None
    replies = [t.get("content", "") for t in recent if t.get("role") == "assistant"]
    if not replies:
        return None
    previous = replies[-1]
    if ordinal:
        number = ('first','second','third').index(ordinal[1].lower())+1
    elif match:
        number = {"one": 1, "two": 2, "three": 3}.get(match[1].lower()) or int(match[1])
    elif PLAN in previous and re.fullmatch(r"(?:yes|yeah|sure|okay|ok|go ahead)(?:[, ]+(?:go ahead|please|go for it|do it))?(?:,? I agree[^.!?]{0,110})?[.!? ]*", text, re.I):
        number = 1
    else:
        return None
    if " · installed workflow" in previous:
        previous = next((reply for reply in reversed(replies[:-1]) if PLAN in reply), "")
    steps = re.findall(r"(?m)^\s*(?:\*\*)?\d+[.)]\s*(.+)", previous)
    if not steps or number > len(steps):
        return None
    step = steps[number-1]
    chosen = next((row for row in CHECKS if re.search(row[1],step,re.I)), None)
    if not chosen:
        return None
    router = request.app
    if not hasattr(router, "url_path_for"):
        return "I couldn’t inspect the installed application routes in this session."
    lines = []
    for name, params, detail in chosen[2]:
        try:
            router.url_path_for(name, **params)
        except NoMatchFound:
            lines.append("Missing route: " + name)
        else:
            lines.append(detail)
    return chosen[0] + " · installed workflow\n" + "\n".join(lines) + "\nThis check covers the application routes. Customer records and provider delivery are checked in PDS."
