"""Office-only directory overview for a saved dispatch or sales lead."""
from collections import Counter

from fastapi import HTTPException

from app.services.pds_inquiry_jobs import eligible, norm
from app.services.pds_roles import can_view_prices


def _public(row, keys):
    return {key: row.get(key) or "" for key in keys.split() if isinstance(row.get(key), (str, int))}


def _active(row):
    return (isinstance(row,dict) and row.get('id') and (row.get('platform') or 'pds')=='pds'
            and not any(row.get(key) for key in ('deleted_at','deleted','archived','archived_at'))
            and norm(row.get('status')) not in ('deleted','archived','trash'))


def _one(items):
    return items[0] if len(items) == 1 else None


def profile(req, job_id):
    if (req.session.get("active_platform") != "pds" or not (getattr(req.state,"auth_user",None) or {}).get("id")
            or not can_view_prices(req)):
        raise HTTPException(403, "Open the PDS office workspace.")
    state = req.app.state
    # The read-only accessors avoid backfilling old contact and approval data on a preview.
    jobs = [job for job in state.calendar_store.report_jobs() if eligible(job)
            and job.get("kind") in (None,"","sales_lead","dispatch")]
    counts = Counter(j["id"] for j in jobs)
    jobs = [j for j in jobs if counts[j["id"]] == 1]
    ticket = _one([j for j in jobs if j["id"] == job_id])
    if not ticket:
        raise HTTPException(404,"This ticket is unavailable.")
    accounts, people = state.crm_store.ticket_phone_directory()
    accounts = [c for c in accounts if _active(c)]
    company_counts = Counter(norm(c.get("company_name")) for c in accounts)
    company = norm(ticket.get("customer"))
    owner = ticket.get("customer_id")
    # Explicit but unavailable IDs must never fall back to another account of the same name.
    choices = [c for c in accounts if (c["id"]==owner if owner else company and norm(c.get("company_name"))==company)]
    customer = _one(choices)
    ambiguous = dict(reason="Check the customer in the directory. This ticket does not identify one saved account.")
    if not customer or sum(c['id']==customer['id'] for c in accounts) != 1:
        return ambiguous
    name = norm(customer.get('company_name'))
    if not name or (company and company!=name and company_counts[company]):
        return ambiguous

    def belongs(row, field):
        if row.get('customer_id'):
            return row['customer_id']==customer['id']
        return company_counts[name]==1 and norm(row.get(field))==name

    people = [p for p in people if _active(p)]
    person_counts = Counter(p["id"] for p in people)
    related = [p for p in people if person_counts[p['id']]==1 and belongs(p,'company_name')]
    unique_names = Counter(norm(p.get('name')) for p in related)
    person_ids = {p['id'] for p in related}
    by_name = {norm(p['name']):p['id'] for p in related if norm(p.get('name')) and unique_names[norm(p['name'])]==1}

    def person(job):
        direct = job.get('contact_id')
        if direct:
            return direct if direct in person_ids else ""
        return by_name.get(norm(job.get("contact") or job.get("contact_name")), "")

    related_jobs = []
    for job in jobs:
        if not belongs(job,'customer'):
            continue
        item = _public(job,"id job_number status kind address contact date")
        item.update(contact_id=person(job),scope=" ".join(str(job.get("description") or job.get("job_notes") or "").split())[:175])
        item['date'] = item.get('date') or str(job.get('created_at') or '')[:10]
        related_jobs.append(item)
    related_jobs.sort(key=lambda j:(j['id']==job_id,j['date'],j['job_number']),reverse=True)
    return dict(customer=_public(customer,"id company_name address city state zip_code phone_number cell_phone email "
                                          "invoice_email invoice_cc billing_address payment_terms notes"),
                contacts=[_public(p,"id company_name customer_id name title phone_number cell_phone email notes")
                          for p in sorted(related,key=lambda row:norm(row.get('name')))],
                active_contact=person(ticket),jobs=related_jobs)
