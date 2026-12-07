"""Ground reception answers in the caller's own words, the account directory and the dispatch board."""
import re
from collections import Counter
from datetime import date, timedelta
from fastapi import HTTPException

from app.services.moses_intake_directory import address_key, key
from app.services.pds_sick_leave import office_today


def phone_key(value):
    digits = re.sub(r"\D", "", str(value or ""))
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    return digits if 10 <= len(digits) <= 15 else ""


def account_matches(request, fields):
    crm = request.app.state.crm_store
    accounts = crm.list_customers()
    contacts = crm.list_contacts()
    company = key(fields.get("company"))
    name = key(fields.get("contact"))
    phone = phone_key(fields.get("phone"))
    groups = []
    if company:
        groups.append({a["id"] for a in accounts if key(a.get("company_name")) == company})
    if name or phone:
        labels = Counter(key(a.get("company_name")) for a in accounts)
        groups_by_company = {key(a.get("company_name")): a["id"] for a in accounts
                             if labels[key(a.get("company_name"))] == 1}
        def owner(c):
            return c.get("customer_id") or groups_by_company.get(key(c.get("company_name")))
        if name:
            groups.append({owner(c) for c in contacts if key(c.get("name")) == name})
        if phone:
            linked = {owner(c) for c in contacts if phone in {phone_key(c.get(k)) for k in ("phone_number","cell_phone","phone")}}
            linked.update(a["id"] for a in accounts if phone in {phone_key(a.get(k)) for k in ("phone","phone_number","primary_phone")})
            groups.append(linked)
    if not groups:
        return [], "missing"
    positive = [g - {None, ""} for g in groups if g - {None, ""}]
    if not positive:
        return [], "new"
    ids = set.intersection(*positive)
    if not ids or (company and not groups[0]):
        return [], "conflict"
    return [a for a in accounts if a["id"] in ids], "matched" if len(ids) == 1 else "ambiguous"


def capacity(request, day_text, issue, crew_size=None):
    from app.routers.pds_scheduling import _people
    from app.services.moses_dispatch_board import coverage
    from app.services.moses_schedule_lookup import day_from
    today = office_today()
    date_text = day_text.casefold().strip()
    day = (today if date_text == "today" else today + timedelta(days=1) if date_text == "tomorrow" else None)
    if day is None:
        try:
            day = date.fromisoformat(day_from(date_text) or date_text)
        except ValueError:
            return "Which day would you like dispatch to check?"
    if day < today:
        return "That date has passed. Which day should dispatch check?"
    if not crew_size and re.search(r"\b(?:two|2)[ -](?:person|tech|people|technician)|\b(?:two|2) (?:of us|techs|technicians|people)", issue, re.I):
        crew_size = 2
    if not crew_size and re.search(r"\b(?:glass|glazing|oversiz\w*|heavy|pane|shatter\w*)\b", issue,re.I):
        return "Dispatch needs to check the glass size and crew requirements before offering a visit. About how large is the panel?"
    counts = {}
    try:
        people = _people(request)
        coverage(request, day.isoformat(), people, counts=counts)
    except (AttributeError, OSError, ValueError, HTTPException):
        return "I can take your preferred day. Dispatch will need to check the schedule."
    if not counts["field_staff"]:
        return "I can take your preferred day. Dispatch will need to check the schedule."
    if counts["unassigned"] < (crew_size or 1):
        return "I don’t see a clear crew for that day. Would you like dispatch to check another opening?"
    if counts["unplaced_visits"]:
        return "Dispatch has other visits still to assign that day. I can ask them to check a window for you."
    return "There may be an opening that day. Dispatch still needs to confirm the crew, travel time and arrival window."


def phone_context(request, fields):
    """The caller-facing result contains no directory names, addresses, phone numbers or crew details."""
    accounts, status = account_matches(request, fields)
    site = "unknown"
    response = {"matched":False, "site":site, "appointment_confirmed":False}
    if len(accounts) == 1 and fields.get("company"):
        account = accounts[0]
        response["matched"] = True
        locations = request.app.state.address_store.saved_for_customer(account["id"], account["company_name"])
        saved = {address_key(s["address"]) for s in locations if s.get("address")}
        supplied = address_key(fields.get("address"))
        prefixes = {a for a in saved if supplied and a.startswith(supplied+" ")}
        suffixes = {a[len(supplied):].strip() for a in prefixes}
        if supplied and (supplied in saved or len(prefixes)==1 and not any(re.search(r"\b(?:ste|unit|building|bldg|floor)\b",rest) for rest in suffixes)):
            response.update(site="confirmed",next_question="I have that service location. Which entrance needs attention?")
        elif prefixes:
            question = "Which suite or unit is the work for?" if any(re.search(r"\b(?:ste|unit|building|bldg|floor)\b",rest) for rest in suffixes) else "Which city is the service address in?"
            response.update(site="partial",next_question=question)
        elif supplied:
            response.update(site="new",next_question="Is this a new service location for your company?")
        else:
            response["next_question"] = "Which street address is the work for?"
    elif status == "conflict":
        response["next_question"] = "Could you confirm the company and the service address?"
    else:
        response["next_question"] = ("What company are you calling from?" if not fields.get("company")
                                     else "What’s the full service address, including any suite?")
    if fields.get("requested_day"):
        response["availability"] = capacity(request, fields["requested_day"], fields.get("issue",""), fields.get("crew_size"))
    return response
