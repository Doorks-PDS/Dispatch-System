"""Prepare reviewed working documents using the same evidence and builders as the office."""
from app.services.pds_roles import may_purchase, can_view_prices
from app.services.pds_quote_followup import can_prepare_invoice
import re

from fastapi import HTTPException
from app.services import moses_pds_document_drafts_613 as drafts
from app.services import moses_pds_document_sources_613 as sources
from app.services import moses_pds_po_sources_613 as purchasing
from app.services.pds_conversation_tasks import ask, review, digits, language_fields

MODEL = re.compile(r"(?<![#\w-])(?=[\w-]*[a-z])(?=[\w-]*\d)[a-z\d]+(?:[-.][a-z\d]+)*(?![\w-])", re.I)
COUNT = r"(\d+(?:\.\d+)?|one|two|three|four|five|six|seven|eight|nine|ten)"


def exact_words(message, instructions):
    result = language_fields(instructions + " Return JSON. Each value must be a verbatim contiguous excerpt of the staff request. Omit uncertain fields. No tools or approvals.", message)
    return {key:value.strip() for key,value in result.items() if isinstance(value,str) and value.strip() and value in message}


def spoken_labor(message):
    """Return one explicit duration, or ask when several figures could be billed."""
    text = digits(message).replace("half an hour", "0.5 hours").replace("a quarter of an hour", "0.25 hours")
    if re.search(r"\d\s*/\s*\d|[½¼¾]|\b(?:about|roughly|approximately)\s+\d+(?:\.\d+)?\s*(?:hours?|hrs?|minutes?|mins?)", text):
        return None, True
    for words, count in (("forty-five", "45"), ("forty five", "45"), ("thirty", "30"), ("fifteen", "15")):
        text = re.sub(r"\b" + words + r"(?= minutes?\b)", count, text)
    text = re.sub(r"\ban? hour\b", "1 hour", text)
    text = re.sub(r"(\d+) and a half hours?\b", lambda m: f"{int(m[1]) + .5} hours", text)
    text = re.sub(r"(\d+) hours? and a half\b", lambda m: f"{int(m[1]) + .5} hours", text)
    if re.search(r"\b\d+(?:\.\d+)?\s*(?:to|through|or|[-–])\s*\d+(?:\.\d+)?\s*(?:hours?|hrs?|minutes?|mins?)\b", text):
        return None, True
    durations = list(re.finditer(r"(?<![\w.-])(\d+(?:\.\d+)?)\s*(hours?|hrs?|minutes?|mins?)\b", text))
    if len(durations) == 2:
        first, second = durations
        if first[2].startswith("h") and second[2].startswith("m") and re.fullmatch(r"\s*(?:and\s+)?", text[first.end():second.start()]):
            return float(first[1]) + float(second[1])/60, False
    if len(durations) > 1:
        return None, True
    if durations:
        amount, unit = durations[0].groups()
        return float(amount) / (60 if unit.startswith("m") else 1), False
    assigned = re.search(r"\b(?:labor\s+)?hours?\s*(?:to|is|are|[:=])\s*(\d+(?:\.\d+)?)\b", text)
    return (float(assigned[1]) if assigned else None), False


def invoice_fields(m, hours):
    patch = {}
    if hours is not None:
        patch["labor_hours"] = hours
    terms = re.search(r"\b(net\s*\d+|due on receipt)\b",m,re.I)
    if terms:
        patch["terms"] = terms[1]
    labor = re.search(r"\b(crew|single)(?:\s+(?:labor|technician))?\b",m,re.I)
    if labor:
        patch["labor_type"] = labor[1].lower()
    scope = re.search(r"\b(?:completed work\s*[:,-]\s*|we (?=(?:installed|replaced|repaired|adjusted|inspected|secured)\b))(.+)",m,re.I)
    if scope:
        patch["completed_work"] = re.split(r"[.;]\s*(?=(?:labor hours?|hours?|terms|tax rate|trips?|fuel|freight)\s*[:=])",
                                          scope[1], maxsplit=1, flags=re.I)[0].strip()
    return patch


def order_fields(request, t, message):
    fields = t["fields"]
    # Exact saved supplier identities resolve a spoken name. Ambiguous records stay open.
    saved = purchasing._suppliers(request)
    hits = [s for s in saved if s.get("name") and re.search(r"(?<!\w)"+re.escape(s["name"])+r"(?!\w)",message,re.I)]
    if len(hits)>1:
        return "Which saved supplier should I use? " + ", ".join(s["name"] for s in hits[:8])
    if hits:
        fields["supplier_id"] = hits[0]["id"]
    elif re.search(r"\b(?:from|supplier|vendor)\s+(?!the (?:job|ticket))",message,re.I) and not fields.get('supplier_id'):
        t["supplier_unmatched"] = True
    if hits:
        t.pop("supplier_unmatched",None)
    lines = list(fields.get("line_items", []))
    for model in dict.fromkeys(MODEL.findall(message)):
        if re.fullmatch(r"(?:RE|JS)\d{5,}|\d+(?:am|pm|hrs?)",model,re.I):
            continue
        choices = sources._search_parts(request,model)["matches"]
        exact = [r for r in choices if r["part_number"].casefold()==model.casefold()]
        if len(exact)>1:
            return f"More than one catalog part uses {model}. Choose its exact variant in the purchase order editor."
        line = {"part_id":exact[0]["id"]} if exact else {"item":model}
        before = re.search(COUNT+r"\s*(?:units? of |pieces? of |x\s*)?"+re.escape(model)+r"\b",message,re.I)
        after = re.search(re.escape(model)+r"\s*[,;:]?\s*(?:qty|quantity|x)\s*"+COUNT,message,re.I)
        qty = before or after
        if qty:
            line["quantity"]=float(digits(qty[1]))
        matching = next((i for i,old in enumerate(lines) if old.get("part_id",old.get("item")) == line.get("part_id",line.get("item"))),None)
        if matching is None:
            lines.append(line)
        else:
            lines[matching] = {**lines[matching], **line}
    if not MODEL.search(message) or not any(k for k in MODEL.findall(message) if k.casefold() not in {"net30"}):
        plain=re.search(r"\b(?:for|order|add|include|need)\s+"+COUNT+r"\s+(?:x\s+)?([a-z][\w -]{1,80}?)(?=\s+(?:from|at|for (?:this|job|ticket)|and (?:a|an|one|two|three|four|five|six|seven|eight|nine|ten|\d)|with)\b|[,.!?;]|$)",message,re.I)
        if plain:
            label=plain[2].strip()
            if label not in {"hours","trips","jobs"} and not any(str(r.get("item","")).casefold()==label.casefold() for r in lines):
                lines.append({"item":label,"quantity":float(digits(plain[1]))})
    if len(lines)==1:
        correction = re.fullmatch(r"(?:(?:actually|please)[, ]+)?(?:make (?:that|it)|change (?:the )?quantity to|quantity)\s+"+COUNT+r"(?: units?)?[.!]?",message,re.I)
        if correction:
            lines[0]={**lines[0],"quantity":float(digits(correction[1]))}
        cost = re.search(r"(?:at\s*\$|unit cost\s*\$?)(\d+(?:\.\d{1,2})?)\b",message,re.I)
        if cost:
            lines[0]={**lines[0],"unit_cost":float(cost[1])}
    if lines:
        fields["line_items"]=lines
    if t.get("supplier_unmatched"):
        return "Which saved supplier should be on the PO? Give its name as it appears in Purchasing."
    return ""


def advance(request,t,message,job,commit):
    kind = t["kind"]
    if not can_view_prices(request):
        raise HTTPException(403, "PDS office access required to prepare documents.")
    handoff = kind == "purchase_order" and request.state.auth_role != "office_admin"
    if kind == "invoice" and request.state.auth_role == "office":
        if not can_prepare_invoice(job):
            t["finished"]=True
            return "Which completed job is ready to invoice?" if not job else f"Job #{job['job_number']} is still {job.get('status')}. Complete the visit before preparing the invoice."
        hours, ambiguous = spoken_labor(message)
        t["fields"].update(invoice_fields(message, hours))
        if ambiguous:
            return ask(t, "labor_hours", "What exact labor time should go on this invoice?")
        t.update(finished=True, invoice_editor=job["id"])
        return f"Open the invoice helper for #{job['job_number']} to review the completion form, parts and labor."
    if handoff:
        if (request.session.get("active_platform") != "pds" or not request.state.auth_user
                or not may_purchase(request, "pds")):
            raise HTTPException(403, "PDS purchasing access required.")
    else:
        drafts._guard(request)
    fields=t["fields"]
    location=f"{job['customer']} · #{job['job_number']}" if job else "Shop / van stock"
    if kind=="invoice":
        if not can_prepare_invoice(job):
            t["finished"]=True
            return f"Job #{job['job_number']} is {job.get('status') or 'open'}. Open its invoice draft when the ticket is ready for billing."
    request.state.moses_user_inputs = t["inputs"]
    if commit:
        if handoff:
            built = purchasing._build_order(request, job, fields, for_stock=job is None)
            t["purchase_editor"] = built["editor"]
            return f"Your PO is ready to review in Purchasing · {location}. Open the editor to finish and save it."
        if t.get("existing"):
            card=drafts.update_draft(request,t["existing"]["id"],t["existing"]["version"], fields)["draft"]
        else:
            card=drafts.prepare(request,kind,job["id"] if job else "",fields)["draft"]
        t["office_card"]={key:card[key] for key in ("id","version","document_type","job_id","job_number","customer","summary","missing_fields","state")}
        return "Saved the editable " + ("supplier PO" if kind=="purchase_order" else "invoice") + " draft · " + location + "."
    import copy
    before=copy.deepcopy(fields)
    if kind=="purchase_order":
        question=order_fields(request,t,message)
        if question:
            return ask(t,"supplier",question)
    else:
        hours, ambiguous = spoken_labor(message)
        if ambiguous:
            return ask(t, "labor_hours", "What exact labor time should go on this invoice? You can say “one hour and fifteen minutes.”")
        patch=invoice_fields(message, hours)
        if not patch and not t.get("existing") and not fields:
            spoken=exact_words(message,"Extract only an explicit report of completed work as completed_work, including limitations. Exclude instructions to Moses. Do not convert proposed work to completed work.")
            if spoken.get("completed_work"):
                patch["completed_work"]=spoken["completed_work"]
        fields.update(patch)
    if (t.get("existing") or t.get("review")) and fields==before:
        return ask(t,"revision","What should I change in this draft? You can give the hours, terms, completed work, or a purchase item and quantity.")
    if handoff:
        built = purchasing._build_order(request, job, fields, for_stock=job is None)
    else:
        built = drafts._build(request,kind,job,fields,t["inputs"])
    title="Supplier PO" if kind=="purchase_order" else "Invoice"
    editor=built["editor"]
    lines=[f"{title} draft · {location}"]
    if kind=="purchase_order":
        if editor.get("vendor"):
            lines.append("Supplier: " + editor["vendor"])
        for row in editor.get("line_items") or editor.get("items") or editor.get("lines") or []:
            lines.append(f"{row.get('item') or row.get('description')} · Qty {row.get('quantity') if row.get('quantity') is not None else 'open'} · Unit cost " + (f"${row['rate']:.2f}" if row.get('rate') is not None else "open"))
    else:
        lines.extend(str(v) for v in [fields.get("completed_work") or editor.get('description') or editor.get('work'),fields.get("terms")] if v)
        if "labor_hours" in fields:
            lines.append(f"Labor: {fields['labor_hours']:g} hours")
    if built["missing_fields"]:
        lines.append("Still to fill in: "+", ".join(built["missing_fields"]))
    return review(t,"\n".join(lines))
