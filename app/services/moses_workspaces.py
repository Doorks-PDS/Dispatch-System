"""Explicit requests to open an existing PDS workspace inside a chat."""
import re
from fastapi import HTTPException

OFFICE = {"office", "office_admin"}
STAFF = OFFICE | {"tech", "lead", "hybrid"}

# Navigation uses the same buttons and hub cards as the full PDS application.
VIEWS = {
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
    "receptionist": ("Receptionist Hub","navReceptionist","",OFFICE),
    "technical": ("Technical library","navTechnicalLibrary","",OFFICE | {"tech","lead"}),
}
ALIASES = {
    "job log":"job-log","dispatch log":"job-log",
    "purchase orders":"orders","pos":"orders","parts list":"parts","parts catalog":"parts","vendor list":"suppliers",
    "supplier directory":"suppliers","customer directory":"customers","contacts":"customers","document library":"documents",
    "door records":"door-records","door logs":"door-records","receipt upload":"receipts","time card":"timecard",
    "time cards":"timecard","time off":"time-off","time off requests":"time-off","accounts payable":"payables",
    "accounts receivable":"receivables","supplier bills":"bills","tax report":"tax","sales tax report":"tax",
    "quickbooks hub":"quickbooks","receptionist hub":"receptionist","technical library":"technical",
}
PREFIX = re.compile(r"^(?:(?:hey moses|moses|please|can you|could you|okay)[, ]+)*(?:open|show(?: me)?|bring up|pull up|take me to|let me see)\s+(?:(?:the|our|my|saved|pds)\s+)*",re.I)


def spec(key,role):
    record=VIEWS.get(key)
    if not record or role not in record[3]:
        raise HTTPException(403,"This workspace is unavailable for your role.")
    return dict(key=key,title=record[0],nav=record[1],section=record[2])


def requested(message,role):
    text=message.strip(" .!?,").casefold().replace("quick books","quickbooks").replace("time-off","time off")
    prefix=PREFIX.match(text)
    if not prefix:
        return None
    text=re.sub(r"(?:\s+(?:workspace|screen|page|in (?:the |this )?chat|please))+$","",text[prefix.end():]).strip()
    key=ALIASES.get(text,text)
    if key not in VIEWS:
        return None
    view=spec(key,role)
    return dict(workspace="pds",read_only=True,answer=view["title"],workspace_card={"key":key,"title":view["title"]})
