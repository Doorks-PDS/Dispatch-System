"""Invoice tax basis shared by the receivables tile and the city breakdown."""
from hashlib import sha256

from app.services import pds_desktop_directory as directory, pds_desktop_references as refs
from app.services import pds_invoice_tracker as tracker, pds_native_receivables as desktop
from app.services.pds_quickbooks_bridge import accounting_invoice_register


def rows(request, register=None):
    record = refs.profile(request)
    register = accounting_invoice_register(request) if register is None else register
    amounts = {row["number"]: row for row in register if row["calculation_verified"]}
    headers = desktop.linked_amounts(request, record)
    result = []
    for ticket in tracker.status(request, record)["invoices"]:
        number = ticket["number"]
        if ticket.get("awaiting_issue") or not (ticket.get("local_receivable") or ticket.get("qb_number")):
            continue
        header = headers.get(number, {})
        local = amounts.get(number, {})
        if header.get("missing") or not (header or local):
            continue
        result.append(dict(number=number, customer=ticket["customer"], date=header.get("invoice_date") or local.get("date"),
                           tax=header.get("tax", local.get("tax")), jobsite=header.get("ship_address") or ticket.get("jobsite",""),
                           city=header.get("ship_city",""), qb_number=header.get("qb_number",""), job_number=ticket.get("job_number","")))
    for header in desktop.tickets(request, record):
        key = sha256((directory.company_scope(record)+"|"+header["txn"]).encode()).hexdigest()
        result.append(dict(number="QB-"+key, customer=header["customer"], date=header["invoice_date"], tax=header["tax"],
                           jobsite=header.get("ship_address",""), city=header.get("ship_city",""), qb_number=header["qb_number"], job_number=""))
    return result
