"""Current California sales tax lookup for a physical service address."""
import json
import re
from decimal import Decimal, InvalidOperation
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from app.services.socal_addresses import suggest, words

URL = "https://services.maps.cdtfa.ca.gov/api/taxrate/GetRateByAddress"
SUFFIX = r"st(?:reet)?|ave(?:nue)?|rd|road|dr(?:ive)?|blvd|boulevard|ln|lane|ct|court|way|hwy|highway|pkwy|parkway|pl|place|cir|circle|ter(?:race)?|trl|trail"


def split_address(value):
    match = re.fullmatch(r"\s*(.+?)[,\s]+(?:CA|California)\.?[,\s]+(\d{5})(?:-\d{4})?\s*", value, re.I)
    if not match:
        return None
    street_city, zipcode = match.groups()
    if "," in street_city:
        street, city = street_city.rsplit(",", 1)
    else:
        joined = re.fullmatch(r"(.+?\b(?:" + SUFFIX + r")\.?)\s+([A-Za-z][A-Za-z .'-]+)", street_city, re.I)
        if not joined:
            return None
        street, city = joined.groups()
    street, city = street.strip(" ,"), city.strip()
    if not re.match(r"^\d+\s+\S+", street) or not re.fullmatch(r"[A-Za-z][A-Za-z .'-]{1,80}", city):
        return None
    return street, city, zipcode


def lookup(address):
    ref = split_address(address)
    if not ref:
        # Recover a missing ZIP only from one matching street number, street and city.
        partial = re.fullmatch(r"\s*(\d+ [^,]+),\s*([A-Za-z .'-]+?),?\s+(?:California|CA)\.?\s*", address, re.I)
        if partial:
            street, city = [value.strip() for value in partial.groups()]
            candidates = suggest(street + ", " + city)
            zips = {r["zip"] for r in candidates if words(r["city"]) == words(city)
                    and words(r["formatted_address"].split(",")[0]) == words(street)}
            if len(candidates) < 10 and len(zips) == 1:
                ref = street, city, zips.pop()
    if not ref:
        return {"message": "Enter the California jobsite street, city, state and ZIP, or select the rate manually."}
    query = urlencode(dict(zip(("address","city","zip"), ref)))
    try:
        with urlopen(Request(URL + "?" + query, headers={"Accept":"application/json"}), timeout=4) as response:
            data = json.loads(response.read(65000))
        geo = data["geocodeInfo"]
        matched = split_address(geo["formattedAddress"])
        rates = data["taxRateInfo"]
        if (not matched or [words(v) for v in matched] != [words(v) for v in ref]
                or geo.get("confidence") != "High" or geo.get("matchCodes") != ["Good"] or len(rates) != 1):
            return {"message": "CDTFA could not verify one rate for this exact jobsite. Review the address or choose a rate."}
        rate = Decimal(str(rates[0]["rate"])) * 100
        if not rate.is_finite() or not 0 < rate < 100:
            raise ValueError("Invalid rate")
        return {"percent": float(rate), "address": geo["formattedAddress"], "jurisdiction": rates[0].get("jurisdiction","")}
    except (URLError, OSError, ValueError, TypeError, KeyError, IndexError, InvalidOperation):
        return {"message": "CDTFA lookup unavailable. Retry or select a rate manually."}
