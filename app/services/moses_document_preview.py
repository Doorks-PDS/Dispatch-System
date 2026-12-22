"""Resolve spoken document references through the same registers used by staff."""
from pathlib import PurePath
import re
from urllib.parse import quote

from app.routers import documents, pds_purchase_orders, receipts

LOOKUP = re.compile(r"^(?:(?:hey )?moses[, ]+|please |can you |could you )*(?:open|show(?: me)?|pull up|look up|find) (?:my |the |this |that |an? )?(purchase order|po|estimate|invoice|receipt)(?:\s+(?:for |from |number |#)?(.+?))?[?.!]*$", re.I)


PO_DOCUMENT = re.compile(
    r"(?:(?:hey )?moses[, ]+|please |can you |could you )*(?:open|show(?: me)?|pull up|look up|find) "
    r"(?:my |the |this |that |an? )?(purchase order|po)(?:\s+(?:(?:number|no\.?)\s*)?|(?=[#-]))"
    r"[#-]?\s*((?:po[-# ]*)?(?=[a-z0-9/-]*\d)[a-z0-9]+(?:[-/][a-z0-9]+)*)(?: pdf)?[?.!]*",re.I)


def lookup(request, text, job_id):
    exact_po = PO_DOCUMENT.fullmatch(" ".join(text.split()))
    match = exact_po or LOOKUP.fullmatch(text.strip())
    if not match:
        return None
    kind = match[1].lower().replace("purchase order","po")
    term = (match[2] or "").strip().casefold()
    job_reference = re.fullmatch(r"(?:job|ticket|work order)\s*(?:number\s*)?#?\s*([a-z0-9-]+)", term, re.I)
    if job_reference:
        term = job_reference[1]
    from app.services.pds_roles import can_view_prices
    if not can_view_prices(request):
        return None
    if not term and re.fullmatch(r"(?:please )?open (?:the )?(?:estimate|invoice)", text.strip().rstrip(".!?"), re.I):
        return None  # Resume the generator's existing draft workflow.
    if not term and not job_id:
        return {"answer":f"Which {kind.upper() if kind == 'po' else kind}? Give me its number or the company name."}
    if kind == "receipt":
        rows = receipts.list_receipts(request, None)["items"]
    elif kind == "po":
        rows = pds_purchase_orders.list_orders(request)["items"]
    else:
        rows = documents.list_documents(request, "", kind, None)["items"]
    ticket_number = ""
    if kind == "receipt" and job_id and not term and request.state.auth_role in {"office","office_admin"}:
        ticket = request.app.state.calendar_store.get_job(job_id) or {}
        ticket_number = str(ticket.get("job_number") or "")
    cards = []
    for row in rows:
        number = str(row.get({"po":"po_number","receipt":"receipt_number"}.get(kind,"number")) or "")
        party = str(row.get("vendor_name") or row.get("vendor") or row.get("customer") or "")
        reference = str(row.get("job_number") or "")
        aliases = [number, reference, str(row.get("quickbooks_number") or "")]
        if kind == "po":
            aliases.append(re.sub(r"^po[- #]*", "", number, flags=re.I))
        if exact_po:
            from app.services.office_purchase_chat import key
            if key(term) not in {key(ref) for ref in (number,row.get("quickbooks_number")) if ref}:
                continue
        elif term:
            if term not in (x.casefold() for x in aliases) and term not in party.casefold():
                continue
        elif row.get("job_id") != job_id and not (ticket_number and reference == ticket_number):
            continue
        file = str(row.get("filename") or "")
        extension = PurePath(file).suffix.lower()
        media = "pdf"
        if kind == "receipt":
            media = "image" if extension in {".png",".jpg",".jpeg",".webp"} else "pdf" if extension == ".pdf" else "file"
            path = "/receipts/" + quote(str(row["id"]), safe="") + "/file?inline=1"
        elif kind == "po":
            path = "/pds-purchase-orders/" + quote(str(row["id"]), safe="") + "/document.pdf"
        else:
            path = "/documents/download/" + quote(file, safe="") + "?inline=1"
        cards.append({"title":number or file or kind.upper(), "party":party, "job":reference,
                      "date":row.get("date") or str(row.get("created_at") or "")[:10], "url":path, "media":media})
    answer = f"Found {len(cards)} matching {'purchase order' if kind=='po' else kind}{'s' if len(cards)!=1 else ''}."
    if cards:
        answer += " " + ", ".join(row["title"] for row in cards[:12]) + "."
    if len(cards)>12:
        answer += " Showing the first 12. Give me the document number to narrow it down."
    return {"answer":answer,"document_cards":cards[:12]}
