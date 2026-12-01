"""Keep dispatch history attributable when accounts are renamed or deactivated."""
import re


def editor_fields(request):
    user = getattr(getattr(request, "state", None), "auth_user", None)
    if not isinstance(user, dict):
        return {}
    name = str(user.get("name") or user.get("username") or "").strip()
    identity = str(user.get("id") or name).strip()
    return {"last_modified_by": identity, "last_modified_by_name": name} if identity else {}


def display_jobs(request, jobs):
    """Resolve pre-snapshot account IDs for this response, without editing job history."""
    fields = ("created_by", "last_modified_by")
    ids = {str(job.get(field) or "").strip().lower() for job in jobs for field in fields
           if not job.get(field + "_name")}
    ids = {value for value in ids if re.fullmatch(r"[a-f0-9]{32}|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", value)}
    if not ids:
        return jobs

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
    return result
