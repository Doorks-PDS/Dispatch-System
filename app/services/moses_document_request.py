"""Keep an explicit document request active until its working draft can open."""
import json
import re
from fastapi import HTTPException

from app.services.moses_business_mail import RFQ_REQUEST
from app.services.pds_roles import may_purchase

CREATE = re.compile(
    r"^(?:(?:hey[, ]+)?moses[, ]+)?(?:(?:okay|ok|please|can you|could you|would you|"
    r"hey|please help me|can you help me|could you help me|let.s|i need you to|i want you to|help me|go ahead and)[, ]+)*"
    r"(?:create|start|draft|prepare|make|generate|build|write up|put together|work up)\s+"
    r"(?:(?:me|up|a|an|the|new|standalone|supplier)\s+)*"
    r"(?P<type>invoice|estimate|quote|proposal|purchase order|p\.?o\.?)\b", re.I)
NO_JOB = re.compile(r"\b(?:standalone|unlinked|(?:no|without(?: a)?|not tied to (?:a|any)) job(?: number| ticket)?|don.t have a job number)\b", re.I)
JOB = re.compile(r"\b(?:job|ticket|visit|dispatch|completion form|recommendation form|work order|appointment)\b", re.I)
SCOPE_BREAK = re.compile(r"(?:[.;]\s+|,\s*|\s+(?:to|for)\s+)(?=(?:we\s+|technicians?\s+|replace|install|repair|adjust|service|inspect|furnish|remove|supply|fix|labor\b))", re.I)
WORK_START = re.compile(
    r"^(?:we|(?:the )?technicians?|furnish(?:ed)?|install(?:ed)?|replaced?|adjust(?:ed)?|repair(?:ed)?|"
    r"inspect(?:ed)?|removed?|supply|supplied|fix(?:ed)?|add(?:ed)?|swap(?:ped)?)\b", re.I)


def awaiting_document_details(request, payload):
    """Keep dictated work in the office draft, including answers that mention hardware."""
    ctx = getattr(payload, "task_context", None)
    if getattr(ctx, "attachment_id", "") or request.state.auth_role not in {"office", "office_admin"}:
        return False
    message = payload.message.strip()
    # Keep direct technical questions and explicit catalog commands available mid-draft.
    if ("?" in message or re.match(r"^(?:how|what|which|why|where|when|who|can|could|would|should|does|is|"
                                    r"help|identify|troubleshoot|look up|find|show|check)\b", message, re.I)
            or re.search(r"\bcatalog(?:ue)?\b|https?://", message, re.I)):
        return False
    if not getattr(ctx, "version", 0):
        # The read-only write-up shortcut runs without a persisted chat task.
        from app.services.assistant_document_intent import PROMPTS
        last = (payload.history or [{}])[-1]
        return last.get("role") == "assistant" and last.get("content") in PROMPTS.values()
    from app.services.pds_conversation_tasks import conversation_file
    path = conversation_file(request, ctx.thread)
    if not path.exists():
        return False
    state = json.loads(path.read_text())
    task = state.get("task") or {}
    if state.get("version") != ctx.version or not task.get("standalone"):
        return False
    wait = task.get("wait")
    if task.get("kind") == "purchase_order":
        return wait == "po_items"
    return task.get("kind") in {"estimate", "invoice"} and (
        wait == "standalone_scope" or (wait == "standalone_customer" and bool(WORK_START.match(message))))


def explicit_kind(text):
    match = CREATE.match(text)
    if not match or RFQ_REQUEST.match(text):
        return ''
    kind = match['type'].lower()
    if kind in {'estimate', 'proposal', 'quote'}:
        return 'estimate'
    return 'invoice' if kind == 'invoice' else 'purchase_order'


def job_reference(text):
    return bool(JOB.search(text) or re.search(r'(?<![\w-])(?:\d{4}-\d{1,5}|#\d{6})(?![\w-])',text))


def use_editor(task, message, open_job):
    if task.get('existing') or task.get('stock_order'):
        return False
    if NO_JOB.search(message) or (task.get("kind")=="estimate" and re.search(r"\b(?:brand[- ]new (?:job|customer|project)|new (?:job|customer|project|site) (?:estimate|quote)|(?:estimate|quote) for (?:a |this )?new (?:job|project|customer))\b",message,re.I) and not re.search(r"\b(?:existing|current|open) (?:job|ticket)\b|#?\b\d{4}-\d+\b",message)):
        return True
    if task.get('job'):
        return False
    if job_reference(message) and (not task.get('standalone') or
            re.search(r"\b(?:link|attach|tie|use|for)\b|^job\s*(?:number|#|\d)", message, re.I)):
        return False
    if task.get('standalone'):
        return True
    if task.get('wait') or task.get('schedule_ref'):
        return False
    if re.search(r"\b(?:shop|van|warehouse) stock\b",message,re.I):
        return False
    if open_job:
        # The ticket's own assistant already supplies the job for a bare command.
        if not re.search(r"\b(?:for|from)\s+(?!me\b|us\b|this\b|that\b)\S+", message, re.I):
            return False
    return True


def party(text):
    text = re.sub(r"^(?:(?:it.s|it is|for|use|from|the customer is|the supplier is|the vendor is)\s+)+", "", text.strip(), flags=re.I)
    value = text.strip(" ?!,;")
    if not re.search(r"\b(?:Co|Inc|Corp|Ltd|L\.L\.C|L\.P)\.$", value, re.I):
        value = value.rstrip(".")
    if NO_JOB.fullmatch(value):
        return ''
    return '' if value.casefold() in {'me','us','please','the customer','the supplier'} else value


# A dictated site belongs to the draft, even when it arrives in the customer turn.
SITE_REPLY = re.compile(
    r"[,;]?\s+(?:(?:and\s+)?(?:it['’]s|it is|this is|that['’]s)\s+(?:(?:gonna|going to)\s+be\s+)?"
    r"(?:for\s+|at\s+)?(?:their\s+|the\s+)?|at\s+(?:their\s+|the\s+)?|"
    r"(?:the\s+)?(?:jobsite|site|location|address)\s*(?:is\s+|:\s*))"
    r"(?P<address>\d+[A-Za-z-]*\s+.+?)(?:\s+location)?[.!? ]*$", re.I)


def customer_site(fields):
    value = fields.get("customer", "")
    match = SITE_REPLY.search(value)
    if match and value[:match.start()].strip(" ,"):
        fields["customer"] = party(value[:match.start()])
        fields["address"] = match["address"].strip(" ,.")


def billing_reply(fields, text, wait):
    """Accept a party and a work description together, or in either order."""
    explicit_party = re.search(r"\b(?:customer|client|account)\s*(?:is\s+|:\s*)(.+)", text, re.I)
    clarification = re.sub(r"^(?:i|we|there is|there's)\s+", "", text.strip(), flags=re.I)
    if not explicit_party and NO_JOB.match(clarification) and JOB.search(clarification):
        # A missing ticket is a clarification, but the same reply can also name the customer.
        explicit_party = re.search(r"\b(?:it(?:'s| is)|(?:the |this )?(?:estimate|invoice) is) for\s+(.+)", text, re.I)
        if not explicit_party:
            return
    if explicit_party:
        text = explicit_party[1]
    starts_with_work = WORK_START.match(text.strip())
    if starts_with_work and not explicit_party:
        fields['scope'] = text.strip()
    elif wait == 'standalone_customer' or explicit_party:
        parts = SCOPE_BREAK.split(text, maxsplit=1)
        name = party(parts[0])
        if name:
            fields['customer'] = name
            customer_site(fields)
        if len(parts) == 2:
            fields['scope'] = parts[1].strip()
    elif wait == 'standalone_scope' and not NO_JOB.fullmatch(text.strip(' .?!')):
        fields['scope'] = text.strip()


def standalone_invoice(request, task, message):
    from app.services.pds_conversation_tasks import ask
    if request.state.auth_role not in {'office','office_admin'}:
        raise HTTPException(403,'Office access is required to draft an invoice.')
    fields = task['fields']
    wait = task.get('wait')
    raw = task['inputs'][0]
    terms = re.search(r"\b(?:net[- ]?([0-9]{1,3})|due on receipt)\b", raw, re.I)
    if terms:
        fields.setdefault('terms', 'Net ' + terms[1] if terms[1] else 'Due on receipt')
        raw = (raw[:terms.start()].rstrip(' ,;.')+' '+raw[terms.end():].lstrip(' ,;.')).strip()
    address = re.search(r"\b(?:at|jobsite address is)\s+(\d+\s+.+?)(?=[.;]\s+(?:we |technicians? )|$)",raw,re.I)
    if address:
        fields.setdefault('address',address[1].strip(' .'))
        raw = raw[:address.start()].rstrip()+raw[address.end():]
    account = re.search(r"\binvoice\s+for\s+(.+)",raw,re.I)
    if account and not re.match(r"(?:work|labor|parts|replace|install|repair|adjust)\b",account[1],re.I):
        parts = SCOPE_BREAK.split(account[1],maxsplit=1)
        name = party(parts[0])
        if name:
            fields.setdefault('customer',name)
        if len(parts)==2:
            fields.setdefault('scope',parts[1].strip(' .'))
    statement=re.search(r"\b((?:we|the technicians?) (?:replaced|installed|repaired|adjusted|found|inspected|tested|removed|secured)\b.+)",raw,re.I)
    if statement:
        fields.setdefault('scope',statement[1].strip(' .'))
    if wait in ('standalone_customer','standalone_scope'):
        billing_reply(fields,message,wait)
    if not fields.get('customer'):
        if fields.get('scope'):
            return ask(task,'standalone_customer','I have the work description. What customer name should I put on the invoice?')
        return ask(task,'standalone_customer','Which customer is this invoice for?')
    if not fields.get('scope'):
        return ask(task,'standalone_scope',f"What work should the invoice for {fields['customer']} include?")
    task['standalone_invoice']={key:fields[key] for key in ('customer','scope','terms','address') if fields.get(key)}
    task['finished']=True
    return f"Invoice draft for {fields['customer']}\n{fields['scope']}"


def standalone_po(request, task, message):
    from app.services import moses_office_documents as docs, moses_pds_po_sources_613 as purchasing
    from app.services.pds_conversation_tasks import ask
    if not may_purchase(request,'pds'):
        raise HTTPException(403,'PDS purchasing access required.')
    fields=task['fields']
    wait=task.get('wait')
    raw=task['inputs'][0]
    if wait=='po_supplier':
        task['vendor_name']=party(message)
    else:
        vendor=re.search(r"\b(?:from|vendor|supplier)\s+(.+?)(?=\s+for\s+|[;.!?]|$)",raw,re.I)
        if vendor:task.setdefault('vendor_name',party(vendor[1]))
    # An item-only reply such as “three bronze hinges” uses the same PO parser as an office ticket.
    words=('order '+message) if wait=='po_items' else message
    result=docs.order_fields(request,task,words)
    if result and not task.get('supplier_unmatched'):
        return ask(task,'po_items',result)
    if not (fields.get('supplier_id') or task.get('vendor_name')):
        return ask(task,'po_supplier','Which supplier is the purchase order for?')
    if not fields.get('line_items'):
        return ask(task,'po_items','What items and quantities should go on the purchase order?')
    request.state.moses_user_inputs=task['inputs']
    editor=purchasing._build_order(request,None,fields,for_stock=True)['editor']
    editor['vendor']=editor['vendor'] or task['vendor_name']
    task['purchase_editor']=editor
    task['finished']=True
    return 'Purchase order draft for '+editor['vendor']+'. Review items and pricing in Purchasing.'
