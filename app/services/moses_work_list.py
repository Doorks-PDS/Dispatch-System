"""Keep explicit additional requests with their original ticket context until selected."""
import re

NEXT = re.compile(r"(?:please )?(?:start (?:the )?next (?:request|task)|next (?:request|task)|continue (?:with|to) (?:the )?next (?:request|task))[.! ]*",re.I)
CLEAR = re.compile(r"(?:cancel|clear|drop) (?:the |my )?(?:remaining|queued) (?:requests|tasks)[.! ]*",re.I)
JOIN = re.compile(r"(?:[.;]\s*(?:and\s+)?(?:also[, ]+|separately[, ]+|after that[, ]+)?|,?\s+(?:(?:and\s+)?(?:also|separately|after that|then)|and(?: then)?)[, ]+)(?=(?:(?:can|could|would) you |please )?(?:draft|prepare|create|make|update|change|record|log|export|attach|upload|schedule|move|file|request|show|list|calculate|check)\b)",re.I)
SUPPORTED = {"estimate","invoice","purchase_order","ticket_detail","ticket_contact","ticket_po","personal_leave",
             "personal_timecard","form","schedule","move","attachment","supplier_bill","report_csv","warranty_callback",
             "reminder_notes","reception_intake","business_email","update","dispatch_board","supplier_quotes",
             "tax_calculation","employee_activity","sales_tax","accounting"}
LABEL = {"ticket_detail":"ticket edit","ticket_po":"customer PO","ticket_contact":"contact update","report_csv":"CSV export",
         "update":"customer message","reminder_notes":"crew reminders","personal_leave":"time off","personal_timecard":"timecard"}

def label(kind):
    return LABEL.get(kind,kind.replace("_"," "))

def split(message, intent):
    # Dictated scheduling often gives the site first and the crew after "set up".
    # Expand each independent visit into the same reviewed single-visit flow.
    def assignments(text):
        text=re.sub(r"^(?:help me )?(?:set|set up|plan) (?:some |the )?schedules? for (?:tomorrow|today)[.,]\s*", "",text,flags=re.I)
        pattern=(r"(?:^|(?<=then ))(?:for )?(?:the )?([^,.;]+?) job "
                 r"(?:that['’]s )?on (tomorrow|today)(?:['’]s date)?[, ]+"
                 r"set up ([^,.;]+?) for (?:their|the) (first|second|third) job")
        return re.sub(pattern,lambda m:"Schedule "+m[3]+" for the "+m[1]+" job on "+m[2]+" as their "+m[4]+" job",text,flags=re.I)
    if re.search(r"\band then (?:for|move|reschedule)\b",message,re.I):
        message=assignments(message)
    message=re.sub(r"\bAnd then I (?:want|need) to (?:add|create) another job\b", "and then create a new job",message,flags=re.I)
    message=re.sub(r"\b(?:and )?(?:once|when|after) we(?:['’]re| are) (?:done|finished) (?:with (?:the|that) (?:board|schedule)|scheduling)[, ]+(?=(?:please )?(?:show|list|draft|prepare|create|check|calculate)\b)", " and separately ", message, flags=re.I)
    if not JOIN.search(message) or re.search(r'["“”]|\b(?:if|unless|depending on|only after|don.t|do not)\b', message,re.I):
        return []
    clauses=[s.strip(" ,. ;") for s in JOIN.split(message)]
    if not 2 <= len(clauses) <= 6 or any(not s for s in clauses):
        return []
    steps=[(intent(text),text) for text in clauses]
    if any(k=="dispatch_board" for k,_ in steps) and all(k in {"dispatch_board","schedule","crew","reminder_notes","move"} for k,_ in steps):
        return []
    if any(kind not in SUPPORTED for kind,_ in steps):
        return []
    # The ticket attachment/edit workflow already shares the reviewed job and file.
    if len(steps)==2 and {s[0] for s in steps} in ({"attachment","ticket_detail"},{"attachment","ticket_po"},{"attachment","ticket_contact"}):
        return []
    return steps
