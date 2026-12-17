"""Current California sales tax lookup for a physical service address."""
import json
import re
from datetime import datetime
from decimal import Decimal, InvalidOperation
from threading import Lock
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from app.services.socal_addresses import suggest, words

URL = "https://services.maps.cdtfa.ca.gov/api/taxrate/GetRateByAddress"
UNAVAILABLE = "CDTFA lookup unavailable. Retry or select a rate manually."
PACIFIC = ZoneInfo("America/Los_Angeles")
_cache_lock = Lock()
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


def building_key(address):
    """Normalize an exact CA building, retaining street number, direction, city and ZIP."""
    parts = split_address(str(address or ""))
    if not parts:
        return None
    street, city, zipcode = parts
    # The regional street index is ASCII. Never silently drop other letters.
    if not street.isascii() or not words(street):
        return None
    return words(street), " ".join(city.casefold().split()), zipcode


def today():
    return datetime.now(PACIFIC).date()


def editor_lookup(request, address, customer_id):
    """Reuse a verified lookup for this customer and building through today only."""
    site = building_key(address)
    state = getattr(getattr(request, "app", None), "state", None)
    if not site or not customer_id or state is None:
        return lookup(address)
    day = today()
    key = (customer_id, site)
    with _cache_lock:
        if getattr(state, "pds_rate_day", None) != day:
            state.pds_rate_cache = {}
            state.pds_rate_day = day
        cached = state.pds_rate_cache.get(key)
    if cached:
        return dict(cached)
    result = lookup(address)
    if today() != day:
        return {"message": "The date changed. Review the document date and rate."}
    if result.get("percent") and building_key(result.get("address")) == site:
        with _cache_lock:
            if state.pds_rate_day == day:
                cache = state.pds_rate_cache
                if len(cache) >= 256:
                    cache.pop(next(iter(cache)))
                cache[key] = dict(result)
    elif result.get("message") == UNAVAILABLE:
        from app.services.pds_desktop_learning import prior_site_rate
        previous = prior_site_rate(request, customer_id, site, day)
        if previous:
            return {**result, "previous": previous}
    return result


def lookup(address):
    address = clean_address(address)
    ref = split_address(address)
    if not ref:
        # Recover a missing ZIP only from one matching street number, street and city.
        # The regional index accepts both "street, city" and "street city".
        tail = re.sub(r"[,\s]+(?:CA|California)\.?\s*$", "", address, flags=re.I)
        zip_match = re.search(r"[,\s]+(\d{5})(?:-\d{4})?$", tail)
        supplied_zip = zip_match[1] if zip_match else ""
        if zip_match:
            tail = re.sub(r"[,\s]+(?:CA|California)\.?$", "", tail[:zip_match.start()], flags=re.I)
        candidates = suggest(tail)
        matches = set()
        for row in candidates:
            street = row["formatted_address"].split(",")[0]
            if words(street + " " + row["city"]) == words(tail) and (not supplied_zip or supplied_zip == row["zip"]):
                matches.add((street, row["city"], row["zip"]))
        if len(candidates) < 10 and len(matches) == 1:
            ref = matches.pop()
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
        return {"message": UNAVAILABLE}
