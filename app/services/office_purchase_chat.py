"""Read-only purchasing questions answered from the active office's own records."""
import re
from dataclasses import dataclass

from app.services import pds_inquiry_reading

# Keep references whole. "PO 62" must never match 162, 62B or 62-1.
_PO = re.compile(
    r"\b(?:p\.?o\.?|purchase order)\s*(?:(?:no\.?|number|num)\s*)?[:#-]?\s*(?:po-)?"
    r"((?=[a-z0-9/-]*\d)[a-z0-9]+(?:[-/][a-z0-9]+)*)(?![\w/-])", re.I)
_CHECK = re.compile(r"\b(?:status|where|when|what|which|show|list|find|search|look up|has|did|was|is|are|any|"
                    r"check|pull up|open|tell me|how many|give me|track|linked|tracking|eta|updates?|how about|what about)\b")
_WRITE = re.compile(r"\b(?:delete|create|make|write|edit|add|cancel|change|approve|send|email to|reply|draft|"
                    r"order more|record|pay|submit|mark|post|switch|move|update the|attach|unlink|don't|do not)\b")
_SHIPPING = re.compile(r"\b(?:shipments?|shipping|tracking (?:updates?|emails?|messages?)|order confirmations?|"
                       r"packing slips?|delivery (?:updates?|delays?|notices?)|purchase order (?:updates?|emails?))\b")
_DELAY = re.compile(r"\b(?:delays?|delayed|late|back[ -]?order(?:ed)?)\b")
_HOLD = re.compile(r"\b(?:missing|unmatched|unlinked|without|couldn.t (?:find|link|match)|"
                   r"needs? (?:my |our )?(?:help|review|attention|input)|waiting (?:for|on) (?:me|us))\b")
# A bare number only switches orders inside a live purchasing conversation.
ANOTHER = re.compile(
    r"(?:(?:actually|no|sorry|ok(?:ay)?)[, ]+)?(?:and |but )?"
    r"(?:what about|how about|check|look up|pull up|i meant|i mean|same (?:thing )?for) "
    r"#?(\d{1,24})(?: instead)?[.!?]*",re.I)
FOLLOW = re.compile(
    r"(?:can you |could you |please )?(?:give me |show me |check |pull up )?(?:the |its )?"
    r"(?:tracking(?: number| info)?|eta|expected delivery|delivery date|order status)"
    r" (?:on|for|of) (?:it|that|this)(?: one| order| shipment)?|"
    r"(?:is|was) (?:it|that|this)(?: one| order| email)? (?:tied|matched|linked|connected)"
    r" to (?:anything|a po|an order|a purchase order)(?: yet)?|"
    r"(?:did (?:we|you) (?:link|match) (?:it|that|this)(?: one)?(?: yet)?|"
    r"when(?:'s| is) (?:it|that|this)(?: one| shipment)? (?:coming|due|getting here|supposed to arrive)|"
    r"(?:what(?:'s| is) |any )?(?:the )?(?:status|tracking|eta|updates?) (?:on|for) (?:it|this|that)(?: one| order)?)|"
    r"(?:(?:what|which)(?: (?:po|purchase order|order))? (?:did|does|was|is) (?:it|this|that)(?: one| message| email| shipment| notice| order)?"
    r" (?:link(?:ed)? to|match(?:ed)?(?: to)?|tied to|linked with)|"
    r"(?:was|is|did) (?:it|that|this)(?: one| message| shipment)? (?:get )?link(?:ed)?(?: to (?:an? |the )?(?:po|purchase order))?|"
    r"when (?:will it arrive|is it (?:arriving|due))|what(?:'s| is) (?:its|the) (?:eta|tracking number|po number)|"
    r"(?:why |how come )(?:didn't (?:it|that|this) link|is (?:it|this|that) (?:unlinked|on hold|flagged)))", re.I)
CANCEL = re.compile(r"(?:never ?mind|forget (?:it|that)|cancel(?: (?:this|that|the) (?:search|selection))?|clear (?:the )?selection|start over)")


def key(value):
    value = re.sub(r"^\s*po[-# ]*", "", str(value or "").strip().casefold())
    return (value.lstrip("0") or "0") if value.isdigit() else value


@dataclass(frozen=True)
class Query:
    ref: str = ""
    mode: str = ""
    specific: str = ""
    focus: str = ""


FOCUS = {
    "late": "Delay notices", "needs": "Needs review", "unlinked": "Without a PO link",
    "linked": "Linked to a PO", "all": "",
}


def narrow(text):
    """A short follow-up can filter the original results, never open new records."""
    text = text.casefold().strip(" .!?")
    if re.fullmatch(r"(?:show|list)(?: me)? (?:everything|all(?: of)? them|the full list) again",text):
        return "all"
    if re.fullmatch(r"(?:which|what) (?:of (?:those|these)|ones) (?:still )?need(?:s)? (?:my |our )?(?:help|review|attention)",text):
        return "needs"
    match=re.fullmatch(r"(?:(?:can you |please )?show(?: me)? )?(?:just|only) (?:the )?"
                       r"(?:ones (?:that are |with |that |still )?)?"
                       r"(late|delayed|backordered|on hold|flagged|pending|waiting for review|need review|"
                       r"linked|matched|unmatched|unlinked|without (?:a )?(?:po|po link|match))"
                       r"(?: ones| messages| shipments)?",text)
    if not match:
        return ""
    value=match[1]
    if value in ("late","delayed","backordered"):
        return "late"
    if value in ("matched","linked"):
        return "linked"
    if value in ("unlinked","unmatched") or value.startswith("without"):
        return "unlinked"
    return "needs"


def continuation(memory, another, focus):
    prior=memory.get("purchase_search")
    if not prior or memory.get("paused") or memory.get("cancelled"):
        return None
    if another:
        return Query(another[1], "number")
    if focus and isinstance(prior,dict):
        return Query(**prior, focus=focus)


def remember(query):
    if query and query.mode!="multiple":
        return dict(ref=query.ref,mode=query.mode,specific=query.specific)
    return None


def focused(row, focus):
    if focus in ("linked","unlinked"):
        return bool(_link(row)) == (focus=="linked")
    if focus=="needs":
        return row["state"]=="Review" and row.get("inbox_folder")!="Reviewed"
    if focus=="late":
        return _matches(row, Query(mode="delays"), {})
    return True


def query(message, workspace):
    text = " ".join(message.casefold().replace("’", "'").split()).strip(" .?!")
    if re.search(r"\b(?:atlas|sdc)\b" if workspace == "pds" else r"\b(?:pds|moses)\b", text):
        return
    if "receive" in text.split() and not re.search(r"\bdid (?:you|we|i) receive\b",text):
        return
    if _WRITE.search(text) or re.search(r"\b(?:how (?:do|can|should) (?:i|we)|manual|wiring|diagram|settings|training)\b", text):
        return
    if re.search(r"\b(?:trash|trashed|deleted|recycle bin|archived)\b", text):
        return
    # An explicit request for a saved document belongs to the document viewer.
    # Keep questions about status, tracking and inbox evidence here.
    if workspace=="pds":
        from app.services.moses_document_preview import PO_DOCUMENT
        if PO_DOCUMENT.fullmatch(text):
            return
    refs = _PO.findall(text)
    if len({key(ref) for ref in refs})>1 or refs and re.search(r"\b(?:or|and|vs|versus)\s+#?\d|,\s*#?\d",text):
        return Query(mode="multiple")
    if refs and (_CHECK.search(text) or _PO.fullmatch(text)):
        specific = ("bill" if re.search(r"\b(?:bills?|supplier invoices?)\b",text) else
                    "packing" if "packing slip" in text else "confirmation" if "order confirmation" in text else "")
        return Query(refs[0], "number", specific)
    if not _CHECK.search(text):
        return
    if re.search(r"\b(?:(?:supplier|vendor) invoices?|bills)\b",text):
        if re.search(r"\b(?:filed|review|linked|inbox|attention|unmatched|unlinked|flagged|needs? help)\b",text):
            if re.search(r"\d|\b(?:from|for) (?!review\b|me\b|(?:my |the )?(?:inbox|atlas center|moses center)\b)", text):
                return
            mode="review" if _HOLD.search(text) or "review" in text else "linked" if "linked" in text else "filed" if "filed" in text else "review"
            return Query(mode=mode,specific="bill")
        return
    if not (_SHIPPING.search(text) or re.search(r"\b(?:pos|orders?)\b", text) and (_HOLD.search(text) or _DELAY.search(text))):
        return
    if re.search(r"\b(?:cost|rates?|tracking number for|address|schedule|delivery window|shipping policy)\b",text):
        return
    # Do not turn a search for a particular vendor, job or tracking number into a broad list.
    if re.search(r"\d|\b(?:from|for) (?!me\b|review\b|(?:my |the )?(?:moses center|atlas center|inbox)\b)",text):
        return
    mode = "delays" if _DELAY.search(text) else "review" if _HOLD.search(text) or "to review" in text else "all"
    specific = ("packing" if "packing slip" in text else "confirmation" if "order confirmation" in text else "")
    return Query(mode=mode, specific=specific)


def _kind(row):
    if row.get("packing_source") or row.get("packing_slip_id"):
        return "Packing slip"
    return row.get("purchase_notice") or row.get("suggested_kind") or row.get("kind") or ""


def _shipment(row):
    return _kind(row) in {"Shipment", "Shipment update", "Order confirmation", "Packing slip", "Will-call pickup"} or row.get("packing_source")


def _link(row):
    return row.get("order_id") or (row.get("purchase_link") or {}).get("id") or row.get("packing_source")


def _matches(row, query, aliases):
    if row.get("inbox_folder")=="Trash" or row["state"]=="Trash" or row["kind"]=="Spam":
        return False
    if query.specific=="bill" and _kind(row)!="Supplier bill":
        return False
    if query.specific and query.specific not in _kind(row).casefold():
        return False
    if query.ref:
        if aliases.get(_link(row)):
            return key(query.ref) in aliases[_link(row)]
        refs = [row.get("po_number"), (row.get("purchase_link") or {}).get("number")]
        refs.extend(_PO.findall(row["subject"]))
        if row.get("body") and not _link(row):
            refs.extend(_PO.findall(pds_inquiry_reading.reply_request(row["subject"],row["body"],row["sender"])))
        return key(query.ref) in {key(r) for r in refs if r}
    if query.specific=="bill":
        if query.mode=="filed":
            return bool(row.get("bill_id") or row.get("filed_in")=="bills")
        if query.mode=="linked":
            return bool(_link(row))
    elif not _shipment(row):
        return False
    if query.mode=="review":
        return row["state"]=="Review" and row.get("inbox_folder")!="Reviewed"
    if query.mode=="delays":
        text = row.get("purchase_stage") or row.get("shipment_status") or row["subject"]
        if row.get("body") and not row.get("purchase_stage"):
            text += ' '+pds_inquiry_reading.reply_request(row["subject"],row["body"],row["sender"])
        return bool(_DELAY.search(re.sub(r"\b(?:no|not) (?:longer )?(?:delays?|delayed|late)\b","",text.casefold())))
    return True


def describe(row):
    po = (row.get("purchase_link") or {}).get("number") or row.get("po_number")
    status = ("Linked" if _link(row) else "Filed" if row.get("bill_id") or row.get("filed_in") else
              "Check match" if row["state"]=="Review" else row["state"])
    eta = row.get("shipment_eta")
    filed=(row.get("auto_filing") or {}).get("fields") or {}
    parts = [status,po,_kind(row),row.get("purchase_stage"),row.get("vendor") or filed.get("vendor"),
             row.get("bill_number") or row.get("reference"),row.get("tracking_number") or row.get("tracking"),
             "Expected "+str(eta) if eta else "",row.get("auto_reason") if row["state"]=="Review" else ""]
    return ' · '.join(dict.fromkeys(str(value) for value in parts if value))


def accounting_open(request):
    uid=str(request.state.auth_user.get("id") or "")
    return bool(uid and uid==request.session.get("accounting_pin_user"))


def bill_links(request,rows):
    """Use the saved payable, never a number typed on the invoice, as evidence of a PO link."""
    if not any(row.get("bill_id") for row in rows) or not accounting_open(request):
        return rows
    from app.routers import accounting_ledger as ledger
    ledger.guard(request,"pds")
    bills={b["id"]:b for b in ledger.load(ledger.path(request,"pds","bills"))
           if b.get("id") and b.get("po_id") and b.get("status")!="Voided"}
    result=[]
    for row in rows:
        bill=bills.get(row.get("bill_id"))
        if bill:
            row=dict(row,order_id=bill["po_id"],po_number=bill.get("po_number"))
        result.append(row)
    return result


def followup(row):
    if row.get("bill_id") and not _link(row):
        return describe(row)+"\nCheck the PO link in Accounts Payable."
    if not _shipment(row) and not _link(row) and not row.get("po_number"):
        if row.get('job_number'):
            return 'Linked job · '+row['job_number']
        filing = row.get('filed_in') or (row.get('auto_filing') or {}).get('collection')
        return 'Filed in '+filing if filing else 'No purchase order link recorded for this message.'
    return describe(row)+('' if _link(row) else '\nNo verified PO link on this message.')


def lookup(request, workspace, rows, query):
    if query.mode == 'multiple':
        return 'Which single PO should I check first?', []
    if workspace=="pds" and (query.specific=="bill" or query.ref):
        if (query.mode=="linked" or query.specific=="bill" and query.focus in ("linked","unlinked")) and not accounting_open(request):
            return "Unlock the Accounting Hub to check bill links to purchase orders.", []
        rows=bill_links(request,rows)
    aliases = {}
    matches = []
    if query.ref:
        if workspace=='pds':
            from app.routers import pds_purchase_orders as orders
            pin = accounting_open(request)
            source = orders.list_orders(request,payables=pin)['items']
        else:
            from app.services import sdc_order_documents as orders
            source = orders._rows(orders.workspace_path(request, 'purchase_orders'))
        for order in source:
            if order.get("deleted_at") or order.get("deleted") or str(order.get("status")).casefold() in ("trash","deleted"):
                continue
            keys = {key(n) for n in (order.get("po_number"),order.get("quickbooks_number")) if n}
            for ident in (order.get("id"),(order.get("desktop_order") or {}).get("id")):
                if ident:
                    aliases[ident] = keys
            if key(query.ref) in keys:
                matches.append(order)
    items=[r for r in rows if _matches(r,query,aliases) and focused(r,query.focus)]
    title = {"review":"Shipping messages to review","delays":"Delay notices","all":"Shipping and order updates"}.get(query.mode)
    if query.specific=="bill" and not query.ref:
        title={"review":"Supplier bills to review","filed":"Filed supplier bills","linked":"Supplier bills linked to POs"}[query.mode]
    if query.ref:
        title = 'PO-'+query.ref.upper()
        if len(matches)==1:
            order = matches[0]
            title=' · '.join(str(v) for v in (order.get('po_number') or title,
                    "QuickBooks #"+str(order["quickbooks_number"]) if order.get('quickbooks_number') else '',
                    order.get('vendor') or order.get('supplier'),order.get('status'),
                    order.get('received_status'),order.get('tracking_number'),
                    "Expected "+str(order["arrival_date"]) if order.get("arrival_date") else "") if v)
        elif len(matches)>1:
            title += ' · Multiple matching orders. Check the supplier and order number.'
        elif not any(_link(row) for row in items):
            title += ' · No matching order found here.'
    if query.ref and query.specific:
        title += ' · '+{"bill":"Supplier bills","packing":"Packing slips","confirmation":"Order confirmations"}[query.specific]
    if query.focus and FOCUS.get(query.focus):
        title += ' · ' + FOCUS[query.focus]
    status = f'{len(items)} message{"s" if len(items)!=1 else ""}'
    if items:
        status += f", {sum(r['state']=='Review' for r in items)} awaiting review"
    return title+' · '+status+'.', items
