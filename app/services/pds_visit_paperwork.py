"""Assigned visit dates and the employee forms that satisfy them."""
from datetime import date, datetime

from app.services.pds_visit_slot import primary_visit, scheduled_visits
from app.services.pds_sick_leave import office_today


def form_kind(job):
    return "recommendation" if job.get("kind") == "sales_lead" else "completion"


def assigned_visits(job):
    """A visit's date and crew describe the work independently of later ticket status."""
    for visit in scheduled_visits([job], calendar_only=True):
        slot = primary_visit(visit)
        if not slot["employee_ids"]:
            continue
        try:
            if date.fromisoformat(slot["date"]).isoformat() != slot["date"]:
                continue
        except (TypeError, ValueError):
            continue
        yield dict(visit_id=visit["visit_id"], date=slot["date"], employee_ids=slot["employee_ids"],
                   form_kind=form_kind(job), time=slot["time"], order=slot["order"])


def retain_past_assignments(job, previous):
    current = {(v["visit_id"], v["date"], v["form_kind"], employee)
               for v in assigned_visits(job) for employee in v["employee_ids"]}
    history = job.get("paperwork_visits", [])
    today = office_today().isoformat()
    for visit in previous:
        key = (visit["visit_id"], visit["date"], visit["form_kind"])
        removed = [employee for employee in visit["employee_ids"] if (*key, employee) not in current]
        if removed and (visit["date"] < today or visit["date"] == today and visit["form_kind"] != form_kind(job)):
            saved = next((h for h in history if (h["visit_id"], h["date"], h["form_kind"]) == key), None)
            if saved:
                saved["employee_ids"] = list(dict.fromkeys([*saved["employee_ids"], *removed]))
            else:
                history.append({**visit, "employee_ids": removed})
            job["paperwork_visits"] = history


def required_kind(job, visit_id, day, ids):
    for old in job.get("paperwork_visits") or ():
        if old["visit_id"] == visit_id and old["date"] == day and ids.intersection(old["employee_ids"]):
            return old["form_kind"]
    return form_kind(job)


def has_form(job, day, kind, ids, names):
    for key in ("completion_forms", "recommendation_forms", "completionForms", "recommendationForms"):
        for form in job.get(key) or ():
            if not isinstance(form, dict):
                continue
            recorded = str(form.get("visit_date") or form.get("form_date") or form.get("formDate") or form.get("date") or "")[:10]
            if "/" in recorded:
                try: recorded = datetime.strptime(recorded, "%m/%d/%Y").date().isoformat()
                except ValueError: continue
            if recorded != day:
                continue
            document_kind = str(form.get("form_kind") or form.get("formKind") or "").lower()
            if not document_kind:
                if key.startswith("recommendation") or ("ready_to_quote" in form and not form.get("status_update")):
                    document_kind = "recommendation"
                elif form.get("status_update") or form.get("work_performed") or form.get("tech_notes"):
                    document_kind = "completion"
                else:
                    document_kind = form_kind(job)
            if document_kind != kind:
                continue
            person = form.get("technician_id") or form.get("employee_id") or form.get("technicianId") or form.get("employeeId")
            if person:
                if person in ids:
                    return True
            else:
                name = str(form.get("technician_name") or form.get("tech_name") or form.get("technicianName") or form.get("completed_by") or "")
                if " ".join(name.casefold().split()) in names:
                    return True
    return False


def identities(user, person):
    ids = {v for v in (person.get("id"), person.get("login_user_id"), user.get("id")) if v}
    names = {" ".join(str(v).casefold().split()) for v in (person.get("name"), user.get("name"), user.get("full_name"), user.get("username")) if v}
    return ids, names
