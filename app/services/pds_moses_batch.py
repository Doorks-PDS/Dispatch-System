"""Unnumbered office drafts and first-send review for PDS Job Flow."""
import hashlib
import json
import math
import os
import re
import uuid
from collections import defaultdict
from contextlib import closing, nullcontext
from datetime import datetime, timezone
from pathlib import Path

from fastapi import HTTPException

from app.routers import documents
from app.services import customer_delivery, moses_pds_document_email as mail
from app.services import pds_desktop_directory as directory, pds_document_brief as brief
from app.services import pds_document_queue as queue, pds_estimate_progress, pds_field_parts
from app.services import pds_hub_summary, pds_invoice_card, pds_job_pages, pds_supplier_quote_needs as pricing_flags
from app.services.file_transaction import file_transaction, atomic_write_text
from app.services.pds_document_activity import _approved, _linked_job, read_approval_items
from app.services.pds_quote_followup import has_scope
from app.services.pds_roles import OFFICE_ROLES
from app.services.pds_lead_customer import account_candidate
from app.services.pds_invoice_description import invoice_description
from app.services.pds_field_visits import service_day
from app.services.pds_proposal_review import field_tool, paired_threshold_scope
from app.services.pds_sick_leave import office_today


def guard(request, write=False):
    queue._guard(request)
    if write and request.state.auth_role not in {"office_admin", "office"}:
        raise HTTPException(403, "Office access is required.")


def signature(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def packet_path(request, job_id, kind):
    return Path(request.app.state.data_dir) / "moses_pds" / "billing_board" / (signature([job_id,kind])+".json")


def read_packet(path):
    return json.loads(path.read_text()) if path.is_file() else {}


def _delivery_holds(deliveries):
    # An earlier acceptance or later pending proposal does not clear an ambiguous attempt.
    return {(snap.get("kind"), snap.get("number"))
            for event in deliveries if event.get("state") in {"sending", "uncertain"}
            and (snap := event.get("snapshot")) and snap.get("number")}


def snapshot(request, *, include_holds=False):
    guard(request)
    jobs = queue.job_index(request)
    groups = defaultdict(list)
    for job in jobs.values():
        groups[job.get("status")].append(job)
    work = {r["id"]:r["review_documents"] for r in pds_job_pages.review_jobs(request, groups)}
    linked, deposits = defaultdict(list), defaultdict(list)
    from app.services.pds_center_delivery import import_previous
    import_previous(request)
    deliveries = mail._load(mail._file(request))
    accepted = defaultdict(list)
    for event in deliveries:
        snap = event.get("snapshot", {})
        if event.get("state") == "sent" and snap.get("kind") in ("invoice", "estimate") and snap.get("service_note") != mail.PO_UPDATE_NOTE and not mail.is_invoice_copy(snap):
            accepted[snap["kind"],snap["number"]].append(event)
    sent = {}
    store = request.app.state.documents_store
    for doc in store.list_indexed_documents():
        kind, number = doc.get("type"), doc.get("number")
        if kind not in ("estimate","invoice") or not number or (doc.get("platform") or "pds")!="pds":
            continue
        events = accepted.get((kind,number), [])
        if events:
            from app.services.pds_center_delivery import current_receipt
            event = current_receipt(store, doc, events)
            if event:
                sent[kind,number] = event
        parent = _linked_job(doc, [jobs[doc['job_id']]] if doc.get('job_id') in jobs else jobs.values())
        if parent and doc.get("invoice_purpose")=="materials_deposit":
            deposits[parent["id"]].append(number)
        elif parent:
            linked[parent["id"],kind].append(doc)
    result = jobs, work, linked, sent, deposits
    return (*result, _delivery_holds(deliveries)) if include_holds else result


def form_sources(job, kind):
    forms = [f for f in job.get("completion_forms") or [] if isinstance(f,dict)]
    forms.extend(dict(f,form_kind="recommendation") for f in job.get("recommendation_forms") or [] if isinstance(f,dict))
    return [f for f in forms if kind=="estimate" or not brief.recommendation(f,job)]


def source_key(job, kind):
    return signature([kind, {k:job.get(k) for k in ("customer","customer_id","address","job_number","status","description","recommendations","po_number","status_history")},form_sources(job,kind)])


def material_summary(doc):
    return [dict(code=str(i.get("code") or ""),description=str(i.get("description") or ""),qty=i.get("qty"),rate=i.get("rate"))
            for i in doc.get("items") or [] if isinstance(i,dict)]


def blockers(editor):
    out = []
    if not str(editor.get("work") or "").strip():
        out.append("Enter the customer description.")
    items = editor.get("items") or []
    def valid(v, minimum):
        try:
            value = float(v)
            return math.isfinite(value) and value >= minimum
        except (TypeError, ValueError):
            return False
    if not items or any(not isinstance(i,dict) or not str(i.get("description") or "").strip() or
                        not valid(i.get("qty"),0.000001) or not valid(i.get("rate"),0) for i in items):
        out.append("Review line items, quantities and prices.")
    elif not any(float(i["rate"])>0 for i in items):
        out.append("Enter the billable amount.")
    if not str(editor.get("terms") or "").strip():
        out.append("Select payment terms.")
    if not str(editor.get("completed_by") or "").strip():
        out.append("Choose who prepared the document.")
    tax = editor.get("tax_rate")
    if not valid(tax,0) or float(tax)>100:
        out.append("Select the jobsite sales tax rate.")
    return out


def qb_link(request, job):
    if not job.get("customer_id"):
        return None
    try:
        return directory.reference(request,"customers",job["customer_id"],job.get("customer",""))
    except HTTPException as exc:
        if exc.status_code not in (403,404,409,422,503): raise
        return None


def upload_log(request):
    return Path(request.app.state.data_dir) / "moses_pds" / "billing_board_uploads.json"


def historical_invoice_number(request,job):
    docs=[doc for doc in request.app.state.documents_store.list_indexed_documents()
          if doc.get("job_id")==job["id"] and doc.get("job_number")==job.get("job_number")
          and doc.get("type")=="invoice" and (doc.get("platform") or "pds")=="pds"
          and doc.get("invoice_purpose")!="materials_deposit"]
    if not docs:return ""
    sent={r["snapshot"].get("number") for r in mail._load(mail._file(request))
          if r.get("state")=="sent" and not mail.is_invoice_copy(r.get("snapshot")) and (r.get("snapshot") or {}).get("job_id")==job["id"]
          and r["snapshot"].get("kind")=="invoice"}
    receipts=read_packet(upload_log(request))
    for doc in docs:
        history=receipts.get("invoice/"+doc["number"],[])
        if history and history[-1].get("uploaded") and history[-1].get("version")==signature(doc):
            sent.add(doc["number"])
    numbers={doc["number"] for doc in docs if doc["number"] in sent}
    return next(iter(numbers)) if len(numbers)==1 else ""


def upload_status(request, kind, number):
    guard(request, True)
    matches = [d for d in request.app.state.documents_store.list_indexed_documents()
               if d.get("number")==number and d.get("type")==kind and (d.get("platform") or "pds")=="pds"]
    if len(matches)!=1:
        raise HTTPException(409, "Choose a unique saved PDS document.")
    version = signature(matches[0])
    events = read_packet(upload_log(request)).get(kind + "/" + number, [])
    event = events[-1] if events and events[-1]["version"]==version and events[-1]["uploaded"] else {}
    method = event.get("method","upload") if event else ""
    return {"version":version,"uploaded":method=="upload","method":method}


def record_upload(request, kind, number, version, uploaded, method="upload"):
    guard(request, True)
    store = request.app.state.documents_store
    path = upload_log(request)
    ledger = mail._file(request)
    # A stale board cannot bypass the provider hold with "Mark already emailed".
    with (mail._locked(ledger) if uploaded else nullcontext()), file_transaction(store.index_path), file_transaction(path):
        if uploaded and (kind, number) in _delivery_holds(mail._load(ledger)):
            raise HTTPException(409, "Check delivery history before marking this document as delivered.")
        status = upload_status(request, kind, number)
        if status["version"]!=version:
            raise HTTPException(409, "This document changed. Reopen the saved version.")
        log = read_packet(path)
        events = log.setdefault(kind + "/" + number, [])
        if status["method"] and status["method"]!=method:
            raise HTTPException(409,"The handoff changed. Refresh the board.")
        if bool(status["method"]) != uploaded:
            events.append(dict(version=version, uploaded=uploaded, method=method, by=actor(request), at=mail._now()))
            path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(path, json.dumps(log))
    if uploaded and kind == "invoice":
        doc = store.get_document(number+".pdf") or {}
        calendar = getattr(request.app.state, "calendar_store", None)
        if calendar and doc.get("job_id") and doc.get("invoice_purpose") != "materials_deposit":
            with file_transaction(calendar.path):
                job = calendar.get_job(doc["job_id"])
                if job and job.get("job_number")==doc.get("job_number") and not job.get("invoice_number"):
                    calendar.update_job(job["id"], {"invoice_number":number})
    return {"uploaded": uploaded and method=="upload", "method": method if uploaded else ""}


def invoice_estimates(job, estimates, approvals):
    """Offer this job's itemized PDS quotes, approved first, to both invoice entry points."""
    options = {}
    paired = re.search(r"complete\s*/\s*quote", job.get("status") or "", re.I)
    followup = re.sub(r"[\s#\u200b-\u200d\ufeff]", "", str(job.get("sent_quote_number") or "")).upper().removesuffix(".PDF")
    for doc in estimates:
        number = doc.get("number")
        if doc.get("type") != "estimate" or (doc.get("platform") or "pds") != "pds":
            continue
        if not doc.get("items") or not isinstance(number, str) or not re.fullmatch(r"RE[0-9]+", number):
            continue
        if job.get("customer_id") and doc.get("customer_id") not in (None, "", job["customer_id"]):
            continue
        linked = _linked_job(doc, [job])
        if not linked:
            continue
        approved = _approved("estimate", number, linked, approvals)
        explicit = "approved" in approvals.get("estimate:" + number, {})
        if explicit and not approved:
            continue
        # The quote issued for follow-up work on Complete/Quote is not
        # evidence of completed work. Only its own approval can override this.
        if paired and number == followup and not explicit:
            continue
        options[number] = approved
    return dict(sorted(options.items(), key=lambda pair: not pair[1]))


def invoice_estimate_previews(estimates, choices):
    """Show only the original totals. The invoice may have a deposit deducted."""
    previews = {}
    for estimate in estimates:
        number = estimate.get("number")
        if number not in choices:
            continue
        scope = " ".join(str(estimate.get("work") or "").split())
        previews[number] = dict(
            scope=scope if len(scope) <= 160 else scope[:159].rstrip() + "…",
            total=pds_hub_summary.document(estimate)["total"],
            terms=str(estimate.get("terms") or "").strip()[:80],
            po=str(estimate.get("po_number") or "").strip()[:80],
        )
    return previews


def rows(request, saved=False, *, focus=None):
    guard(request)
    jobs, work, links, sent, deposits, holds = snapshot(request, include_holds=True)
    approvals = None
    uploads = read_packet(upload_log(request))
    def upload_fields(doc):
        events = uploads.get(doc["type"] + "/" + doc["number"], [])
        version = signature(doc)
        receipt = events[-1] if events and events[-1]["version"]==version and events[-1]["uploaded"] else {}
        bucket="Marked emailed" if receipt.get("method")=="email" else "Marked uploaded"
        return dict(upload_version=version, upload_receipt=receipt, receipt_bucket=bucket if receipt else "")

    overrides = customer_delivery.read(customer_delivery.path(request))
    with closing(queue.connection(request)) as db:
        previous = {(j,k):(d,t) for j,k,d,t in db.execute("SELECT job,kind,digest,scope FROM packets")}
    result, accounts = [], {}
    crm=getattr(request.app.state,"crm_store",None)
    customers=crm.list_customers() if crm else []
    customer_terms = {customer["id"]:str(customer.get("payment_terms") or "").strip()
                      for customer in customers if customer.get("id")}
    def uses_portal(record,kind,linked_id=""):
        cid=record.get("customer_id") or linked_id or account_candidate(record,customers)
        return bool(overrides.get(cid,{}).get(kind,customer_delivery.defaults(record.get("customer"))[kind]))

    supplier_needs = {}
    if request.state.auth_role in {"office","office_admin"} and (not focus or focus[1]=="estimate"):
        supplier_needs = {r["id"]:r["needs"] for r in pricing_flags.queue(request)["items"]}

    pending = {(ident,kind) for ident,kinds in work.items() for kind in kinds}
    if not saved:
        for (ident,kind),docs in links.items():
            if kind in work.get(ident,()) or not docs:
                continue
            packet=read_packet(packet_path(request,ident,kind))
            if any(d["number"]==packet.get("number") and (kind,d["number"]) not in sent for d in docs):
                work[ident]=set(work.get(ident,()))|{kind}
    if saved:
        work = {ident:set(kinds) for ident,kinds in work.items()}
        for ident,kind in links:
            work.setdefault(ident,set()).add(kind)
        folder = Path(request.app.state.data_dir)/"moses_pds"/"billing_board"
        paths = [packet_path(request,*focus)] if focus else folder.glob("*.json")
        for path in paths:
            packet = read_packet(path)
            ident = packet.get("editor",{}).get("job_id")
            if ident not in jobs or packet.get("number"):
                continue
            for kind in ("invoice","estimate"):
                if path == packet_path(request,ident,kind):
                    work.setdefault(ident,set()).add(kind)

    for ident,kinds in work.items():
        if focus and focus[0]!=ident:
            continue
        job = jobs[ident]
        cid = account_candidate(job,customers)
        if cid not in accounts:
            accounts[cid] = qb_link(request,{**job,"customer_id":cid})
        billing_id = cid if job.get("customer_id") or accounts[cid] else ""
        for kind in kinds:
            if focus and focus[1]!=kind:
                continue
            archive_only=(ident,kind) not in pending
            key = source_key(job,kind)
            path = packet_path(request,ident,kind)
            packet = current_packet(job,kind,path)
            changed = packet.get("updated_at") or packet.get("reviewed")
            if packet and not changed:
                changed = datetime.fromtimestamp(path.stat().st_mtime,timezone.utc).isoformat()
            docs = links[ident,kind]
            unsent = [d for d in docs if (kind,d["number"]) not in sent]
            plan = {}
            if kind=="estimate":
                path=pds_estimate_progress.plan_path(request,ident)
                scopes=read_packet(path) if path else {}
                plan=pds_estimate_progress.progress(request,ident,plan=scopes)
                optional={plan["issued"].get(slot["id"]) for slot in scopes.get("rows",[]) if not slot.get("included",True)}
                unsent=[d for d in unsent if d["number"] not in optional]
            multi = bool(plan.get("tracked") and plan["sent"]<plan["required"])
            needs = [n for n in supplier_needs.get(ident,[]) if n["status"] not in ("quote_received","ready_for_estimate")] if kind=="estimate" else []

            supplier_holds = ["Supplier pricing · "+n["assembly"]+" · "+n["status"].replace("_"," ") for n in needs]
            if docs and not unsent and not multi:
                continue
            prior = previous.get((ident,kind))
            prior_scope = prior[1] if prior and prior[0]==queue.source(job,kind)[2] else ""
            forms = form_sources(job,kind)
            form_dates = sorted({d for f in forms if (d := service_day(f))}, reverse=True)
            has_notes = any(has_scope(str(f.get(k) or "").strip()) for f in forms for k in
                            (("tech_notes","technician_notes","work_performed") if kind=="invoice" else
                             ("recommendations","additional_recommendations","parts_required","tech_notes")))
            if kind=="estimate" and has_scope(str(job.get("recommendations") or "").strip()): has_notes=True
            estimate_sources = {e["number"]:signature(e) for e in links[ident,"estimate"]} if kind=="invoice" else {}
            choices = {}
            if estimate_sources:
                if approvals is None:
                    approvals = read_approval_items(request)
                choices = invoice_estimates(job, links[ident,"estimate"], approvals)
            source_docs = unsent + ([None] if not unsent or multi and plan["saved"] < plan["required"] else [])
            for doc in source_docs:
                if not saved and archive_only and (not doc or doc["number"]!=packet.get("number")):
                    continue
                if saved and not doc and (not packet or packet.get("number")):
                    continue
                if archive_only and doc and kind=="estimate" and doc["number"]==job.get("sent_quote_number"):
                    continue
                handoff = upload_fields(doc) if doc else {}
                delivery_record = doc if doc and (doc.get("customer_id") or doc.get("customer")) else job
                same_customer = not doc or not doc.get("customer") or str(doc["customer"]).strip().casefold()==str(job.get("customer","")).strip().casefold()
                upload=uses_portal(delivery_record,kind,cid if same_customer else "")
                uploaded = bool(handoff.get("upload_receipt"))
                if uploaded and not saved:
                    continue
                editor = doc or packet.get("editor",{})
                issues = [] if doc else list(packet.get("issues",[]))
                current_source = True
                if doc and packet and packet.get("number")==doc["number"]:
                    issues=list(packet.get("issues",[]))
                if packet and packet.get("source")!=key and (not doc or packet.get("number")==doc["number"]):
                    current_source = False
                    issues.append("Field notes or job details changed. Review the current paperwork.")
                if kind=="invoice" and deposits[ident] and not doc and not editor.get("source_estimate_number"):
                    current_source = False
                    issues.append("Apply the materials deposit in the invoice editor · "+", ".join(deposits[ident]))
                if doc or packet:
                    issues.extend(supplier_holds)
                    issues.extend(blockers(editor))
                source_number = editor.get("source_estimate_number")
                if not doc and kind=="invoice" and source_number and source_number not in choices:
                    current_source = False
                    issues.append("The source estimate is no longer available for this job. Review the invoice source.")
                elif not doc and packet.get("quoted_version") and packet["quoted_version"]!=estimate_sources.get(source_number):
                    current_source = False
                    issues.append("The source estimate changed. Verify the remaining lines and prices.")
                if multi and not doc: issues.append("Choose the next estimate scope in the job editor.")
                if not doc and not packet and not has_notes: issues.append("Enter field notes or prepare manually.")
                details = {}
                if not doc:
                    details["terms_version"]=signature([cid,customer_terms.get(cid,"")])
                    details["tax_version"]=signature(job.get("tax_rate"))
                if (kind=="invoice" and doc) or (packet and not doc):
                    summary = pds_invoice_card.summary(editor,job.get("address"))
                    details[kind+"_summary"] = summary
                    if not doc:
                        try:
                            documents.DocCreate.model_validate(editor)
                        except ValueError:
                            issues.append(f"Check {kind} fields in the editor before delivery.")
                        if summary["tax_rate"] is None:
                            issues.append("Select the jobsite sales tax rate.")
                        elif summary["amount"] is None:
                            issues.append("Review line items, quantities and prices.")
                        if packet.get("terms_version") and packet["terms_version"]!=details["terms_version"]:
                            current_source = False
                            issues.append(f"Customer payment terms changed. Check the {kind} terms.")
                        if packet.get("tax_version") and packet["tax_version"]!=details["tax_version"]:
                            current_source = False
                            issues.append(f"Jobsite sales tax changed. Check the {kind} rate.")
                number = doc["number"] if doc else ""
                phase = "Saved document" if doc else "Needs field notes" if not has_notes and not packet else "Needs review" if issues else "Draft ready" if packet else "To prepare"
                deferred=bool(packet.get("deferred") and not doc)
                if deferred: phase="Set aside"
                if uploaded: phase=handoff["receipt_bucket"]
                rev = signature([estimate_sources,key,number,doc,packet,accounts[cid],bool(upload),multi,needs,job.get("quote_assigned_to"),job.get("invoice_assigned_to")])
                if kind=="invoice" and not doc:
                    # Keep/blank applies only to the exact estimates reviewed. New or
                    # revised quotes must be offered before a batch can issue a PDF.
                    choice_version = signature({n: [estimate_sources[n], approved] for n, approved in choices.items()})
                    pending_choice = bool(packet and choices and not source_number and
                                          packet.get("independent_version") != choice_version)
                    if pending_choice and not deferred:
                        phase = "Needs review"
                    if choices and (not packet or pending_choice) and request.state.auth_role in OFFICE_ROLES:
                        details["estimate_previews"] = invoice_estimate_previews(links[ident,"estimate"], choices)
                    details.update(estimate_pending=pending_choice, estimate_version=choice_version,
                                   approved_estimates=[n for n, approved in choices.items() if approved])
                    details["verify_lines"]=bool(packet and not pending_choice and not deferred and not upload and not archive_only
                                                and not blockers(editor) and pds_invoice_card.can_verify_lines(issues,editor))
                if not doc:
                    rev=signature([rev,details["terms_version"],details["tax_version"],issues,
                                   details.get("estimate_version"),deposits[ident] if kind=="invoice" else []])
                board_document=bool(doc and (not archive_only or packet.get("number")==number))
                delivery_lane=("Ready to upload" if upload else "Ready to email") if board_document and not uploaded and not issues else ""
                resolved = not details.get("estimate_pending")
                quick_edit=bool(packet and not doc and not deferred and not multi and resolved and current_source)
                result.append(dict(delivery_lane=delivery_lane,can_stage=bool(packet and not doc and not deferred and not issues and resolved),
                    quick_edit=quick_edit,
                    job_id=ident,job_number=job.get("job_number"),customer=job.get("customer"),kind=kind,number=number,
                    address=job.get("address") or job.get("service_address") or job.get("jobsite_address") or "",
                    **handoff, **details, form_dates=form_dates, archive_only=archive_only, source_estimate_number=editor.get("source_estimate_number",""), customer_po=editor.get("po_number") or job.get("po_number") or "",
                    created_by_id=editor.get("created_by_id","") if doc else packet.get("created_by_id",""),
                    created_by=packet.get("created_by","") if not doc else "",prepared_by=editor.get("completed_by",""),
                    updated_by=packet.get("updated_by","") if not doc else "",
                    updated_at=editor.get("updated_at") if doc else changed,
                    billing_id=billing_id,deferred=deferred,paperwork_changed=bool(doc and packet.get("number")==number and packet.get("source")!=key),
                    source=key,revision=rev,packet_version=signature(packet),bucket=phase,draft=bool(packet),scope=editor.get("work",""),parts=material_summary(editor),followups=editor.get("followups",[]),
                    supplier_holds=supplier_holds,issues=list(dict.fromkeys(issues)),qb=bool(accounts[cid]),upload=bool(upload),multi=bool(multi),
                    email_ready=bool((doc or packet) and resolved and not issues and accounts[cid] and not upload and not uploaded and not deferred and not archive_only),
                    previous_scope=prior_scope,estimate_choices=list(choices)))
    if saved and not (focus and focus[0]):
        # Standalone native documents have no calendar queue. Open them in the normal document editor.
        represented={(row["kind"],row["number"]) for row in result if row["number"]}
        linked_numbers={(kind,d["number"]) for (_,kind),docs in links.items() for d in docs}
        deposit_numbers={number for numbers in deposits.values() for number in numbers}
        for doc in request.app.state.documents_store.list_indexed_documents():
            kind,number=doc.get("type"),doc.get("number")
            event = sent.get((kind,number))
            if event and (doc.get("platform") or "pds") == "pds" and (kind,number) not in represented:
                result.append(dict(kind=kind,number=number,job_id=doc.get("job_id") or "",job_number=doc.get("job_number") or "",
                    customer=doc.get("customer",""),address=doc.get("service_address",""),scope=doc.get("work",""),
                    created_by_id=doc.get("created_by_id",""),prepared_by=doc.get("completed_by",""),
                    sent_at=event.get("completed_at"),sent_via="Moses Center" if event.get("source")=="moses_center" else "Document email",
                    bucket="Emailed",archive_only=True,email_ready=False,issues=[],parts=[],draft=False))
                represented.add((kind,number))
                continue
            if ((doc.get("platform") or "pds")!="pds" or kind not in ("estimate","invoice") or not number
                    or (kind,number) in sent or (kind,number) in represented or (kind,number) in linked_numbers
                    or (kind=="invoice" and number in deposit_numbers)):
                continue
            handoff=upload_fields(doc)
            if kind=="invoice":
                handoff["invoice_summary"]=pds_invoice_card.summary(doc)
            result.append(dict(**handoff,kind=kind,number=number,job_id="",job_number=doc.get("job_number",""),
                customer=doc.get("customer",""),address=doc.get("service_address",""),
                customer_po=doc.get("po_number",""),created_by_id=doc.get("created_by_id",""),prepared_by=doc.get("completed_by",""),updated_at=doc.get("updated_at"),
                upload=uses_portal(doc,kind),archive_only=True,bucket=handoff["receipt_bucket"] or "Saved document",scope=doc.get("work",""),parts=material_summary(doc),
                issues=[],draft=False,email_ready=False,qb=False))
    # Apply to linked and standalone documents, including unconfirmed repeat attempts.
    for row in result:
        if (row["kind"], row["number"]) in holds:
            row.update(delivery_hold=True, delivery_lane="Check delivery", email_ready=False,
                       bucket="Check delivery", can_stage=False)
            row["issues"].insert(0, "Email outcome unconfirmed. Check delivery history in Resend before retrying.")
    return sorted(result,key=lambda r:(r["kind"],r["customer"] or "",r["job_number"] or "",r["number"]))


def other_drafts(request):
    """Read separately saved office drafts and estimate scopes through their existing permissions."""
    from app.routers import moses_drafts
    from app.services import moses_pds_document_drafts_613 as office
    guard(request)
    jobs=queue.job_index(request)
    from app.services.pds_estimate_editor_drafts import board_rows
    out=board_rows(request,jobs)
    def add(kind,origin,row):
        job=jobs.get(row["job_id"],{})
        out.append(dict(kind=kind,origin=origin,id=row["id"],job_id=row["job_id"],
            customer=row.get("customer") or job.get("customer",""),job_number=row.get("job_number") or job.get("job_number",""),
            address=job.get("address") or row.get("address",""),customer_po=job.get("po_number",""),
            title=row.get("scope_title") or row.get("summary") or "",updated_at=row.get("updated_at"),
            created_by=row.get("created_by",""),created_by_id=row.get("created_by_id","")))
    if request.state.auth_role=="office_admin":
        for row in office.list_drafts(request)["items"]:
            add(row["document_type"],"office",row)
    for row in moses_drafts.list_drafts(request)["items"]:
        if row.get("state") not in ("declined","cancelled") and not row.get("linked_estimate_number"):
            add("estimate","scope",row)
    for path in (Path(request.app.state.data_dir)/"estimate_tabs").glob("*.json"):
        ident=path.stem
        if ident not in jobs:continue
        plan=read_packet(path)
        issued=pds_estimate_progress.progress(request,ident,plan=plan)["issued"]
        open_slots=[slot for slot in plan.get("rows",[]) if slot.get("included",True) and not slot.get("moses_review")
                    and slot["id"] not in issued and (slot.get("editor") or str(slot.get("text") or "").strip())]
        for slot in open_slots:
            add("estimate","plan",dict(id=slot["id"],job_id=ident,created_by_id=slot.get("saved_by_id") or plan.get("created_by_id",""),
                                       summary=(slot.get("editor") or {}).get("work") or slot.get("text") or "Estimate scope"))
    return out


def locate(request, kind, job_id, number, revision, *, saved=False):
    row=next((r for r in rows(request,saved=saved,focus=(job_id,kind)) if (r["job_id"],r["kind"],r["number"])==(job_id,kind,number)),None)
    if not row or row.get("revision")!=revision:
        raise HTTPException(409,"The draft, job or QuickBooks link changed. Refresh the board.")
    return row


def line(code, description, qty, rate, kind, taxable=False, **fields):
    return dict(code=code,description=description,qty=qty,rate=rate,kind=kind,taxable=taxable,**fields)


def build(request, job, kind, *, field_checks=None):
    guard(request)
    forms=form_sources(job,kind)
    pricing=request.app.state.pricing_store.load()
    data={**job,"completion_forms":forms,"recommendation_forms":[],"doc_type":kind,"notes":"","work":""}
    wording=documents.auto_description({**data,"job_id":job["id"]},request,None)
    work=wording.get("description","")
    issues, items=list(wording.get("office_review") or []), []
    if field_checks is not None:
        field_checks.extend(issues)
    from app.services import pds_consumables as supplies
    allowance=supplies.for_forms(forms,kind=="invoice")
    followups=[]
    if kind=="invoice":
        facts=brief.prepare(request,job)
        issues.extend(facts["warnings"])
        trip_dates = re.findall(r"(?m)^Trip [0-9]+ · (\d{4}-\d{2}-\d{2})", work)
        label_trips = len(trip_dates)>1 and trip_dates == [v["date"] for v in facts["labor"]]
        for index, v in enumerate(facts["labor"], 1):
            code="CREW" if v["crew"] else "LABOR"
            label = ("Crew" if v["crew"] else "Single tech")+" labor · "
            if label_trips:
                label += f"Trip {index} · "
            items.append(line(code,label+v["date"],v["hours"],
                              pricing.get("crew_labor" if v["crew"] else "labor"),"labor"))
        trips=1 if facts["labor"] else 0
        if trips:
            for code,label,key in (("TRIP","Trip Charge","trip"),("FUEL","Fuel Surcharge","fuel")):
                items.append(line(code,label,trips,pricing.get(key),key))
        for part in facts["parts"]:
            items.append(line(part["Item"],part["Description"] or part["Item"],part["quantity"],part["Price"],"part",True,catalog_part_id=part["id"]))
            if not all(r["source"]=="Van stock" for r in facts["part_reports"][part["id"]]):
                issues.append("Confirm reported part and quantity · "+part["Item"])
        for form in forms:
            for clause in re.split(r"[.;!?\n]",str(form.get("tech_notes") or "")):
                future = re.search(r"\b(?:we recommend|recommend replacing|needs? (?:a new|new|replacement)|requires? (?:new|replacement)|have HVAC (?:check|look))\b",clause,re.I)
                if future and not re.search(r"\b(?:no longer|does not|doesn't|did not|didn't|never|not needed)\b",clause,re.I):
                    followups.append(clause.strip()[:240])
                mention=re.search(r"\b(?:installed|used|fitted|supplied)\s+(.+)",clause,re.I)
                if not mention or pds_field_parts.NEGATIVE.search(clause) or pds_field_parts.FUTURE.search(clause):
                    continue
                if not re.search(r"\b(?:closers?|pivots?|hinges?|sensors?|locks?|strikes?|rollers?|controllers?|operators?|exit devices?|push buttons?)\b",mention[1],re.I):
                    continue
                explicit=str(form.get("parts_used") or "")
                if any(p["Item"].casefold() in clause.casefold() for p in facts["parts"]):
                    continue
                if not explicit or not has_scope(explicit) or not all(word in explicit.casefold() for word in mention[1].strip().casefold().split()):
                    issues.append("Review material mentioned in field notes · "+clause.strip()[:240])
        if not facts["labor"]:issues.append("Confirm labor or enter the agreed invoice price.")
    else:
        catalog=[r for r in brief.pds_technical_library._catalog(request).values() if r.get("part_number") and r.get("id") and not r.get("catalog_archived") and r.get("item_type")!="service"]
        material={}
        for form in forms:
            for raw in re.split(r"[;\n]",str(form.get("parts_required") or "")):
                if not has_scope(raw.strip()) or field_tool(raw):continue
                if supplies.classify(raw,False):continue
                match, found=pds_field_parts.options_for(raw,catalog,{})
                if len(found)==1 and match in ("model","selected") and found[0].get("item_type")!="service" and (
                        match=="selected" or raw.strip().casefold()==found[0]["part_number"].casefold()
                        or bool(re.search(r"[a-z]",found[0]["part_number"],re.I))):
                    part=found[0]
                    qty=pds_field_parts.quantity(raw)
                    if part["id"] in material and material[part["id"]]["qty"]!=qty:
                        issues.append("Verify conflicting reported quantities · "+part["part_number"])
                        material[part["id"]]["qty"]=None
                        continue
                    material[part["id"]]=line(part["part_number"],part.get("description") or part["part_number"],
                        qty,part.get("price"),"part",True,catalog_part_id=part["id"])
                issues.append("Confirm recommended material · "+raw.strip())
        if paired_threshold_scope(forms):
            issues.append("Verify the front and rear threshold profiles, dimensions and supplier availability.")
        items.extend(material.values())
        for form in forms:
            recommendation=" ".join(str(form.get(k) or "") for k in ("recommendations","additional_recommendations"))
            if has_scope(str(form.get("parts_required") or "")):
                continue
            for clause in re.split(r"[.;!?\n]",recommendation):
                if re.search(r"\b(?:replace|furnish|supply|install)\b.{0,55}\b(?:closers?|pivots?|hinges?|locks?|sensors?|strikes?|rollers?|controllers?|exit devices?|push buttons?)\b",clause,re.I):
                    if not pricing_flags.NEGATIVE.search(clause):
                        issues.append("Confirm proposed material · "+clause.strip()[:240])
        for entry in pricing_flags.for_jobs(request,[job])["items"]:
            if entry["id"]==job["id"]:
                issues.extend("Supplier pricing · "+n["assembly"]+" · "+n["status"].replace("_"," ") for n in entry["needs"] if n["status"] not in ("quote_received","ready_for_estimate"))
        from app.services.pds_field_narrative import proposed_labor
        plan, stated = proposed_labor(forms)
        if plan:
            hours, crew = plan['hours'], plan['crew']
            items.extend([line("CREW" if crew else "LABOR","Crew labor" if crew else "Single tech labor",
                               hours,pricing.get("crew_labor" if crew else "labor"),"labor"),
                          line("TRIP","Trip Charge",1,pricing.get("trip"),"trip"),
                          line("FUEL","Fuel Surcharge",1,pricing.get("fuel"),"fuel")])
        else:
            issues.append("Confirm proposed labor and pricing"+(" · "+stated[:400] if stated else "."))
    if allowance and not any(supplies.CODE.fullmatch(str(i.get('code','')).strip()) for i in items):
        if not allowance['large']:
            items.append(line("MISC","Miscellaneous parts",1,allowance['rate'],"part",True))
        issues.append(allowance['reason']+' · '+', '.join(allowance['evidence'])[:200])
    if not work:issues.append("Enter the customer description.")
    for item in items:
        if item["kind"]=="part" and not item.get("rate"):
            issues.append("Confirm selling price · "+item["code"])
    taxable=any(i.get("taxable") for i in items)
    tax=job.get("tax_rate")
    if tax is None and not taxable:tax=pricing.get("tax")
    user=request.state.auth_user
    from app.services.pds_document_terms import for_customer
    editor=dict(work=work,items=items,tax_rate=tax,terms=for_customer(request,job,pricing=pricing),customer=job.get("customer") or "",
                customer_id=job.get("customer_id") or "",job_number=job.get("job_number") or "",job_id=job["id"],
                po_number=job.get("po_number") or "",address=job.get("billing_address") or job.get("address") or "",
                service_address=job.get("address") or "",completed_by=user.get("name") or user.get("username") or "",
                date=office_today().isoformat(),type=kind)
    if followups:
        editor["followups"]=list(dict.fromkeys(followups))
    return editor,list(dict.fromkeys(issues))


def current_packet(job,kind,path):
    packet=read_packet(path)
    # Old unnumbered blank drafts can recover proven work without overwriting a person's wording.
    if (kind=="invoice" and packet and not packet.get("number") and not packet.get("edited")
            and not packet.get("reviewed") and not packet["editor"].get("work")
            and packet.get("source")==source_key(job,kind)
            and "Select another form or enter the completed work." in packet.get("issues",[])):
        checks=[]
        work,_=invoice_description({**job,"completion_forms":form_sources(job,kind),"notes":"","work":""},office_review=checks)
        if work:
            packet["editor"]["work"]=work
            packet["issues"]=list(dict.fromkeys([*packet.get("issues",[]),*checks]))
            packet["issues"]=[i for i in packet["issues"] if i not in
                              ("Select another form or enter the completed work.","Enter the customer description.")]
    if (kind=="estimate" and packet and not packet.get("number") and not packet.get("edited")
            and not packet.get("reviewed") and packet.get("source")==source_key(job,kind)):
        forms=form_sources(job,kind)
        old=packet["editor"].get("work") or ""
        if old.startswith("Proposal Includes - ") and "Materials requested:" in old and paired_threshold_scope(forms):
            packet["editor"]["work"]=documents.generate_description_from_data({"doc_type":"estimate","completion_forms":forms})
            issues=[item for item in packet.get("issues",[]) if not (
                item.startswith("Confirm recommended material · ") and field_tool(item.partition(" · ")[2]))]
            packet["issues"]=list(dict.fromkeys([*issues,"Verify the front and rear threshold profiles, dimensions and supplier availability."]))
    return packet


def actor(request):
    user=request.state.auth_user
    return user.get("name") or user.get("username") or user.get("id","")


def change_draft(request,kind,job_id,revision,action):
    guard(request,True)
    path=packet_path(request,job_id,kind)
    row=locate(request,kind,job_id,"",revision,saved=True)
    job=queue.job_index(request)[job_id]
    wording=""
    if action=="refresh":
        args={**job,"job_id":job_id,"doc_type":kind,"completion_forms":form_sources(job,kind),"recommendation_forms":[]}
        result=documents.auto_description({**args,"notes":"","work":""},request,None)
        wording=result.get("description","")
        if not wording:
            raise HTTPException(422,"The selected paperwork needs a written scope.")
    with file_transaction(path):
        row=locate(request,kind,job_id,"",revision,saved=True)
        packet=current_packet(job,kind,path)
        if not packet or packet.get("number"):
            raise HTTPException(409,"Choose an unnumbered draft.")
        if action=="remove":
            if not packet.get("deferred"):
                raise HTTPException(409,"Set aside this draft before removing it.")
            archive=path.parent/"removed"
            archive.mkdir(exist_ok=True)
            os.replace(path,archive/(path.stem+"-"+uuid.uuid4().hex+".json"))
            return {"removed": True}
        if action=="refresh":
            previous=packet["editor"].get("work","")
            deposit=re.search(r"(?m)^Remaining work for estimate RE\d+ \(materials deposit JS\d+\)$",previous)
            if deposit and packet["editor"].get("source_estimate_number"):
                heading,_,rest=wording.partition("\n\n")
                wording="\n\n".join([heading,deposit[0],rest])
            packet["editor"]["work"]=wording
            packet.pop("reviewed",None)
            packet.pop("reviewed_by",None)
            packet["issues"]=list(dict.fromkeys([*packet.get("issues",[]),*result.get("office_review",[])]))
            packet["issues"]=[v for v in packet.get("issues",[]) if v not in
                              ("Select another form or enter the completed work.","Enter the customer description.")]
        else:
            packet["deferred"]=action=="defer"
        packet.update(updated_at=mail._now(),updated_by=actor(request))
        atomic_write_text(path,json.dumps(packet))
    return {"saved": True}


def prepare(request,kind,job_id,revision,estimate_number="", *, personal=False, use_field_notes=False, use_quoted_work=False):
    guard(request, True)
    path=packet_path(request,job_id,kind)
    row=locate(request,kind,job_id,"",revision,saved=path.is_file())
    if row["multi"]: raise HTTPException(409,"Open the separate estimates in the job editor.")
    job=queue.job_index(request)[job_id]
    if row["deferred"]:raise HTTPException(409,"Resume the draft before opening it.")
    current=current_packet(job,kind,path)
    if estimate_number and (kind!="invoice" or estimate_number not in row.get("estimate_choices",[])):
        raise HTTPException(409,"Choose a saved estimate linked to this job.")
    if use_quoted_work and (not estimate_number or current or use_field_notes):
        raise HTTPException(409,"Choose an estimate for a new invoice before using its wording.")
    if use_field_notes and (kind!="invoice" or estimate_number or not row.get("estimate_choices") or current):
        raise HTTPException(409,"Review the invoice source before using field paperwork.")
    if current:
        if estimate_number and current["editor"].get("source_estimate_number")!=estimate_number:
            raise HTTPException(409,"An invoice draft already exists. Open it to review its source.")
        return {**current,"version":signature(current)}
    field_checks=[]
    editor,issues=build(request,{**job,"customer_id":row["billing_id"]},kind,field_checks=field_checks)
    with file_transaction(path):
        other=current_packet(job,kind,path)
        if other:
            if use_field_notes:
                raise HTTPException(409,"An invoice draft was already prepared. Check its source.")
            if estimate_number and other["editor"].get("source_estimate_number")!=estimate_number:
                raise HTTPException(409,"Another invoice draft was prepared. Open it to review.")
            return {**other,"version":signature(other)}
        quoted_version=""
        if estimate_number:
            store=request.app.state.documents_store
            with file_transaction(store.index_path):
                locate(request,kind,job_id,"",revision)
                estimate=store.get_document(estimate_number+".pdf") or {}
                if not _linked_job(estimate,[job]) or estimate.get("type")!="estimate":
                    raise HTTPException(409,"The source estimate changed. Refresh the board.")
                quoted_version=signature(estimate)
                remaining=documents.remaining_lines(request,estimate_number,None)
                if not remaining["items"]:
                    raise HTTPException(409,"No remaining estimate lines are available.")
                if use_quoted_work:
                    if any("confirm completion" in note.casefold() for note in field_checks):
                        raise HTTPException(409,"Field paperwork reports unfinished work. Use the reported work and review it before billing.")
                    # A deposit covers only selected lines. Its remaining work must come from the reports.
                    if remaining.get("quoted_work"):
                        editor["work"]=remaining["quoted_work"]
                    elif not remaining.get("deposit_number"):
                        raise HTTPException(409,"Moses could not confirm the proposed scope. Use the reported work or enter the description for review.")
                editor.update(items=remaining["items"],source_estimate_number=estimate_number)
                for field in ("tax_rate","tax_exemption","ship_to","po_number"):
                    if estimate.get(field) not in (None,""):
                        editor[field]=estimate[field]
                if str(estimate.get("terms") or "").strip() and not remaining["deposit_number"]:
                    editor["terms"]=estimate["terms"]
                if remaining["deposit_number"] and editor.get("work"):
                    heading, _, narrative = editor["work"].partition("\n\n")
                    detail = f"Remaining work for estimate {estimate_number} (materials deposit {remaining['deposit_number']})"
                    editor["work"]="\n\n".join(filter(None,(heading,detail,narrative)))
                # A source estimate provides pricing, not evidence of a completed visit.
                # Never drop reported contradictions when substituting its agreed lines.
                issues=list(dict.fromkeys([*blockers(editor), *field_checks]))
        if source_key(queue.job_index(request)[job_id],kind)!=row["source"]:
            raise HTTPException(409,"Job changed while preparing the draft.")
        packet=dict(editor=editor,issues=issues,source=row["source"],save_key=uuid.uuid4().hex,created_by=actor(request),created_by_id=request.state.auth_user.get("id",""))
        if quoted_version:packet["quoted_version"]=quoted_version
        packet["tax_version"]=row["tax_version"]
        if not quoted_version:packet["terms_version"]=row["terms_version"]
        if use_field_notes:
            # This decision applies only to the exact quotes offered in the confirmation.
            packet["independent_version"]=row["estimate_version"]
        packet.update(updated_at=mail._now(),updated_by=actor(request))
        atomic_write_text(path,json.dumps(packet))
    return {**packet,"version":signature(packet)}


QUICK_FIELDS = ("work", "items", "terms", "tax_rate")


def quick_context(row, packet):
    if not row.get("quick_edit") or packet.get("number") or signature(packet)!=row["packet_version"]:
        raise HTTPException(409, "Open the current draft to review the job and its source.")
    # A completed field clears its own validation error. Evidence from the field
    # requires a separate, explicit decision for each note.
    checks=[note for note in dict.fromkeys(packet.get("issues",[]))
            if not note.startswith("Supplier pricing") and note not in blockers(packet["editor"])]
    return checks


def quick_editor(request,kind,job_id,revision):
    """Read only an existing working copy. Never create a draft by opening a card."""
    guard(request, True)
    row=locate(request,kind,job_id,"",revision,saved=True)
    packet=current_packet(queue.job_index(request)[job_id],kind,packet_path(request,job_id,kind))
    checks=quick_context(row,packet)
    # Progress helps the same reviewer resume. It never clears a hold, and
    # does not transfer to a different employee or an altered working copy.
    progress=packet.pop("quick_progress",{})
    checked=progress.get("notes",[])
    if (not checked or len(checked)>=len(checks)
            or checked!=[note for note in checks if note in checked]
            or progress.get("user")!=request.state.auth_user["id"]
            or progress.get("draft")!=signature(packet)):
        checked=[]
    pricing=request.app.state.pricing_store.load()
    return dict(editor={k:packet["editor"].get(k) for k in QUICK_FIELDS},acknowledged=checked,
                exemption=packet["editor"].get("tax_exemption",""),checks=checks,
                terms=pricing.get("billing_terms") or [],
                rates={k:pricing.get(k) for k in ("labor","crew_labor","trip","fuel")})


def validate_quick_edit(request, row, packet, editor, checked):
    checks=quick_context(row,packet)
    if checked != [note for note in checks if note in checked]:
        raise HTTPException(409,"Review each current note before confirming this draft.")
    if set(editor)!=set(QUICK_FIELDS) or not all(isinstance(editor[k],str) for k in ("work","terms")):
        raise HTTPException(422,"Edit only the scope, charges, terms and tax on this card.")
    for item in editor["items"]:
        qty,rate=map(pds_invoice_card.numeric,(item.get("qty"),item.get("rate")))
        if (not qty or rate is None or qty*rate>100000000 or
                not isinstance(item.get("taxable",True),bool) or
                any(not isinstance(item.get(k,""),str) for k in ("code","description","kind","catalog_part_id"))):
            raise HTTPException(422,"Review each line's description, quantity, price and tax selection.")
    merged={**packet["editor"],**editor}
    if blockers(merged) or pds_invoice_card.summary(merged)["amount"] is None:
        raise HTTPException(422,"Complete the scope, terms, charges and tax rate before saving.")
    try:
        documents.DocCreate.model_validate(merged)
    except ValueError as exc:
        raise HTTPException(422,"Review the document fields in the full editor.") from exc
    source=merged.get("source_estimate_number")
    if source:
        from app.services.pds_materials_deposit import material
        balance=documents.remaining_lines(request,source,None)
        if balance["deposit_number"] and any(material(line) for line in editor["items"]):
            raise HTTPException(409,"A deposit already covers materials. Check the remaining charges in the invoice editor.")
    return checks==checked and not row["supplier_holds"]


def save(request,kind,job_id,revision,editor,review, *, personal=False,quick_checks=None):
    guard(request, True)
    path=packet_path(request,job_id,kind)
    items=editor.get("items",[])
    try:
        size=len(json.dumps(editor,allow_nan=False))
    except (TypeError,ValueError) as exc:
        raise HTTPException(422,"Draft fields must have valid text and numbers.") from exc
    if size>384000 or not isinstance(items,list) or len(items)>500 or any(not isinstance(item,dict) for item in items):
        raise HTTPException(422,"Draft exceeds the document size limit.")
    with file_transaction(path), file_transaction(request.app.state.documents_store.index_path):
        row=locate(request,kind,job_id,"",revision,saved=True)
        packet=current_packet(queue.job_index(request)[job_id],kind,path)
        if quick_checks is not None:
            review=validate_quick_edit(request,row,packet,editor,quick_checks)
            if review and quick_checks:
                packet["confirmed_lines"]=quick_checks
            if not review:
                # Validation errors fixed by this edit should not turn into
                # additional mandatory acknowledgments on the next visit.
                fixed=set(blockers(packet["editor"]))
                packet["issues"]=[note for note in packet.get("issues",[]) if note not in fixed]
        packet.pop("quick_progress",None)
        packet["edited"]=True
        if not packet.get("editor"):raise HTTPException(409,"Prepare this draft first.")
        if kind == "invoice" and "source_estimate_number" in editor:
            number = editor["source_estimate_number"]
            if number == "":
                packet["editor"].pop("source_estimate_number", None)
                packet.pop("quoted_version", None)
                packet["independent_version"] = row["estimate_version"]
                packet["terms_version"] = row["terms_version"]
            elif not isinstance(number, str) or number not in row["estimate_choices"]:
                raise HTTPException(409,"Choose a current estimate for this job and customer.")
            else:
                estimate = request.app.state.documents_store.get_document(number + ".pdf") or {}
                if (estimate.get("type") != "estimate" or estimate.get("number") != number or
                        not _linked_job(estimate, [queue.job_index(request)[job_id]])):
                    raise HTTPException(409,"The source estimate changed. Refresh the board.")
                if packet["editor"].get("source_estimate_number") != number or not packet.get("quoted_version"):
                    if not documents.remaining_lines(request, number, None)["items"]:
                        raise HTTPException(409, "No remaining estimate lines are available.")
                    packet["quoted_version"] = signature(estimate)
                    packet.pop("terms_version", None)
                packet["editor"]["source_estimate_number"] = number
                packet.pop("independent_version", None)
        allowed=("work","items","date","completed_by","terms","po_number","address","service_address","reference","tax_rate","tax_exemption","ship_to")
        packet["editor"].update({k:v for k,v in editor.items() if k in allowed})
        if review:
            if kind=="estimate" and any(issue.startswith("Supplier pricing") for issue in row["issues"]):
                remaining=next((r["needs"] for r in pricing_flags.queue(request)["items"] if r["id"]==job_id),[])
                if any(n["status"] not in ("quote_received","ready_for_estimate") for n in remaining):
                    raise HTTPException(409,"Record or resolve the supplier quote in Job Flow before marking pricing verified.")
            if blockers(packet["editor"]):raise HTTPException(422,"Complete the description, line items, tax and preparer before marking reviewed.")
            if packet.get("quoted_version"):
                estimate=request.app.state.documents_store.get_document(str(packet["editor"].get("source_estimate_number") or "")+".pdf") or {}
                if (not _linked_job(estimate,[queue.job_index(request)[job_id]]) or estimate.get("type")!="estimate"
                        or estimate.get("number") not in row["estimate_choices"]):
                    raise HTTPException(409,"Select a current estimate for this job.")
                packet["quoted_version"]=signature(estimate)
            if packet.get("terms_version"):packet["terms_version"]=row["terms_version"]
            if packet.get("tax_version"):packet["tax_version"]=row["tax_version"]
            packet.update(issues=[],source=row["source"],reviewed_by=request.state.auth_user["id"],reviewed=mail._now())
        packet.update(updated_at=mail._now(),updated_by=actor(request))
        if quick_checks and not review:
            packet["quick_progress"]=dict(user=request.state.auth_user["id"],notes=quick_checks,
                                          draft=signature(packet))
        atomic_write_text(path,json.dumps(packet))
        if quick_checks is not None:
            # Carry the revision of this exact save to the email review. An
            # intervening edit must never be silently substituted for this one.
            current=next((r for r in rows(request,saved=True,focus=(job_id,kind))
                          if not r["number"] and r["packet_version"]==signature(packet)),None)
            if current:
                return {"saved":True,"row":current}
    return {"saved":True}


def confirm_paperwork(request,kind,job_id,number,revision):
    guard(request,True)
    path=packet_path(request,job_id,kind)
    with file_transaction(path):
        row=locate(request,kind,job_id,number,revision)
        if not number or not row["paperwork_changed"]:
            raise HTTPException(409,"Refresh the saved document.")
        packet=read_packet(path)
        packet.update(source=row["source"],reviewed_by=request.state.auth_user["id"],reviewed=mail._now())
        atomic_write_text(path,json.dumps(packet))
    return {"saved":True}


def stage_delivery(request,kind,job_id,number,revision,*,verified_lines=False):
    guard(request,True)
    row=locate(request,kind,job_id,number,revision,saved=True)
    if row.get("estimate_pending"):
        raise HTTPException(409,"Open this invoice and choose a linked estimate or keep the current draft.")
    if verified_lines and (number or kind!="invoice" or not row.get("verify_lines")):
        raise HTTPException(409,"Review the current invoice before confirming the charges.")
    if not number and not row["can_stage"] and not verified_lines:
        raise HTTPException(409,"Resolve the draft review notes first.")
    if not number:
        path=packet_path(request,job_id,kind)
        with file_transaction(path),file_transaction(request.app.state.documents_store.index_path):
            row=locate(request,kind,job_id,"",revision,saved=True)
            packet=current_packet(queue.job_index(request)[job_id],kind,path)
            packet.pop("quick_progress",None)
            if verified_lines:
                if not row.get("verify_lines"):
                    raise HTTPException(409,"The invoice changed. Check the charges again.")
                packet.update(confirmed_lines=list(row["issues"]),issues=[],reviewed_by=request.state.auth_user["id"],
                              reviewed=mail._now())
            if row["billing_id"] and not packet["editor"].get("customer_id"):
                packet["editor"]["customer_id"]=row["billing_id"]
            data=documents.DocCreate(**packet["editor"],save_key=packet["save_key"])
            create=documents.create_estimate if kind=="estimate" else documents.create_invoice
            number=create(request,data,None)["doc"]["number"]
            packet["number"]=number
            atomic_write_text(path,json.dumps(packet))
    return dict(kind=kind,job_id=job_id,number=number,upload=row["upload"])


def email_review(request,kind,job_id,number,revision):
    guard(request,True)
    row=locate(request,kind,job_id,number,revision)
    if not row["email_ready"]:raise HTTPException(409,"Resolve the ticket’s review flags and QuickBooks link first.")
    number=stage_delivery(request,kind,job_id,number,revision)["number"]
    preview=mail.preview(request,kind,number)
    if preview.get("job_id")!=job_id or not preview["send_enabled"]:
        raise HTTPException(409,"Review the email recipient and delivery settings in the document.")
    if kind=="invoice":
        billing=preview.get("billing_review") or {}
        site=queue.job_index(request)[job_id].get("invoice_email")
        if not (site or billing.get("current")):
            return dict(needs_recipient=True, kind=kind, number=number, job_id=job_id)
    if not preview["to_recipients"]:
        return dict(needs_recipient=True, kind=kind, number=number, job_id=job_id)
    audience={"to":preview["to_recipients"],"cc":preview["cc_recipients"]}
    proposal=mail.propose(request,kind,number,audience)["proposal"]
    stored=next((r for r in mail._load(mail._file(request)) if r["id"]==proposal["id"] and r["state"]=="pending"),None)
    if not stored:
        raise HTTPException(409,"Reopen email review to check the current delivery.")
    snap=stored["snapshot"]
    return dict(id=stored["id"],job_id=job_id,number=number,kind=kind,to=snap["to_recipients"],cc=snap["cc_recipients"],
                fingerprint=stored["fingerprint"],subject=snap["subject"])


def send(request,kind,job_id,number,proposal_id,fingerprint):
    guard(request,True)
    row=next((r for r in rows(request) if (r["job_id"],r["kind"],r["number"])==(job_id,kind,number)),{})
    if not row.get("email_ready"):raise HTTPException(409,"Refresh the document and its delivery review.")
    proposal=next((p for p in mail._load(mail._file(request)) if p["id"]==proposal_id),{})
    snap=proposal.get("snapshot",{})
    if (proposal.get("state")!="pending" or proposal.get("resend_of") or proposal.get("fingerprint")!=fingerprint or
            (snap.get("job_id"),snap.get("kind"),snap.get("number"))!=(job_id,kind,number)):
        raise HTTPException(409,"This email review changed or was already processed.")
    preview=mail.preview(request,kind,number)
    if any(preview.get(key)!=snap.get(key) for key in ("to_recipients","cc_recipients")):
        raise HTTPException(409,"The saved recipients changed. Review this email again.")
    return mail.decide(request,proposal_id,True)



def chat_intent(message, role):
    """Open a review board only for a queue-level request. Individual jobs stay in the normal flow."""
    if role not in OFFICE_ROLES: return None
    text = " ".join(message.casefold().split())
    if re.search(r"\b(?:my|personal)\s+(?:(?:invoice|estimate|quote)\s+)?draft(?:s| board)?\b",text) and re.search(r"\b(?:open|show|where|find|see|review|pull up)\b",text):
        kind = "invoice" if "invoic" in text else "estimate"
        return {"workspace":"pds","answer":"My Draft Board shows work assigned to you and drafts you created.","read_only":True,"matches":[],
                "navigation":[{"target":"personal_draft_board","kind":kind,"label":"My Draft Board"}]}
    if re.search(r"\b(?:how|where|who)\b",text) and re.search(r"assign|rout|rotat",text) and re.search(r"estimate|invoice|quotes?",text):
        return {"workspace":"pds","answer":"In Business Hub, open Business Settings and Document assignments. An office admin can set the invoice owner, choose an estimate owner by door type, and select who alternates on remaining estimates.","read_only":True,"matches":[],"navigation":[]}
    kinds = []
    for kind,pattern in (("invoice",r"\binvoic(?:es?|ing)\b"),("estimate",r"\b(?:estimates?|quotes?)\b")):
        if re.search(pattern,text): kinds.append(kind)
    if not kinds and re.search(r"\b(?:billing draft board|billing drafts)\b",text):
        kinds=["invoice","estimate"]
    if not kinds or re.search(r"\b(?:\d{4}-\d+|(?:js|re)\d{3,}|purchase orders?)\b",text): return None
    collective = re.search(r"\b(?:draft board|action cent(?:er|re)|batch|bulk|all (?:of )?(?:my |our |those |the |these )?(?:pending |ready |open )?(?:estimates|invoices|quotes)|(?:estimates|invoices|quotes) (?:that are |are )?(?:waiting|pending|ready)|(?:five|six|ten|\d+) (?:estimates|invoices|quotes))\b",text)
    if not collective:
        collective=re.search(r"\b(?:my |the |our )?(?:(?:invoice|estimate|quote) drafts?|(?:unassigned|outstanding|pending|ready|waiting) (?:invoices|estimates|quotes)|(?:invoices|quotes|estimates) (?:to (?:do|review|prepare|send)|in (?:my |our |the )?(?:queue|bin|to.do list)))\b",text)
    if not collective or not re.search(r"\b(?:show|see|open|check|which|how many|prepare|draft|review|go through|send|put together|pull up|work on)\b",text): return None
    labels={"invoice":"Invoice drafts","estimate":"Estimate drafts"}
    answer="Open the board to review the current tickets. Prepare drafts fills in the selected jobs. You choose the recipients and documents before sending."
    if re.search(r"\b(?:pricing|supplier|hollow metal|glass|gate|grille?)\b",text):
        answer+=" Tickets waiting on supplier pricing stay in review."
    return {"workspace":"pds","answer":answer,"read_only":True,"matches":[],
            "navigation":[{"target":"billing_board","kind":k,"label":labels[k]} for k in kinds]}
