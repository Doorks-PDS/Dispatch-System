"""Read-only, personal Data Center projection for a signed-in PDS field employee."""
from collections import Counter
from datetime import date

from fastapi import HTTPException

from app.routers.pds_scheduling import _current_employee_id, _identity, _people
from app.services.pds_document_activity import _when
from app.services.pds_roles import scope_text
from app.services.pds_visit_slot import primary_visit, scheduled_visits


def report(request, month):
    user, role = _identity(request)
    if role not in {"tech", "lead", "hybrid"}:
        raise HTTPException(403, "Field account required.")
    try:
        if date.fromisoformat(month + "-01").strftime("%Y-%m") != month:
            raise ValueError
    except ValueError:
        raise HTTPException(422, "Choose a calendar month.")
    employee = _current_employee_id(request, user)
    name = str(user.get("name") or "").strip().casefold()
    unique_name = name and sum(person["name"].strip().casefold() == name for person in _people(request)) == 1
    jobs = request.app.state.calendar_store.list_jobs()
    visits = sum(1 for visit in scheduled_visits(jobs, calendar_only=True)
                 if str(visit.get("date") or "").startswith(month + "-")
                 and employee in primary_visit(visit)["employee_ids"])
    counts = Counter()
    items = []
    def add(label, stamp, source):
        when = _when(stamp)
        if when and when.strftime("%Y-%m") == month:
            counts[label] += 1
            items.append({"kind": label, "date": when.date().isoformat(),
                          "job_number": scope_text(source.get("job_number") or source.get("work_order_number")),
                          "customer": scope_text(source.get("customer"))})

    from app.services.pds_tax_report import records
    documents = getattr(request.app.state, "documents_store", None)
    if documents:
        for doc in documents.list_documents():
            if (doc.get("created_by_id") == user["id"] and doc.get("platform") == "pds"
                    and doc.get("type") in {"estimate","invoice"}):
                add(doc["type"].title(), doc.get("created_at"), doc)
        for order in records(request, "pds_purchase_orders/records.json"):
            if order.get("created_by_id") == user["id"]:
                add("Purchase order", order.get("created_at"), order)
    for job in jobs:
        if job.get("created_by") == user["id"]:
            add("Job entered", job.get("created_at"), job)
        for group in ("completion_forms", "recommendation_forms"):
            for form in job.get(group) or []:
                if not isinstance(form, dict):
                    continue
                owner = form.get("technician_id") or form.get("employee_id")
                if owner:
                    mine = owner == employee
                else:
                    mine = unique_name and name == str(form.get("technician_name") or "").strip().casefold()
                if mine:
                    recommendation = group == "recommendation_forms" or form.get("form_kind") == "recommendation" or job.get("kind") == "sales_lead"
                    add("Recommendation form" if recommendation else "Completion form",
                        form.get("created_at") or form.get("form_date") or form.get("date"), job)
    return {"month": month, "visits": visits, "jobs": counts["Job entered"], "forms": counts["Completion form"] + counts["Recommendation form"],
            "documents": counts["Estimate"] + counts["Invoice"] + counts["Purchase order"],
            "items": sorted(items, key=lambda row: row["date"], reverse=True)}
