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


def clean_address(value):
    value = re.sub(r"[,\s]+(?:USA|U\.S\.A\.?|United States(?: of America)?)\s*$", "", value.strip(), flags=re.I)
    value = re.sub(r"\s*\n\s*", ", ", value)
    value = re.sub(r"\s*,(?:\s*,)+\s*", ", ", value)
    # A unit sometimes follows the ZIP instead of the street.
    value = re.sub(r"(\b\d{5}(?:-\d{4})?)\s*,?\s+(?:suite|ste\.?|unit|apt\.?|#)\s*#?[A-Z0-9-]+\s*$", r"\1", value, flags=re.I)
    # Some address books omit the comma between the suite and the city.
    value = re.sub(r"(\b(?:" + SUFFIX + r")\.?)\s+(?:suite|ste\.?|unit|apt\.?|#)\s*#?[A-Z0-9-]+\s+(?=[A-Za-z])", r"\1, ", value, flags=re.I)
    # Suites locate the tenant within the same numbered building.
    return re.sub(r"(?<=\w),?\s+(?:(?:suite|ste\.?|unit|apt\.?)\s*#?\s*|#)([A-Z0-9]+(?:-[A-Z0-9]+)?)\s*(?=,)", "", value, flags=re.I)


def split_address(value):
    value = clean_address(value)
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
    address = clean_address(address)
    ref = split_address(address)
    if not ref:
        # Recover a missing ZIP only from one matching street number, street and city.
        partial = re.fullmatch(r"\s*(\d+ [^,]+),\s*([A-Za-z .'\-]+?)(?:,?\s+(?:California|CA)\.?)?(?:[,\s]+(\d{5})(?:-\d{4})?)?\s*", address, re.I)
        if partial:
            street, city, supplied_zip = partial.groups()
            candidates = suggest(street + ", " + city.strip())
            zips = {r["zip"] for r in candidates if words(r["city"]) == words(city)
                    and words(r["formatted_address"].split(",")[0]) == words(street)
                    and (not supplied_zip or r["zip"] == supplied_zip)}
            if len(candidates) < 10 and len(zips) == 1:
                ref = street, city.strip(), zips.pop()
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
