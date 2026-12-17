"""Read-only joins for PDS directory profiles."""
from collections import Counter
from fastapi import HTTPException

from app.services.pds_roles import can_view_prices, scope_text


# Legacy CRM and site records are schemaless. Limit field responses to
# contact and service-location attributes, even for an existing intake match.
_CONTACT_FIELDS = frozenset((
    "id", "name", "title", "company_name", "customer_id", "customer", "contact",
    "phone_number", "cell_phone", "email", "invoice_email", "invoice_cc",
    "address", "billing_address", "city", "state", "zip_code", "label", "notes",
    "source", "readonly", "job_number", "created_at", "updated_at",
))


def visible_row(request, row, role=None):
    if can_view_prices(request, role):
        return row
    return {key: scope_text(value) if key in {"label", "notes", "address", "billing_address"} else value
            for key, value in row.items()
            if key in _CONTACT_FIELDS and isinstance(value, (str, int, bool))}


def key(value):
    return str(value or "").strip().casefold()


def project(rows, fields):
    return [{k: row[k] for k in fields.split() if k in row} for row in rows]


def related(kind, profile, customers, contacts, companies, jobs, docs, orders, payments=None, bills=None):
    customer_side = kind in ("customer", "contact")
    name = key(profile.get("company_name" if customer_side else "name"))
    owner = profile.get("id" if kind == "customer" else "customer_id")
    unique = bool(name) and sum(key(r.get("company_name" if customer_side else "name")) == name
                                for r in (customers if customer_side else companies)) == 1
    if kind == "contact" and owner:
        customer = next((c for c in customers if c["id"] == owner), {})
        name = key(customer.get("company_name"))
        unique = bool(name) and sum(key(c.get("company_name")) == name for c in customers) == 1

    def account(row):
        if row.get("customer_id") and owner:
            return row["customer_id"] == owner
        return unique and key(row.get("customer")) == name

    def company(row):
        for field, expected in (("supplier_id","supplier"),("service_vendor_id","vendor"),("vendor_id","vendor")):
            if row.get(field):
                return kind == expected and row[field] == profile["id"]
        return unique and key(row.get("vendor") or row.get("supplier") or row.get("party")) == name

    def at_account(contact):
        if owner and contact.get("customer_id"):
            return owner == contact["customer_id"]
        return unique and key(contact.get("company_name")) == name

    person = key(profile.get("name"))
    unique_person = bool(person) and sum(at_account(c) and key(c.get("name")) == person for c in contacts) == 1
    def contact_job(row):
        if row.get("contact_id"):
            return row["contact_id"] == profile["id"]
        return unique_person and key(row.get("contact")) == person

    orders = [o for o in orders if customer_side or company(o)]
    job_numbers = Counter(key(j.get("job_number")) for j in jobs)
    def linkage(row):
        return key(row.get("work_order_number") or row.get("work_order") or row.get("job_number"))
    linked_ids = {o["job_id"] for o in orders if o.get("job_id")}
    linked_numbers = {linkage(o) for o in orders if not o.get("job_id") and linkage(o)}
    if customer_side:
        jobs = [j for j in jobs if account(j) and (kind == "customer" or contact_job(j))]
    else:
        jobs = [j for j in jobs if j.get("id") in linked_ids or
                (key(j.get("job_number")) in linked_numbers and job_numbers[key(j.get("job_number"))] == 1)]
    ids = {j["id"] for j in jobs if j.get("id")}
    numbers = {key(j["job_number"]) for j in jobs if j.get("job_number") and job_numbers[key(j["job_number"])] == 1}
    def job_link(row):
        return row["job_id"] in ids if row.get("job_id") else linkage(row) in numbers
    if customer_side:
        orders = [o for o in orders if job_link(o)]
    docs = [d for d in docs if d.get("platform") in (None,"","pds") and d.get("type") in ("invoice","estimate")
            and (not customer_side or not d.get("customer_id") or not owner or d["customer_id"] == owner)
            and (job_link(d) or (kind=="customer" and account(d)))]
    result = dict(jobs=project(jobs,"id job_number address status date contact"),
                  documents=project(docs,"type number filename date customer"),
                  orders=project(orders,"id po_number vendor status date"))
    if payments is not None:
        invoices = {key(d.get("number")) for d in docs if d["type"]=="invoice" and d.get("number")}
        selected = [p for p in payments if (p.get("direction")=="received" and unique and key(p.get("party"))==name
                    and (kind=="customer" or key(p.get("reference_id")) in invoices))] if customer_side else [
                    p for p in payments if p.get("direction")=="sent" and company(p)]
        result["payments"] = project(selected,"date reference_id amount method")
        if not customer_side:
            result["bills"] = project([b for b in bills if company(b)],"bill_number date amount status")
    return result


def history(request,kind,identifier):
    from app.routers import pds_purchase_orders as po, accounting_ledger as ledger
    if request.session.get("active_platform")!="pds" or not getattr(request.state,"auth_user",None) or not can_view_prices(request):
        raise HTTPException(403,"Open the PDS office workspace.")
    state=request.app.state
    customers=state.crm_store.list_customers()
    contacts=state.crm_store.list_contacts()
    suppliers=po.list_suppliers(request)["items"]
    vendors=po.service_vendors(request)["items"]
    directory={"customer":customers,"contact":contacts,"supplier":suppliers,"vendor":vendors}.get(kind,[])
    profile=next((r for r in directory if r.get("id")==identifier),None)
    if not profile:raise HTTPException(404,"Directory record unavailable.")
    payments=bills=None
    try:
        ledger.guard(request,"pds")
    except HTTPException as error:
        if error.status_code!=403:raise
    else:
        payments=ledger.listing("pds","payments",request)["items"]
        bills=ledger.listing("pds","bills",request)["items"] if kind in ("supplier","vendor") else []
    return related(kind,profile,customers,contacts,suppliers+vendors,state.calendar_store.list_jobs(),
                   state.documents_store.list_documents(),po.list_orders(request)["items"],payments,bills)
