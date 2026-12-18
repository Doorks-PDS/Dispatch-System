"""Prepare a standalone proposal from dictation and saved PDS customers and parts."""
import os
import re

from fastapi import HTTPException

from app.routers.data import _parts_path, _read_parts_catalog
from app.routers.documents import _ai_document_description, generate_description_from_data


def company_key(name):
    words = re.findall(r"[a-z0-9]+", str(name or "").casefold().replace("&"," and "))
    aliases = {"company":"co", "incorporated":"inc", "corporation":"corp"}
    return " ".join(aliases.get(w,w) for w in words if w != "the")


def trading_name(name):
    return re.sub(r"(?: (?:co|corp|inc|llc|ltd))+$","",company_key(name))


def part_words(text):
    text = re.sub(r"\block[ -]+sets?\b","lockset",text,flags=re.I)
    skip={"the","and","for","new","furnish","install","replace","damaged","repair","existing",
          "with","door","one","two","three","that","our","this","please","provide","installing"}
    return {w.rstrip("s") for w in re.findall(r"[a-z]{3,}",text.casefold()) if w not in skip}


def normalize_hardware(text):
    # Keep finishes and explicit accessory suffixes. Only normalize an identifiable closer family.
    return re.sub(r"\bLCN\s+4040[ -]?XP(?:s\b|\b)(?![-A-Z0-9])", "LCN 4040XP", text, flags=re.I)


def quantity_before(scope,token):
    prefix = scope[:re.search(r"(?<![\w-])"+re.escape(token)+r"(?![\w-])",scope).start()]
    names = "zero one two three four five six seven eight nine ten".split()
    amount = re.search(r"\b(\d+|"+"|".join(names[1:])+r")\s*(?:[x×]\s*|new\s+)?(?:lcn\s+)?$",prefix)
    return (int(amount[1]) if amount[1].isdigit() else names.index(amount[1])) if amount else 1


def catalog_selections(scope, rows):
    scope = normalize_hardware(scope).casefold()
    models = list(dict.fromkeys(re.findall(r"(?<![\w-])(?=[\w-]*\d)(?:[a-z]+-?\d+[a-z\d-]*|\d{2,}[a-z\d-]*)(?![\w-])", scope)))
    parts = [r for r in rows if r.get("id") and r.get("part_number") and not r.get("catalog_archived")
             and (r.get("item_type") or "part") == "part"]
    def model(r):
        return r["part_number"].strip().casefold()
    def choice(r):
        return {"id":str(r["id"]), "code":r["part_number"], "description":str(r.get("description") or "")[:250]}
    result = []
    requested = part_words(scope)
    supplying = bool(re.search(r"\b(?:furnish|install(?:ing)?|replace|supply|provide)\b",scope))
    def corroborated(row, words):
        return supplying and len(words)>=2 and words <= part_words(str(row.get("description") or ""))

    for token in models:
        exact = [r for r in parts if model(r) == token]
        similar = exact or [r for r in parts if re.search(r"(?:^|[- ])" + re.escape(token) + r"(?:[a-z]|[- ]|$)", model(r))]
        if token == "4040xp" and not exact and not re.search(r"\b(?:plates?|arms?|covers?|brackets?|springs?|screws?|shoes?)\b",scope):
            # A series match alone also finds plates, covers and arms for that closer.
            similar = [r for r in similar if re.match(r"^4040xp(?:[- ]|$)",model(r))
                       and re.search(r"\bcloser\b",str(r.get("description","")),re.I)
                       and not re.search(r"\b(?:plate|arm only|cover|bracket|screw|shoe)\b",str(r.get("description","")),re.I)
                       and not re.match(r"^4040xp-\d",model(r))]
            if not similar:
                result.append(dict(term=token,qty=quantity_before(scope,token),exact=False,auto=False,options=[]))
                continue
        if not similar:
            continue
        quantity = quantity_before(scope,token)
        result.append({"term":token,"qty":quantity,"exact":len(exact)==1,
                       "auto":len(similar)==1 and corroborated(similar[0],requested),"options":[choice(r) for r in similar[:8]]})
    if not result and not models:
        # Description matches are offered for review. Shared nouns alone are too broad.
        if len(requested)>=2:
            matches = [r for r in parts if requested <= part_words(str(r.get("description") or ""))]
            if matches:
                qty = re.search(r"\b(\d+|one|two|three|four|five|six|seven|eight|nine|ten)\s+(?:new\s+)?(?:overhead|concealed|surface|door|closer|hinge|pivot|operator|lock|passage|privacy|entry|storeroom)",scope)
                names = "zero one two three four five six seven eight nine ten".split()
                count = (int(qty[1]) if qty[1].isdigit() else names.index(qty[1])) if qty else 1
                result.append({"term":"catalog description","qty":count,"exact":False,
                               "auto":len(matches)==1 and corroborated(matches[0],requested),
                               "options":[choice(r) for r in matches[:8]]})
    return result


def review_details(request, card):
    scope = re.sub(r"\bfurniture (?:and )?install\b", "furnish and install", card["scope"], flags=re.I)
    scope = re.sub(r"\b(?:door|concealed|overhead) closure\b", lambda m: m[0][:-7] + "closer", scope, flags=re.I)
    from app.services import pds_proposal_scope
    from app.routers.documents import proposal_from_intake
    field = card.get("field_draft")
    scope = normalize_hardware(scope if field else proposal_from_intake(scope) or scope).rstrip('.')
    plan = pds_proposal_scope.service_plan(scope)
    scope = re.sub(r"^(?:we['’]re|we are)\s+(?:gonna|going to)\s+","",scope,flags=re.I)
    if re.search(r"\bLCN 4040XP\b",scope,re.I):
        scope = re.sub(r"\bfinish and install(?=\s+(?:(?:\d+|one|two|three|four|five|a|new)\s+)*LCN 4040XP\b)", "furnish and install",scope,flags=re.I)
    crm = getattr(request.app.state, "crm_store", None)
    accounts = crm.list_customers() if crm else []
    key = company_key(card["customer"])
    exact = [r for r in accounts if key and key == company_key(r.get("company_name"))]
    if not exact and len(trading_name(card["customer"]).split())>=2:
        base=trading_name(card["customer"])
        close=[r for r in accounts if trading_name(r.get("company_name"))==base]
        if len(close)==1:
            exact=close
    possible = exact or [r for r in accounts if key and len(key) >= 3 and
                         (" "+key+" ") in (" "+company_key(r.get("company_name"))+" ")]
    candidates = [{"id":r["id"],"name":r["company_name"],"address":r.get("address") or ""}
                  for r in possible[:8] if r.get("id")]
    catalog_unavailable = False
    try:
        rows = _read_parts_catalog(_parts_path(request))["items"]
        parts = catalog_selections(scope, rows)
        if field and not parts:
            # A location often follows the hardware description in spoken scope.
            item = re.split(r"\s+(?:on|at|for) (?:the |our |their )?(?:front|back|side|rear|main|entry|exterior|interior)\b",
                            scope,1,flags=re.I)[0]
            if item != scope:
                parts = catalog_selections(item, rows)
    except HTTPException as exc:
        if exc.status_code != 503:
            raise
        parts = []
        catalog_unavailable = True
    if field:
        from app.services.pds_spoken_estimate import rank
        if card.get("skip_parts") or re.search(r"\b(?:by others|owner[- ]supplied|customer[- ](?:supplied|provided)|labor only)\b",scope,re.I):
            parts = []
        rank(request,parts)
        for group in parts:
            group["exact"] = group["auto"] = False
            if len(parts) == 1 and card.get("selected_part") in group["options"]:
                group.update(options=[card["selected_part"]],auto=True,chosen=True)
    scope = re.sub(r"^(furnish and install) (?:a|one) (?:new )?", r"\1 (1x) ", scope, flags=re.I)
    wording = scope[:1].upper() + scope[1:].rstrip(" .") + "."
    title = re.search(r"\b(?:exit device|overhead concealed (?:door )?closer|surface[- ]mount(?:ed|ing)? (?:door )?closer|door closer|closer)\b",scope,re.I)
    source = {"door_location":pds_proposal_scope.heading(scope),"project":title[0].title() if title else "Proposed door work", "doc_type":"estimate","customer":card["customer"],"address":card.get("address",""),
              "completion_forms":[{"recommendations":wording}],"custom_parts_text":wording}
    try:
        if field:
            proposal = pds_proposal_scope.proposal((source["door_location"] or source["project"], wording, None))
        else:
            proposal = pds_proposal_scope.proposal(plan) if plan else _ai_document_description(source) if os.getenv("OPENAI_API_KEY") else ""
    except Exception:
        proposal = ""
    if proposal and re.search(r"<[^>]+>|\b(?:mosesson|nosy|moses) send message\b",proposal,re.I):
        proposal = ""
    from app.services.pds_document_terms import fallback
    terms = str(card.get("terms") or "").strip()
    if not terms and len(exact)==1:
        terms = str(exact[0].get("payment_terms") or "").strip()
    return {"proposal":proposal or generate_description_from_data(source), "labor_hours":card.get("labor_hours") if field else plan[2] if plan else None,
            "labor_type":card.get("labor_type","tech"),
            "customer_id":exact[0]["id"] if len(exact)==1 else "", "customers":candidates,
            "parts":parts,"catalog_unavailable":catalog_unavailable,"terms":terms or fallback(request)}


def summary(card, details):
    message = [f"Estimate for {card['customer']}"]
    if card.get("address"):
        message.append(card["address"])
    message.append(details["proposal"])
    if card.get("field_draft"):
        message.append("Office review · Unsaved draft")
        if card.get("labor_hours"):
            message.append(f"Labor · {card['labor_hours']:g} hr ({details['labor_type']})")
        if card.get("check_hours"):
            message.append("Please confirm the labor hours. I left them blank.")
        if card.get("check_work"):
            message.append("Verify before adding to the scope · " + card["check_work"])
        message.append("Email for review · " + card["email"] if card.get("email") else "Email can wait. Add it here or before sending.")
        if card.get("selected_part") and not any(g.get("chosen") for g in details["parts"]):
            message.append("The saved part changed. Choose it again in the editor.")
    if details["customers"] and not details["customer_id"]:
        message.append("Choose the saved customer in the estimate.")
    if details.get("catalog_unavailable"):
        message.append("Parts catalog unavailable. Review parts and prices in the estimate.")
    for group in details["parts"]:
        if not group["options"]:
            message.append(f"Confirm the complete {group['term'].upper()} closer and price in the catalog (qty {group['qty']}).")
            continue
        if card.get("field_draft") and not group.get("chosen"):
            message.append(f"Which catalog part should I use (qty {group['qty']})?" if len(group["options"])>1
                           else f"Use this catalog part (qty {group['qty']})?")
            message.extend(f"{i}. {p['code']} · {p['description']}" for i,p in enumerate(group["options"],1))
            continue
        options = ", ".join(p["code"] for p in group["options"])
        message.append(("Catalog match: " if group["exact"] or group.get("auto") else "Review catalog options: ") + options)
    if not card.get("address"):
        message.append("Add the jobsite address in the estimate for sales tax.")
    if details["terms"]:
        message.append("Payment terms: " + details["terms"])
    message.append("Open the estimate to review parts and pricing.")
    return "\n".join(message)
