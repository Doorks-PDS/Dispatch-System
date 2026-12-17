"""Explicit requests to open an existing PDS workspace inside a chat."""
import re
from fastapi import HTTPException

from app.services.pds_roles import OFFICE_ROLES as OFFICE, can_view_prices, is_hybrid

STAFF = OFFICE | {"tech", "lead", "hybrid"}

# Navigation uses the same buttons and hub cards as the full PDS application.
VIEWS = {
    "productivity": ("Productivity","navDataCenter","Productivity",STAFF),
    "employee-activity": ("Employee Activity","navDataCenter","Employee Activity",STAFF),
    "job-log": ("Job Log","navEstimateInvoice","Job Log",OFFICE),
    "estimates": ("Estimates","navEstimateInvoice","Estimates",OFFICE),
    "invoices": ("Invoices","navEstimateInvoice","Invoices",OFFICE),
    "orders": ("Purchase orders","navEstimateInvoice","Purchase Orders",OFFICE),
    "parts": ("Parts catalog","navEstimateInvoice","Parts List",OFFICE),
    "suppliers": ("Suppliers","navEstimateInvoice","Suppliers",OFFICE),
    "customers": ("Customers and contacts","navEstimateInvoice","Customers & Contacts",OFFICE),
    "documents": ("Document library","navEstimateInvoice","Document Library & AI Upload",OFFICE),
    "door-records": ("Door records","navDoorLogs","",STAFF),
    "receipts": ("Receipts","navFormsReceipts","",STAFF),
    "timecard": ("Time card","navFormsTimeCard","",STAFF),
    "time-off": ("Time off requests","navFormsTimeOff","",STAFF),
    "receivables": ("Accounts receivable","navAccounting","Accounts Receivable",OFFICE),
    "payables": ("Accounts payable","navAccounting","Accounts Payable",OFFICE),
    "bills": ("Supplier bills and payments","navAccounting","Supplier Bills & Payments",OFFICE),
    "tax": ("Overview and tax report","navAccounting","Overview & Tax Report",OFFICE),
    "quickbooks": ("QuickBooks Hub","navQuickBooks","",{"office_admin"}),
    "receptionist": ("Moses Center","navReceptionist","",{"office","office_admin"}),
    "technical": ("Technical library","navTechnicalLibrary","",STAFF),
}
ALIASES = {
    "activity":"employee-activity","my productivity":"productivity","my activity":"employee-activity","employee activity":"employee-activity",
    "job log":"job-log","dispatch log":"job-log",
    "purchase orders":"orders","pos":"orders","parts list":"parts","parts catalog":"parts","vendor list":"suppliers",
    "supplier directory":"suppliers","customer directory":"customers","contacts":"customers","document library":"documents",
    "door records":"door-records","door logs":"door-records","receipt upload":"receipts","time card":"timecard",
    "time cards":"timecard","time off":"time-off","time off requests":"time-off","accounts payable":"payables",
    "accounts receivable":"receivables","supplier bills":"bills","tax report":"tax","sales tax report":"tax",
    "moses center":"receptionist","moses inbox":"receptionist","inquiries":"receptionist","quickbooks hub":"quickbooks","receptionist hub":"receptionist","technical library":"technical",
}
PREFIX = re.compile(r"^(?:(?:hey moses|moses|please|can you|could you|okay)[, ]+)*(?:open|show(?: me)?|bring up|pull up|take me to|let me see)\s+(?:(?:the|our|my|saved|pds)\s+)*",re.I)


def workspace_role(request):
    role = request.state.auth_role
    if role in OFFICE and not can_view_prices(request):
        return "tech"
    return "hybrid" if is_hybrid(request) else role


def spec(key,role):
    record=VIEWS.get(key)
    if not record or role not in record[3]:
        raise HTTPException(403,"This workspace is unavailable for your role.")
    return dict(key=key,title=record[0],nav=record[1],section=record[2])


def requested(message,role):
    text=message.strip(" .!?,").casefold().replace("quick books","quickbooks").replace("time-off","time off")
    if re.fullmatch(r"(?:hey moses[, ]+)?(?:what can you (?:do|help me (?:do|with))(?: today)?|give me (?:some |a few )?examples|what (?:can|should) i (?:ask|say))(?: please)?", text):
        examples = ["Open my activity", "Show me my time card", "Show me the Doorks field guide"]
        if role in OFFICE | {"lead", "hybrid"}:
            examples.append("Create a new job for Alexandria Properties at 4040 Town Center Drive. The entrance will not lock.")
        if role in OFFICE:
            examples.extend(["Open estimates in chat", "Open invoices in chat", "Open purchase orders in chat",
                             "Show me the daily schedule for Monday"])
        return dict(workspace="pds", read_only=True, answer="Here are a few things you can ask me in PDS.\n" + "\n".join("• " + example for example in examples),
                    workspace_card={"key":"employee-activity","title":"Employee Activity"})
    prefix=PREFIX.match(text)
    if not prefix:
        return None
    text=re.sub(r"(?:\s+(?:workspace|screen|page|in (?:the |this )?chat|please))+$","",text[prefix.end():]).strip()
    key=ALIASES.get(text,text)
    if key not in VIEWS:
        return None
    view=spec(key,role)
    return dict(workspace="pds",read_only=True,answer=view["title"],workspace_card={"key":key,"title":view["title"]})

def inbox_question(message):
    text = message.casefold().replace("’", "'")
    inbox = re.search(r"\b(?:inbox|inquiries|inquiry queue|moses cent(?:er|re)|incoming (?:mail|emails?)|forwarded (?:mail|emails?))\b", text)
    review = re.search(r"\b(?:review|waiting|pending|needs?|new|next|check|show|open|look|triage|unread|what|anything|any|how many|help|catch me up)\b", text)
    return bool(inbox and review)
