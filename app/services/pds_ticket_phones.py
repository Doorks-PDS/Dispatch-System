"""Resolve dispatch callback numbers without editing the job or the directory."""
from collections import defaultdict
import re


def _text(value):
    return str(value).strip() if isinstance(value, (str, int)) else ""


def _name(value):
    return " ".join(_text(value).casefold().split())


def _first(row, *keys):
    return next((s for key in keys if (s := _text(row.get(key)))), "")


def _number(value):
    digits = re.sub(r"\D", "", value)
    return digits[1:] if len(digits) == 11 and digits.startswith("1") else digits or value


def _directory_lookup(customers, contacts):
    by_company, by_id, people = defaultdict(list), defaultdict(list), defaultdict(list)
    for account in customers:
        company, account_id = _name(account.get("company_name")), _text(account.get("id"))
        if account_id and company:
            by_company[company].append(account)
            by_id[account_id].append(account)
    for person in contacts:
        owner = _text(person.get("customer_id"))
        if not owner:  # Older CRM exports linked people only by company.
            matched = by_company.get(_name(person.get("company_name")), ())
            if len(matched) == 1:
                owner = _text(matched[0]["id"])
        if owner:
            people[owner].append(person)

    def lookup(row):
        owner, company = _text(row.get("customer_id")), _name(row.get("customer"))
        accounts = by_id.get(owner, ()) if owner else by_company.get(company, ())
        if len(accounts) != 1 or (company and _name(accounts[0]["company_name"]) != company):
            return {}
        account = accounts[0]
        contact_id = _text(row.get("contact_id"))
        name = _name(row.get("contact") or row.get("contact_name"))
        if not name and not contact_id:
            return account
        matches = [c for c in people.get(_text(account["id"]), ())
                   if (not contact_id or contact_id == _text(c.get("id")))
                   and (not name or name == _name(c.get("name")))]
        return matches[0] if len(matches) == 1 else {}

    return lookup


def fill_ticket_phones(request, rows):
    """Call only on response copies. Never guess a person from customer alone."""
    if not rows or getattr(request, "session", {}).get("active_platform") != "pds":
        return
    crm = getattr(getattr(getattr(request, "app", None), "state", None), "crm_store", None)
    lookup = None
    for row in rows:
        if row.get("platform") not in ("pds", "", None) or row.get("kind") == "task":
            continue
        phone = _first(row, "phone", "phone_number", "contact_phone", "site_contact_phone", "customer_phone")
        cell = _first(row, "cell_phone", "mobile", "mobile_phone", "contact_cell_phone", "cell")
        # A ticket-specific pair takes precedence. Also respect a manually
        # cleared cell on edited tickets, and never mix in a switchboard
        # number if an anonymous ticket already supplies its own callback.
        named = row.get("contact") or row.get("contact_id") or row.get("contact_name")
        if ((not phone or not cell) and (named or not (phone or cell))
                and "cell_phone" not in row and hasattr(crm, "ticket_phone_directory")):
            if lookup is None:
                lookup = _directory_lookup(*crm.ticket_phone_directory())
            source = lookup(row)
            main = _first(source, "phone_number", "phone")
            cell = cell or _first(source, "cell_phone", "mobile", "mobile_phone")
            # Earlier intake copied a lone cell (or the preferred mobile)
            # into phone, so recover the distinct office line if available.
            if not phone or (cell and _number(phone) == _number(cell)):
                phone = main
        if cell and _number(cell) == _number(phone):
            phone = ""
        if phone or cell:
            row["phone"] = phone
            if cell:
                row["cell_phone"] = cell


def card_phone_fields(request, jobs):
    """Index only callback values for reduced schedule and Open Work cards."""
    copies = [dict(job) for job in jobs]
    fill_ticket_phones(request, copies)
    return {job["id"]: {field: _text(job[field]) for field in ("phone", "cell_phone") if field in job}
            for job in copies if job.get("id")}
