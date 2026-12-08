"""Promote an individual PDS lead to a reviewed billing identity when the office is ready."""

from uuid import uuid4

from fastapi import HTTPException
from app.services import (
    pds_desktop_directory as directory,
    pds_desktop_masters as masters,
    pds_qbwc as desktop,
)
from app.services.file_transaction import file_transaction
from app.services.job_history import editor_fields
from app.services.moses_pds_document_email import _mailboxes


def ticket(request, job_id):
    job = request.app.state.calendar_store.get_job(job_id)
    if (
        not job
        or job.get("kind") not in ("sales_lead", "dispatch")
        or str(job.get("source", "")).upper().startswith("LEGACY")
    ):
        raise HTTPException(404, "Choose a current PDS lead or dispatch ticket.")
    return job


def identity_fields(job):
    return {
        k: str(job.get(k) or "")
        for k in ("id", "customer", "customer_id", "contact", "email", "phone", "address")
    }


def account_candidate(job, accounts):
    """A stored ID wins. A legacy ticket can reuse only one exact billing identity."""
    if job.get("customer_id"):
        return job["customer_id"]
    def name(value):
        return " ".join(str(value or "").casefold().split())
    target = name(job.get("customer"))
    matches = [row for row in accounts if target and name(row.get("company_name")) == target]
    if len(matches) == 1 and not matches[0].get("deactivated_at") and matches[0].get("active") is not False:
        return matches[0].get("id") or ""
    return ""


def inherited_account(request, job):
    if not job or job.get("customer_id") or not getattr(request.app.state,"crm_store",None):
        return job
    cid = account_candidate(job, request.app.state.crm_store.list_customers())
    if cid:
        try:
            if directory.reference(request, "customers", cid, job.get("customer","")):
                return {**job, "customer_id":cid}
        except HTTPException as exc:
            if exc.status_code not in (403,404,409,422,503):
                raise
    return job


def candidate_accounts(request, job):
    words = directory.search_words(job.get("customer"))
    return [
        r
        for r in request.app.state.crm_store.list_customers()
        if r.get("id")
        and (
            r["id"] == job.get("customer_id")
            or (words and words[0] in directory.compact_name(r.get("company_name")))
        )
    ]


def preview(request, record, db, job):
    scope = directory.company_scope(record)
    entries = candidate_accounts(request, job)
    cid = account_candidate(job, entries)
    if not job.get("customer_id") and cid and not directory.link_row(db, scope, "customers", cid):
        cid = ""
    local = next((r for r in entries if r["id"] == cid), None)
    if cid and not local:
        raise HTTPException(409, "The saved billing customer is missing. Review the ticket first.")
    state, detail = "", ""
    if local:
        state, detail = masters.catalog_state(db, record, "customers", cid, local["company_name"])
        if state == "review":
            state = "needs_match"
    return dict(
        revision=masters.source_revision(
            [
                scope,
                identity_fields(job),
                sorted((r["id"], masters.source_revision(masters.fields(r, "customers"))) for r in entries),
            ]
        ),
        company=job.get("customer", ""),
        customer_id=cid,
        contact=job.get("contact", ""),
        phone=job.get("phone", ""),
        address=job.get("address", ""),
        email=job.get("email", ""),
        linked=state == "linked",
        queue_state=state,
        match_detail=detail,
        customers=[dict(id=r["id"], name=r["company_name"]) for r in entries],
    )


def view(request, job_id):
    with directory.profile(request, require_catalog=False, ticket_setup=True) as (_, record), directory.connection(
        request
    ) as db:
        return preview(request, record, db, ticket(request, job_id))


def search_desktop(request, job_id, term):
    with directory.profile(request, require_catalog=False, ticket_setup=True) as (_, record):
        job = ticket(request, job_id)
        catalog = directory.summary(record)
        result = dict(run='', items=[], more=False)
        if catalog['run']:
            with directory.connection(request) as db:
                result = directory.search_names(db, record, 'customers', term, suggestion=job.get('customer'))
        return {**result, 'updated_at':catalog['updated_at'], 'requested':catalog['requested']}


def refresh_desktop(request, job_id):
    with directory.profile(request, require_catalog=False, ticket_setup=True) as (path, record):
        ticket(request, job_id)
        record['directory_requested'] = directory.company_scope(record)
        desktop._store(path, record)
        return directory.summary(record)


def validate_selection(db, record, payload, cid):
    target = directory.reviewed_target(db, record, 'customers', payload.directory_run, payload.desktop_id)
    scope = directory.company_scope(record)
    current = directory.link_row(db, scope, 'customers', cid)
    if current != target['id']:
        directory.check_shared_billing(db, scope, cid, target['id'], payload.shared_billing)
    if current and current != target['id']:
        raise HTTPException(409, 'This billing account already has a different QuickBooks link. Review it in QuickBooks Hub.')
    key = masters.queue_key(scope, 'customers', cid)
    queued = record.get('master_queue', {}).get(key)
    if queued and (queued['state'] == 'issued' or
                   (queued['state'] == 'queued' and record.get('session', {}).get('master_key') == key)):
        raise HTTPException(409, 'Web Connector is processing this customer. Refresh after that update finishes.')
    return target


def promote(request, job_id, payload):
    crm = request.app.state.crm_store
    calendar = request.app.state.calendar_store
    with directory.profile(request, require_catalog=False, ticket_setup=True) as (path, record), directory.connection(
        request
    ) as db, file_transaction(calendar.path), file_transaction(crm.customers_path):
        job = ticket(request, job_id)
        scope = directory.company_scope(record)
        params = payload.model_dump()
        if not payload.shared_billing:
            params.pop('shared_billing', None)  # Preserve setup retry keys from older releases.
        if not payload.desktop_id and not payload.directory_run:
            for field in ("desktop_id", "directory_run"):
                params.pop(field)
        elif not payload.desktop_id or not payload.directory_run:
            raise HTTPException(422, "Choose a customer from the current QuickBooks search results.")
        key = masters.source_revision([scope, job_id, params])
        saved = record.setdefault("lead_customer_setups", {})
        plan = saved.get(key)
        if plan and plan.get("result") and job.get("customer_id") == plan["customer_id"]:
            if not payload.desktop_id or directory.link_row(db, scope, 'customers', plan["customer_id"]) == payload.desktop_id:
                return plan["result"]
        target = (validate_selection(db, record, payload, plan["customer_id"] if plan else payload.customer_id)
                  if payload.desktop_id else None)
        before = identity_fields(job)
        if not plan:
            info = preview(request, record, db, job)
            if payload.revision != info["revision"]:
                raise HTTPException(
                    409, "This ticket or a possible billing match changed. Reopen the setup."
                )
            if payload.create == bool(payload.customer_id) or (
                before["customer_id"] and (payload.create or payload.customer_id != before["customer_id"])
            ):
                raise HTTPException(409, "Choose the linked customer or explicitly create a new one.")
            if not payload.create and payload.customer_id not in {c["id"] for c in info["customers"]}:
                raise HTTPException(409, "Select a current billing match for this lead.")
            name = masters.clean(payload.account_name, 255)
            qb_name = masters.clean(payload.qb_name, 41)
            if ":" in qb_name:
                raise HTTPException(422, "Use a top-level QuickBooks name without a colon.")
            if payload.create:
                matches = [
                    r
                    for r in crm.list_customers()
                    if directory.norm(r["company_name"]) == directory.norm(name)
                ]
                if matches:
                    raise HTTPException(
                        409, "That billing customer already exists in Doorks. Choose the existing record."
                    )
                if (
                    payload.billing_email
                    and len(_mailboxes(payload.billing_email, field="Billing mailbox")) != 1
                ):
                    raise HTTPException(422, "Review the accounts-payable mailbox.")
            plan = dict(before=before, customer_id=payload.customer_id, company=name, setup_key=uuid4().hex)
            saved[key] = plan
            desktop._store(path, record)
        elif any(
            before[k] != v for k, v in plan["before"].items() if k not in ("customer", "customer_id")
        ) or (
            (before["customer_id"], before["customer"])
            not in [
                (plan["before"]["customer_id"], plan["before"]["customer"]),
                (plan["customer_id"], plan["company"]),
            ]
        ):
            raise HTTPException(409, "The lead changed during setup. Review it again.")
        if payload.create:
            local = next(
                (r for r in crm.list_customers() if r.get("lead_setup_id") == plan["setup_key"]), None
            )
            if not local:
                if any(
                    directory.norm(r["company_name"]) == directory.norm(plan["company"])
                    for r in crm.list_customers()
                ):
                    raise HTTPException(409, "A matching customer now exists. Reopen and select it.")
                fields = dict(
                    company_name=plan["company"],
                    invoice_email=payload.billing_email.strip(),
                    billing_address=payload.billing_address.strip(),
                    phone_number=payload.phone.strip(),
                )
                masters.checked_fields(
                    masters.fields(fields, "customers"), "customers", payload.qb_name, "", "", "", False
                )
                local = crm.create_customer(fields, lead_setup_id=plan["setup_key"])
        else:
            local = next((r for r in crm.list_customers() if r["id"] == payload.customer_id), None)
            if not local:
                raise HTTPException(409, "The selected billing customer changed.")
        cid = local["id"]
        plan.update(customer_id=cid, company=local["company_name"])
        desktop._store(path, record)
        if before["customer_id"] != cid:
            calendar.update_job(
                job_id, dict(customer_id=cid, customer=local["company_name"], **editor_fields(request))
            )
        if target:
            pending = record.get('master_queue', {}).get(masters.queue_key(scope, 'customers', cid))
            if pending and pending['state'] == 'queued':
                pending.update(state='blocked', detail='Office selected an existing Desktop customer.')
                desktop._store(path, record)
            directory.save_link(request, db, record, 'customers', cid, target, '', shared_billing=payload.shared_billing)
            db.commit()  # Persist the reviewed ListID before acknowledging this retryable setup.
            result = dict(status="linked", customer_id=cid, message=f"{local['company_name']} is linked to {target['name']} in QuickBooks.")
            plan["result"] = result
            desktop._store(path, record)
            return result
        raw = masters.fields(local, "customers")
        name, accounts = masters.checked_fields(raw, "customers", payload.qb_name, "", "", "", False)
        state = "available"
        for label in (raw["name"], name):
            state, _ = masters.catalog_state(db, record, "customers", cid, label)
            if state != "available":
                break
        if state == "available":
            masters.queue_entry(request, record, "customers", cid, raw, name, accounts, False)
            state = "queued"
        if state == "review":
            state = "needs_match"
        message = f"The ticket is linked to {local['company_name']} in Doorks."
        result = dict(status=state, message=message, customer_id=cid)
        plan["result"] = result
        desktop._store(path, record)
        return result
