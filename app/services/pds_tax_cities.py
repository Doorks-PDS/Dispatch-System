"""Resolve report cities from service-address evidence and explicit office decisions."""
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
import re

from app.services.pds_address_tax import clean_address, split_address, SUFFIX

REVIEW = "Jobsite needs review"
CITY = re.compile(r"[A-Za-z][A-Za-z .'-]{0,79}")


def city_for(site, known=()):
    text = clean_address(str(site or ""))
    # Desktop address blocks can include a recipient, a comma before the ZIP,
    # or a ZIP without a state. Take only a distinct locality at the end.
    locality = re.sub(r"[,\s]+(?:CA(?:lifornia)?\.?[,\s]*)?\d{5}(?:-\d{4})?$|[,\s]+CA(?:lifornia)?\.?$", "", text, flags=re.I)
    last = " ".join(locality.split(",")[-1].split()).casefold()
    if last in known:
        return known[last]
    if re.match(r"^\d+\s", locality):
        for key in sorted(known, key=len, reverse=True):
            if re.search(r"\b(?:"+SUFFIX+r")\.?\s+"+re.escape(key)+r"$",locality,re.I):
                return known[key]
    parsed = split_address(text)
    if parsed:
        return parsed[1].title()
    tail = re.sub(r"(?:,\s*|\s+)(?:CA|California)\.?(?:[,\s]+\d{5}(?:-\d{4})?)?\s*$", "", text, flags=re.I).strip(" ,")
    tokens = [p.strip() for p in tail.split(",") if p.strip()]
    if len(tokens) >= 2 and CITY.fullmatch(tokens[-1]) and not re.match(r"(?:suite|unit|floor|apt|ste)\b", tokens[-1], re.I):
        return tokens[-1].title()
    if tail != text and CITY.fullmatch(tail) and len(tail) > 2 and not re.search(r"\b(?:"+SUFFIX+r")\.?$", tail, re.I):
        return tail.title()
    if tail.casefold() in known:
        return known[tail.casefold()]
    match = re.fullmatch(r"\d+\s+.+?\b(?:"+SUFFIX+r")\.?\s+([A-Za-z][A-Za-z .'-]+)", tail, re.I)
    if match and (tail != text or match[1].casefold() in known):
        return known.get(match[1].casefold(), match[1].title()) if known else match[1].title()
    return REVIEW


def classify(row, known, overrides):
    raw = str(row["city"] or "").strip()
    city = known.get(raw.casefold(), raw)
    if city == "Unallocated payments":
        return
    if city not in (REVIEW, "") and city.casefold() not in known and known:
        parsed = city_for(city, known)
        if parsed.casefold() in known:
            city = parsed
    if city in ("", REVIEW):
        city = city_for(row["address"], known)
    key = row.pop("_source", "") or [row["kind"], row["number"], row.get("reference", "")]
    identity = json.dumps([key,row.get("address",""),row["customer"]], ensure_ascii=False)
    ident = sha256(identity.encode()).hexdigest()
    assigned = overrides.get(ident)
    if assigned:
        city = assigned
    city = known.get(city.casefold(), city)
    row["city"] = city
    missing = city == REVIEW
    if missing or (known and city.casefold() not in known):
        amounts = [row[k] for k in ("ar_billed_tax","invoice_tax","estimate_tax","saved_invoice_tax","payment_tax_share") if k in row]
        try:
            zero = amounts and all(Decimal(str(x)) == 0 for x in amounts)
            zero_rate = row.get('rate') in ('', None) or Decimal(str(row['rate'])) == 0
        except InvalidOperation:
            zero = False
        if zero and zero_rate and not row.get('status'):
            row["city"] = "No tax recorded"
            return
        row["city_hint"] = "" if missing else city
        row["city_reason"] = "Confirm the service city" if missing else "City missing from Business Settings"
        row["city"] = REVIEW
        if row["number"] or row.get("reference"):
            row["city_review_id"] = ident
