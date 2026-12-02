"""Prepare a standalone proposal from dictation and saved PDS customers and parts."""
import os
import re

from fastapi import HTTPException

from app.routers.data import _parts_path, _read_parts_catalog
from app.routers.documents import _ai_document_description, generate_description_from_data


def company_key(name):
    words = re.findall(r"[a-z0-9]+", str(name or "").casefold())
    aliases = {"company":"co", "incorporated":"inc", "corporation":"corp"}
    return " ".join(aliases.get(w,w) for w in words if w != "the")


def catalog_selections(scope, rows):
    scope = scope.casefold()
    models = list(dict.fromkeys(re.findall(r"(?<![\w-])(?=[\w-]*\d)(?:[a-z]+-?\d+[a-z\d-]*|\d{2,}[a-z\d-]*)(?![\w-])", scope)))
    parts = [r for r in rows if r.get("id") and r.get("part_number") and not r.get("catalog_archived")
             and (r.get("item_type") or "part") == "part"]
    def model(r):
        return r["part_number"].strip().casefold()
    def choice(r):
        return {"id":str(r["id"]), "code":r["part_number"], "description":str(r.get("description") or "")[:250]}
    result = []
    for token in models:
        exact = [r for r in parts if model(r) == token]
        similar = exact or [r for r in parts if re.search(r"(?:^|[- ])" + re.escape(token) + r"(?:[a-z]|[- ]|$)", model(r))]
        if not similar:
            continue
        preceding = scope[:re.search(r"(?<![\w-])"+re.escape(token)+r"(?![\w-])",scope).start()]
        amount = re.search(r"\b(\d+|one|two|three|four|five|six|seven|eight|nine|ten)\s*(?:[x×]\s*|new\s+)?$", preceding)
        names = "zero one two three four five six seven eight nine ten".split()
        quantity = (int(amount[1]) if amount[1].isdigit() else names.index(amount[1])) if amount else 1
        result.append({"term":token,"qty":quantity,"exact":len(exact)==1,"options":[choice(r) for r in similar[:8]]})
    if not result and not models:
        # Description matches are offered for review. Shared nouns alone are too broad.
        terms = set(re.findall(r"[a-z]{3,}", scope)) - set("the and for new furnish install replace damaged repair existing with door one two three that our this".split())
        if len(terms) >= 2:
            matches = [r for r in parts if terms <= set(re.findall(r"[a-z]{3,}", str(r.get("description","")).casefold()))]
            if matches:
                result.append({"term":"catalog description","qty":1,"exact":False,"options":[choice(r) for r in matches[:8]]})
    return result


def review_details(request, card):
    scope = re.sub(r"\bfurniture (?:and )?install\b", "furnish and install", card["scope"], flags=re.I)
    scope = re.sub(r"\b(?:door|concealed|overhead) closure\b", lambda m: m[0][:-7] + "closer", scope, flags=re.I)
    crm = getattr(request.app.state, "crm_store", None)
    accounts = crm.list_customers() if crm else []
    key = company_key(card["customer"])
    exact = [r for r in accounts if key and key == company_key(r.get("company_name"))]
    possible = exact or [r for r in accounts if key and len(key) >= 3 and
                         (" "+key+" ") in (" "+company_key(r.get("company_name"))+" ")]
    candidates = [{"id":r["id"],"name":r["company_name"],"address":r.get("address") or ""}
                  for r in possible[:8] if r.get("id")]
    catalog_unavailable = False
    try:
        parts = catalog_selections(scope, _read_parts_catalog(_parts_path(request))["items"])
    except HTTPException as exc:
        if exc.status_code != 503:
            raise
        parts = []
        catalog_unavailable = True
    scope = re.sub(r"^(furnish and install) (?:a|one) (?:new )?", r"\1 (1x) ", scope, flags=re.I)
    wording = scope[:1].upper() + scope[1:].rstrip(" .") + "."
    if re.search(r"\bclosers?\b",scope,re.I) and re.search(r"\b(?:install|replace|secure|adjust|repair)\b",scope,re.I):
        wording += " Adjust the closer and check the door through a full opening and closing cycle."
    title = re.search(r"\b(?:overhead concealed (?:door )?closer|surface[- ]mount(?:ed|ing)? (?:door )?closer|door closer|closer)\b",scope,re.I)
    source = {"project":title[0].title() if title else "", "doc_type":"estimate","customer":card["customer"],"address":card.get("address",""),
              "completion_forms":[{"recommendations":wording}],"custom_parts_text":wording}
    try:
        proposal = _ai_document_description(source) if os.getenv("OPENAI_API_KEY") else ""
    except Exception:
        proposal = ""
    return {"proposal":proposal or generate_description_from_data(source),
            "customer_id":exact[0]["id"] if len(exact)==1 else "", "customers":candidates,
            "parts":parts,"catalog_unavailable":catalog_unavailable,"terms":card.get("terms") or (exact[0].get("payment_terms","") if len(exact)==1 else "")}


def summary(card, details):
    message = [f"Estimate for {card['customer']}"]
    if card.get("address"):
        message.append(card["address"])
    message.append(details["proposal"])
    if details["customers"] and not details["customer_id"]:
        message.append("Choose the saved customer in the estimate.")
    if details.get("catalog_unavailable"):
        message.append("Parts catalog unavailable. Review parts and prices in the estimate.")
    for group in details["parts"]:
        options = ", ".join(p["code"] for p in group["options"])
        message.append(("Catalog match: " if group["exact"] else "Review catalog options: ") + options)
    if not card.get("address"):
        message.append("Add the jobsite address in the estimate for sales tax.")
    if details["terms"]:
        message.append("Payment terms: " + details["terms"])
    message.append("Open the estimate to review parts and pricing.")
    return "\n".join(message)
