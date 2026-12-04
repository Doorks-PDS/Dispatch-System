"""Resolve staff intake fields against the selected PDS customer's saved directory."""
import re


def key(text):
    return " ".join(re.findall(r"[\w]+", str(text or "").casefold()))


def address_key(text):
    aliases = {"drive":"dr", "street":"st", "avenue":"ave", "road":"rd", "boulevard":"blvd",
               "lane":"ln", "suite":"ste", "california":"ca"}
    return " ".join(aliases.get(word, word) for word in key(text).split())


def clear_links(task, changes):
    fields = task["fields"]
    if changes.get("customer", fields.get("customer")) != fields.get("customer"):
        dependent = ("address", "contact", "email", "phone")
    elif changes.get("contact", fields.get("contact")) != fields.get("contact"):
        dependent = ("email", "phone")
    else:
        dependent = ()
    for field in dependent:
        if field not in changes:
            fields.pop(field, None)


def resolve(request, task, changes):
    fields = task["fields"]
    crm = getattr(request.app.state, "crm_store", None)
    fields.pop("customer_id", None)
    fields.pop("address_id", None)
    fields.pop("contact_id", None)
    task.pop("directory_choices", None)
    if not crm or not fields.get("customer"):
        return
    matches = [c for c in crm.list_customers() if key(c.get("company_name")) == key(fields["customer"])]
    if len(matches) != 1 or not matches[0].get("id"):
        return
    customer = matches[0]
    fields.update(customer_id=customer["id"], customer=customer["company_name"])
    store = getattr(request.app.state, "address_store", None)
    sites = store.saved_for_customer(customer["id"], customer["company_name"]) if hasattr(store, "saved_for_customer") else []
    # The account address is also searchable when the dispatcher names that street.
    account_site = str(customer.get("address") or "").strip()
    if account_site and not any(address_key(s["address"]) == address_key(account_site) for s in sites):
        sites.append({"id":"", "address":account_site, "account_address":True})
    contacts = crm.list_contacts(customer_id=customer["id"]) if hasattr(crm, "list_contacts") else []
    # New or explicitly edited text wins. Never take contact details from another company.
    requested = address_key(fields.get("address"))
    selected = [s for s in sites if address_key(s["address"]) == requested]
    if not selected and len(requested.split()) >= 2:
        selected = [s for s in sites if address_key(s["address"]).startswith(requested + " ")]
    if not requested and "address" not in changes:
        selected = [s for s in sites if not s.get("account_address")]
    if len(selected) == 1:
        fields.update(address=selected[0]["address"], address_id=selected[0]["id"])
    requested = key(fields.get("contact"))
    selected = [c for c in contacts if key(c.get("name")) == requested] if requested else contacts
    if len(selected) == 1 and (requested or "contact" not in changes):
        contact = selected[0]
        fields.update(contact=contact["name"], contact_id=contact["id"])
        for field, value in (("email", contact.get("email")), ("phone", contact.get("cell_phone") or contact.get("phone_number"))):
            if value and field not in changes and not fields.get(field):
                fields[field] = value
    task["directory_choices"] = {"address": [s["address"] for s in sites if s.get("address")],
                                 "contact": [c["name"] for c in contacts if c.get("name")]}
