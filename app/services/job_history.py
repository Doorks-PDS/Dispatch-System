"""Keep dispatch history attributable when accounts are renamed or deactivated."""
import re

from app.services.pds_job_visibility import visible_jobs
from app.services.pds_roles import can_view_prices


def editor_fields(request):
    user = getattr(getattr(request, "state", None), "auth_user", None)
    if not isinstance(user, dict):
        return {}
    name = str(user.get("name") or user.get("username") or "").strip()
    identity = str(user.get("id") or name).strip()
    return {"last_modified_by": identity, "last_modified_by_name": name} if identity else {}


def display_jobs(request, jobs):
    """Resolve pre-snapshot account IDs for this response, without editing job history."""
    if getattr(request, "session", {}).get("active_platform") == "pds":
        from app.services.pds_visit_slot import primary_on_calendar
        from app.services.pds_quote_followup import pending_documents
        jobs = [{**{k:v for k,v in job.items() if k != "paperwork_visits"},
                 "pending_documents":pending_documents(job),
                 "calendar_visit_date":job.get("date") if primary_on_calendar(job) else ""} for job in jobs]
        from app.services.pds_shipment_tracking import attach_to_jobs
        attach_to_jobs(request, jobs)
        from app.services.pds_ticket_phones import fill_ticket_phones
        fill_ticket_phones(request, jobs)
    if not can_view_prices(request):
        # The personal schedule returns each technician's own instructions.
        def shared_view(record):
            return {k: v for k, v in record.items() if k not in {"crew_note", "technician_notes", "visit_note_history"}}
        jobs = [dict(shared_view(job), schedule_visits=[shared_view(v) for v in job["schedule_visits"]])
                if job.get("schedule_visits") else shared_view(job) for job in jobs]
    fields = ("created_by", "last_modified_by")
    ids = {str(job.get(field) or "").strip().lower() for job in jobs for field in fields
           if not job.get(field + "_name")}
    ids = {value for value in ids if re.fullmatch(r"[a-f0-9]{32}|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", value)}
    if not ids:
        return visible_jobs(request, jobs)

    names = {}
    users = getattr(request.app.state, "users_store", None)
    if users:
        for user in users.list_users():
            key = str(user.get("id") or "").lower()
            name = str(user.get("name") or user.get("username") or "").strip()
            if key in ids and name:
                names[key] = name
    unmatched = ids - names.keys()
    employees = getattr(request.app.state, "employees_store", None)
    if unmatched and employees:
        matches = {}
        for employee in employees.list():
            name = str(employee.get("name") or "").strip()
            for key in (employee.get("login_user_id"), employee.get("id")):
                key = str(key or "").lower()
                if key in unmatched and name:
                    matches.setdefault(key, set()).add(name)
        for key, candidates in matches.items():
            if len(candidates) == 1:
                names[key] = candidates.pop()

    result = []
    for job in jobs:
        row = dict(job)
        for field in fields:
            key = str(row.get(field) or "").strip().lower()
            if key in ids and not row.get(field + "_name"):
                row[field + "_name"] = names.get(key, "Name unavailable")
        result.append(row)
    return visible_jobs(request, result)
