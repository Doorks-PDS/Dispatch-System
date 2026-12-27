"""Prepare catalog drafts from a supplier page, a label, or a follow-up in Moses."""
import asyncio
import re

from fastapi import HTTPException

from app.services import pds_technical_library as library

URL = re.compile(r"https?://[^\s<>\"']+", re.I)
PART = re.compile(r"\b(?:parts?|items?|catalog(?:ue)?|products?|models?|skus?|labels?|controllers?|closers?|hinges?|latches|latch|sensors?|motors?)\b", re.I)
BUILD = re.compile(r"\b(?:add|build|make|create|set\s*up|put|enter|register|catalog(?:ue)?|stock|carry|save|bring|get.{1,30}into)\b", re.I)
LOOK = re.compile(r"\b(?:help|identify|figure|read|look|pull|what|which|check|recognize)\b", re.I)
OTHER = re.compile(r"\b(?:task|to-do|remind me|invoice|estimate|quote|purchase order|p\.?\s*o|work order|jobs?|ticket|dispatch|repair|diagnos\w*|troubleshoot\w*|error|fault|wir(?:e|ing)|install|manual|how many|in stock|don't|do not)\b", re.I)
PROMPT = "Send the supplier product link, a screenshot of the product details, or a photo of the model label."
CONFIRM = "Please confirm the full model number or send a clearer label."
MODEL = re.compile(r"^\s*(?:model(?:\s*(?:number|no\.?|#))?|sku|mpn|p/n|part(?:\s*(?:number|no\.?|#))?)\s*(?:[:#=]\s*|\s+)([A-Z0-9][A-Z0-9./_-]{0,79})\s*$", re.I | re.M)
MAKER = re.compile(r"^\s*(?:brand|manufacturer|maker)\s*:\s*([^\n]{1,100})$", re.I | re.M)
UNKNOWN = re.compile(r"\b(?:uncertain|unknown|unclear|possibly|illegible|unreadable|unavailable|unidentified|obscured|multiple variants)\b|^(?:none|n/?a)$", re.I)


def same_part(row, number, maker):
    if row.get("catalog_archived") or (row.get("item_type") or "part") != "part":
        return False
    existing = str(row.get("part_number") or row.get("Item") or "").strip().casefold()
    brand = str(row.get("manufacturer") or row.get("Manufacturer") or "").strip().casefold()
    return bool(number and existing == number.strip().casefold() and
                (not maker or not brand or maker.strip().casefold() == brand))


def reply(answer, **kwargs):
    return {"workspace": "pds", "answer": answer, "navigation": [], "matches": [], "read_only": True, "part_input_requested": PROMPT in answer or CONFIRM in answer, **kwargs}


def review(request, fields):
    code, maker = fields.get("part_number", ""), fields.get("manufacturer", "")
    matches = [row for row in library._catalog(request).values() if same_part(row, code, maker)]
    if matches:
        names = [str(row.get("manufacturer") or row.get("Manufacturer") or "") + " " + code for row in matches]
        return reply("Already in the parts catalog: " + ", ".join(dict.fromkeys(n.strip() for n in names)) + ".")
    details = " · ".join(fields[k] for k in ("manufacturer", "part_number", "description") if fields.get(k))
    guidance = "Review the catalog draft before saving." if code else "Confirm the full manufacturer part number in the draft before saving."
    return reply((details + "\n" if details else "") + guidance,
                 catalog_review=True, navigation=[{"target": "new_part", "label": "Review part", "part": fields}])


def spoken_fields(text):
    """Retain explicitly labeled fields when the spoken draft lacks a model or uses prose."""
    from app.services import catalog_requests as commands
    if commands.OTHER.search(text) or commands.UNSAFE.search(text):
        return {}
    seed={}
    code=re.search(r"\b(?:part (?:number|is going to be|is)|model|sku)\s*(?:(?:is|:|=)\s*)?(?:the )?([\w./-]*\d[\w./-]*)",text,re.I)
    if code:
        seed["part_number"]=code[1].rstrip(".")
    for label in ("supplier","manufacturer"):
        match=re.search(r"\b"+label+r"\s*(?:is |: | )([^,;.]+)",text,re.I)
        if match:
            seed[label]=match[1].strip()
    desc=re.search(r"\b(?:it is|it's|description is)\s+(?:a |an )?(.+)$",text,re.I)
    if desc and commands.safe_words(desc[1]):
        seed["description"]=desc[1].strip(" .")
    return seed


def handle(request, payload):
    if getattr(request.state, "auth_role", None) not in ("office", "office_admin"):
        return
    text = payload.message.strip()
    links = URL.findall(text)
    words = URL.sub("", text)
    previous = (payload.history or [{}])[-1]
    last = previous.get("content", "") if previous.get("role") == "assistant" else ""
    pending = PROMPT in last or CONFIRM in last
    if OTHER.search(words):
        return
    if not links:
        from app.services.moses_document_request import awaiting_document_details
        if PART.search(words) and awaiting_document_details(request, payload):
            return
        from app.services import catalog_requests
        if seed:=catalog_requests.create(text):
            return review(request,seed)
        if pending:
            confirmed = MODEL.search(text) or re.fullmatch(r"\s*([A-Za-z0-9][A-Za-z0-9./_-]{1,79})[.!]?\s*", text)
            if confirmed and any(c.isdigit() for c in confirmed[1]):
                return review(request, {"part_number": confirmed[1].rstrip(".")})
        if PART.search(words) and (BUILD.search(words) or re.search(r"\b(help|identify)\b", words, re.I)):
            # Leave existing catalog searches, technical questions and stock movements with their own handlers.
            if re.search(r"\b(stock count|warehouse|van|quantity|received|receive|adjust|used|to (?:my|the) job|delivery)\b", words, re.I):
                return
            if re.search(r"\b(?:new|this|another|a|an)\b", words, re.I) or BUILD.search(words) and len(words.split()) <= 4:
                return reply(PROMPT)
        return
    if not (pending or (PART.search(words) and (BUILD.search(words) or LOOK.search(words))) or
            (BUILD.search(words) and re.search(r"\b(this|that|one)\b", words, re.I))):
        return
    if len(links) != 1:
        return reply("Which product should we start with? " + PROMPT)
    from app.routers.moses import part_from_url
    url = links[0].rstrip(".,;)")
    try:
        result = asyncio.run(part_from_url(request, {"url": url}))
    except (HTTPException, ValueError) as exc:
        reason = str(exc.detail) if isinstance(exc, HTTPException) else "Invalid product URL"
        return reply(reason.rstrip(".") + ". " + PROMPT)
    fields = {k: v for k, v in result["fields"].items() if k in
              ("part_number", "manufacturer", "description", "supplier", "image_url") and v}
    fields["product_url"] = url
    return review(request, fields)


def label(request, reading):
    codes = {value.casefold(): value for value in MODEL.findall(reading)}
    if len(codes) != 1 or UNKNOWN.search(reading) or UNKNOWN.search(next(iter(codes), "")):
        return reply(reading + "\n" + CONFIRM)
    maker = MAKER.search(reading)
    return review(request, {"part_number": next(iter(codes.values())), "manufacturer": maker[1].strip() if maker else ""})
