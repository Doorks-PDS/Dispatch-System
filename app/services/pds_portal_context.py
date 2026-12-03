"""Per-tab, session-bound references to recently discussed customer work orders."""

import base64
import hashlib
import hmac
import json
import re


def token(request, principal, cookie, jobs, intent, details=""):
    ids = [str(job["id"]) for job in jobs[:8]]
    if not ids:
        return ""
    payload = json.dumps(
        [principal["cid"], principal["email"], ids, intent, details[:2000]],
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode()
    signature = hmac.new(request.cookies[cookie].encode(), payload, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(signature + payload).decode()


def read(request, principal, cookie, value, current):
    try:
        raw = base64.urlsafe_b64decode(value)
        signature, payload = raw[:32], raw[32:]
        key = request.cookies[cookie].encode()
        if not hmac.compare_digest(signature, hmac.new(key, payload, hashlib.sha256).digest()):
            return [], "", ""
        cid, email, ids, intent, details = json.loads(payload)
        if (cid, email) != (principal["cid"], principal["email"]):
            return [], "", ""
        by_id = {job["id"]: job for job in current}
        # Preserve positions or discard the list if access changed between turns.
        return [by_id[key] for key in ids], intent, details
    except (ValueError, TypeError, KeyError, UnicodeError):
        return [], "", ""


def normalize(text):
    return " ".join(re.findall(r"\w+", str(text).casefold()))


def referenced_jobs(text, jobs):
    """Prefer exact printed numbers. A new unmatched reference supersedes earlier conversation."""
    nums = list(dict.fromkeys(re.findall(r"(?<![\w-])\d{4}-\d+(?![\w-])", text)))
    if nums:
        found = [job for job in jobs if str(job["number"]) in nums]
        return found if {str(j["number"]) for j in found} == set(nums) else [], True
    words = " " + normalize(text) + " "
    found = [job for job in jobs if job["address"] and " " + normalize(job["address"]) + " " in words]
    if found:
        return found, True
    place = re.search(r"\b(?:on|at)\s+(.+?)(?:\s+(?:to|please)\b|[!?,;.]|$)", text, re.I)
    if not place:
        return [], False
    address = normalize(place[1])
    if not address:
        return [], False
    segment = " " + address + " "
    matches = [job for job in jobs if segment in " " + normalize(job["address"]) + " "]
    looks_like_site = bool(
        re.search(r"\b(?:street|st|road|rd|drive|dr|avenue|ave|lane|ln|boulevard|blvd)\b", address)
        or re.match(r"\d+\s+(?!am\b|pm\b|o clock\b)[a-z]", address)
    )
    return matches, bool(matches) or looks_like_site


def ordinal(text):
    words = normalize(text)
    for i, term in enumerate(("first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth")):
        if re.fullmatch(
            r"(?:yes |it s )?(?:the )?" + term + r"(?: one| work order| job| visit)?(?: please)?", words
        ):
            return i
    return None


def clarifying(jobs, short_text):
    if len(jobs) > 8:
        return "Which work order " + short_text + "? Enter its number or service address."
    return (
        "Which work order "
        + short_text
        + "? Reply with its number, address, or position in this list.\n"
        + "\n".join(f"{i}. {j['number']} · {j['address']}" for i, j in enumerate(jobs, 1))
    )
