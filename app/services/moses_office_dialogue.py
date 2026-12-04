"""Plain-language questions and conversation controls for the PDS chat."""
import re

from fastapi import HTTPException

LOCAL_DOCUMENT = re.compile(r"\b(JS\d{5,}|PO-\d{5,})\b", re.I)
DOC_TYPES = {"estimate": "estimate", "quote": "estimate", "invoice": "invoice", "purchase order": "purchase order"}
CANCEL = re.compile(
    r"(?:(?:actually|sorry|no|nope|never mind)[, ]+)*(?:please )?(?:scratch (?:it|that|this)(?: (?:task|request|draft))?|cancel(?: (?:it|that|this|the|my|current)(?: (?:task|request|draft))?)?|"
    r"never\s?mind|forget it|don't (?:send|save) (?:it|that)|do not (?:send|save) (?:it|that)|"
    r"drop that|stop(?: that)?|reset(?: (?:current|this) task)?|no(?: thanks)?|nope)[.!, ]*", re.I)
RECAP = re.compile(r"(?:before (?:I|we) (?:confirm|approve|save)[, ]+)?(?:(?:can|could|would) you )?"
                   r"(?:please )?(?:walk me through (?:it|that|this)(?: before you (?:save|send|file) it)?|"
                   r"(?:what (?:will you|are you (?:going|about) to) (?:change|save|send|file)|"
                   r"what (?:did you|do you) have (?:so far|on that one)|what am I (?:approving|confirming))|"
                   r"(?:recap|summarize|read back|repeat) (?:it|that|the (?:plan|request|changes|details|draft)))"
                   r"[?!. ]*", re.I)
WHY = re.compile(r"(?:why (?:do you need|are you asking (?:me )?for) (?:that|this|that detail|the [a-z ]+)|what do you (?:mean|need) (?:by that|from me))[?!. ]*",re.I)

def reason(task):
    field = task.get("wait")
    if field in {"address","customer","job","document_job","names","supplier","name"}:
        return "I need to identify the right "+{"address":"jobsite","customer":"customer","job":"ticket","document_job":"ticket","names":"crew","supplier":"supplier","name":"person"}[field]+" before I can continue."
    if field == "tax_rate":
        return "The subtotal is known. I need the applicable rate or jobsite to calculate the tax."
    if task["kind"] == "delivery":
        return "A PO number and packing slip identify the delivery. The received quantity lets the office check it against the order."
    if task["kind"] == "form":
        return "That detail goes on the completion or recommendation form for this visit."
    if task["kind"] == "reception_intake":
        return "The dispatcher needs that detail to make the service ticket useful to the technician."
    return "That detail is missing from the current request."

FOLLOWUP_DOC = re.compile(r"(?:and |(?:what|how) about |check |look up )?(?:the |invoice |PO )*(JS\d{5,}|PO-\d{5,})[?!. ]*", re.I)
RESUME = re.compile(r"(?:resume|continue|go back to|pick up|return to) (?:my |the |that |our )?(.+?)(?: task| draft)?[.!? ]*", re.I)
TASK_NAMES = {"reception_intake":"service call", "business_email":"email draft", "form":"completion form",
              "supplier_bill":"supplier bill", "delivery":"packing slip", "schedule":"scheduling",
              "ticket_detail":"ticket edit", "update":"customer message", "purchase_order":"purchase order"}

def resume_kind(message, paused):
    match = RESUME.fullmatch(message)
    if not match:
        return ""
    query = match[1].casefold().strip().replace("_", " ")
    aliases = {"new job":"reception_intake", "dispatch ticket":"reception_intake", "quote":"estimate",
               "technician paperwork":"form", "job assignment":"schedule", "crew assignment":"schedule"}
    requested = aliases.get(query)
    for kind in paused:
        if requested == kind or query in {kind.replace("_", " "), TASK_NAMES.get(kind)}:
            return kind
    return ""

def intent(message):
    if re.fullmatch(r"(?:hey moses[, ]+)?(?:what can you (?:help (?:us|me) (?:do|with)|do)(?: (?:in|for|at) (?:the |our )?office| for me| here| today)?|how can you help(?: me| us)?|"
                    r"what (?:kind of )?(?:things|tasks) can I (?:ask you to do|give you))[?!. ]*", message, re.I):
        return "office_help"
    if re.match(r"^(?:what (?:would happen|happens) if|what if|suppose)\b",message,re.I) and re.search(r"\b(?:move[d]?|reschedul(?:e|ed))\b",message,re.I):
        return "explain_move"
    if LOCAL_DOCUMENT.search(message) and re.search(r"\b(?:QuickBooks|QB)\b",message,re.I) and re.search(r"^(?:(?:can|could|would) you (?:please )?)?(?:what|which|where|did|has|is|look up|pull(?: up)?|find|show|check)\b",message,re.I):
        return "qb_reference"
    if re.match(r"^(?:which|what|show|list|find)\s+(?:me\s+)?(?:the\s+)?(?:saved\s+)?(?:estimate|quote|invoice|purchase order)s?\b",message,re.I) and re.search(r"\b(?:on|for|linked to|tied to)\b",message,re.I) and re.search(r"\b(?:job|ticket)\b",message,re.I):
        return "job_documents"
    return ""


def inventory_question(message):
    return re.fullmatch(r"(?:how many (?:different )?(?:parts|items) (?:are (?:there )?in|do we have in) (?:our |the )?inventory|what(?:’s|'s| is) our inventory count)[?! .]*", message, re.I)

def reply(request, kind, message, pointer):
    role = request.state.auth_role
    if kind == "office_help":
        if role not in {"office","office_admin"}:
            return "I can show your assigned stops, help you fill out a completion or recommendation form, or help log your time. Which would you like to start with?", []
        return ("I can take a service call, schedule a crew, draft an estimate, invoice or PO, look up a QuickBooks number, "
                "or help file a receipt or packing slip. For example, tell me the customer and what the caller reported. "
                "I’ll ask for anything missing and show you the ticket before saving it."), []
    if kind == "explain_move":
        return "Moving a visit changes its scheduled date. The move workflow shows the visit and proposed date for review before saving. Which visit would you like to look at?", []
    if kind == "inventory_count":
        if role not in {"office", "office_admin"}:
            raise HTTPException(403, "Office access is required for the company inventory count.")
        from app.routers.pds_van_stock import overview
        catalog = overview(request)["catalog"]
        counted = [item for item in catalog if item["stock_recorded"]]
        units = sum(item["warehouse"] for item in counted)
        vans = sum(item["van_total"] for item in catalog)
        warehouse = f"{units:g} warehouse units recorded across {len(counted)} items" if counted else "No warehouse quantities recorded"
        catalog_label = "item" if len(catalog) == 1 else "items"
        return f"Inventory has {len(catalog)} catalog {catalog_label}. {warehouse}. Van records show {vans:g} units.", []
    if role not in {"office", "office_admin"}:
        raise HTTPException(403, "Office access is required to look up billing documents.")
    if kind == "qb_reference":
        from app.services.pds_desktop_references import document_aliases
        local = LOCAL_DOCUMENT.search(message)[1].upper()
        entity = "invoice" if local.startswith("JS") else "supplier_po"
        ref = document_aliases(request).get(entity+":"+local)
        if not ref:
            return f"Doorks has no returned QuickBooks number on file for {local}. QuickBooks Hub → Activity shows the posting status.", []
        status = "Confirmed in Doorks." if ref["confirmed"] else "QuickBooks returned this number. It still awaits confirmation in Doorks."
        return f"{local} → QuickBooks #{ref['number']}. {status}", []
    from app.services import moses_schedule_lookup as schedule
    match = schedule.NUMBER.search(message)
    store = request.app.state.calendar_store
    job = None
    if match:
        job = store.get_by_job_number(match[1])
    elif re.search(r"\b(?:on|for|to) (?:this|that|the|my) (?:job|ticket)[?! .]*$", message, re.I):
        job = store.get_job(pointer) if pointer else None
    else:
        site = re.search(r"\b(?:on|for|to) (?:the )?(.+?) (?:job|ticket)[?!. ]*$", message, re.I)
        if site:
            matches = [row for row in store.list_jobs() if row.get("customer") and
                       (schedule.mentions_customer(site[1],row) or schedule.site_matches(site[1],row))]
            if len(matches) == 1:
                job = matches[0]
    if not job:
        return "Which job number should I use to look up its saved documents?", []
    doc_type = DOC_TYPES[re.search(r"\b(estimate|quote|invoice|purchase order)s?\b",message,re.I)[1].lower()]
    if doc_type == "purchase order":
        from app.services import pds_quickbooks_purchase_orders as orders
        numbers = [str(r['po_number']) for r in orders._source(request) if r.get('job_id')==job['id'] and r.get('po_number')]
    else:
        numbers = [str(r['number']) for r in request.app.state.documents_store.list_documents()
                   if r.get('job_id')==job['id'] and r.get('type')==doc_type and r.get('number')]
    text = ", ".join(sorted(set(numbers))) or "None saved"
    return f"{job['customer']} · Job #{job['job_number']}\nSaved {doc_type}: {text}.", [{"target":"job","job_id":job["id"],"label":"Open dispatch ticket"}]
