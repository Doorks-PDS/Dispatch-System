"""Build the PO envelope from the signed-in sender and the linked supplier."""
from fastapi import HTTPException
from app.services import pds_mail_routing as routing
from app.services.moses_pds_document_email import _mailboxes
from app.services.pds_staff_email_613 import _valid_email


def envelope(request, platform, item, to, configured, selected=(), *, include_choices=False):
    actor = request.state.auth_user if isinstance(request.state.auth_user, dict) else {}
    sender = _valid_email(actor.get("email"))
    if platform == "pds":sender = routing.staff_email(request) or sender
    if not sender and platform == "pds":
        store = getattr(request.app.state, "employees_store", None)
        linked = [r for r in store.list() if r.get("login_user_id") == actor.get("id")
                  and r.get("active") is not False] if store and actor.get("id") else []
        if len(linked) == 1:
            sender = _valid_email(linked[0].get("email"))
    if not sender:
        raise HTTPException(409, "Add an email to your signed-in employee account before sending a purchase order.")
    defaults = _mailboxes(configured, field="Purchasing CC") + [sender]
    if platform=='pds':defaults.extend(routing.OFFICE)
    choices = {}
    def add(name, email, group):
        if _valid_email(email):
            choices[email.casefold()] = dict(name=name or email, email=email, group=group)
    if selected or include_choices:
        supplier_id = item.get("supplier_id") or item.get("vendor_id")
        if platform == "pds":
            from app.services.pds_account_recipients import directory
            from app.routers.pds_purchase_orders import _supplier_path, _read
            staff = directory(request)["items"]
            suppliers = _read(_supplier_path(request), []) if supplier_id else []
        else:
            from app.routers.workspaces import location, load
            staff = load(location(request, platform, "employees")) if platform == "doorks" else []
            suppliers = load(location(request, platform, "vendors")) if supplier_id else []
        for row in staff:
            if row.get("active") is not False:
                add(row.get("name"), row.get("email"), "Employee")
        matches = [s for s in suppliers if str(s.get("id")) == str(supplier_id)]
        if len(matches) == 1 and not (matches[0].get("deactivated_at") or matches[0].get("supplier_archived")):
            supplier = matches[0]
            add(supplier.get("contact") or supplier.get("name"), supplier.get("email"), "Vendor contact")
            for address in _mailboxes(supplier.get("contact_emails"), field="Vendor contacts", maximum=35):
                add(supplier.get("name"), address, "Vendor contact")
            for contact in supplier.get("contacts") or []:
                if isinstance(contact, dict):
                    add(contact.get("name"), contact.get("email"), "Vendor contact")
    chosen = _mailboxes(list(selected), field="Selected CC", maximum=35)
    if any(address.casefold() not in choices for address in chosen):
        raise HTTPException(409, "A selected contact is no longer available for this PO. Review the recipients again.")
    seen = {to.casefold()}
    def unique(addresses):
        result = []
        for address in addresses:
            if address.casefold() not in seen:
                result.append(address)
                seen.add(address.casefold())
        return result
    mandatory = unique(defaults)
    available = sorted((row for key,row in choices.items() if key not in seen), key=lambda r:(r["group"],r["name"],r["email"]))
    return dict(to=to, sender=sender, required_cc=mandatory, choices=available, cc=mandatory+unique(chosen))
