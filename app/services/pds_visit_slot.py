"""Published visit details shared by the crew calendar and notification service."""
import re

ORDINALS = ("First","Second","Third","Fourth","Fifth","Sixth","Seventh","Eighth","Ninth","Tenth")


def visit_slot(job):
    same_day = not job.get("scheduled_date") or job.get("scheduled_date")==job.get("date")
    time = str(job.get("published_visit_time", job.get("scheduled_time","") if same_day else "") or "")
    order = str(job.get("published_stop_order",job.get("stop_order","") if same_day else "") or "")
    rank = int(order) if order.isdigit() and 1<=int(order)<=99 else 0
    labels = []
    if rank:
        labels.append((ORDINALS[rank-1]+" job") if rank<=len(ORDINALS) else f"Stop {rank}")
    if re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d",time):
        hour,minute=map(int,time.split(":"))
        labels.append(f"{hour%12 or 12}:{minute:02} {'PM' if hour>=12 else 'AM'}")
    else:
        time=""
    sort=f"0-{rank:02}-{time}" if rank else "1-"+time if time else "2"
    return {"visit_label":" · ".join(labels) or "Time open","visit_sort":sort,"visit_time":time,"visit_order":rank or None}


def instruction_lines(visit, employee_id):
    common = visit.get("crew_note") or ""
    personal = (visit.get("technician_notes") or {}).get(employee_id, "")
    return [prefix + text for prefix, text in (("Crew: ", common), ("For you: ", personal)) if text]


def scheduled_visits(jobs, *, calendar_only=False):
    """Project dated visits only for schedule consumers. Keep the ticket identity."""
    for job in jobs:
        if not isinstance(job, dict):
            continue
        if calendar_only and str(job.get("status","")).casefold() in {"canceled","cancelled"}:
            continue
        if not calendar_only or primary_on_calendar(job):
            yield {**job, 'visit_id': 'primary'}
        for visit in job.get('schedule_visits', []):
            ids = visit['employee_ids']
            yield {
                **job, 'visit_id': visit['id'], 'date': visit['date'],
                'date_display': '', 'scheduled_date': visit['date'],
                'assigned_employee_ids': ids, 'assigned_technician_ids': [], 'assigned_lead_id': '',
                'planned_employee_ids': ids, 'planned_employee_id': next(iter(ids), ''),
                'scheduled_time': visit.get('time',''), 'published_visit_time': visit.get('time',''),
                'stop_order': visit.get('order',''), 'published_stop_order': visit.get('order',''),
                'assignment_tentative': False,
                'crew_note': visit.get('crew_note', ''), 'technician_notes': visit.get('technician_notes', {}),
            }


def primary_visit(job):
    slot = visit_slot(job)
    ids = (job.get('assigned_employee_ids') or []) + (job.get('assigned_technician_ids') or [])
    if job.get('assigned_lead_id'):
        ids = [*ids, job['assigned_lead_id']]
    return {'id': 'primary', 'date': job.get('date', ''),
            'employee_ids': list(dict.fromkeys(ids)), 'time': slot['visit_time'],
            'order': str(slot['visit_order'] or ''),
            **{key: job[key] for key in ('crew_note', 'technician_notes') if job.get(key)}}


def awaits_crew(job):
    if str(job.get("source") or "").upper().startswith("LEGACY"):
        return False
    if job.get("kind","dispatch") != "dispatch" or str(job.get("status","")).strip().lower() not in {"dispatch","new"}:
        return False
    return lacks_crew_and_slot(job)


def lacks_crew_and_slot(job, *, primary_only=False):
    visit = primary_visit(job)
    return not any((visit["employee_ids"],visit["time"],visit["order"], (not primary_only and job.get("schedule_visits")),
                    job.get("scheduled_time"),job.get("stop_order"),job.get("planned_employee_id"),
                    job.get("planned_employee_ids")))

def parts_on_order(job):
    return (job.get("status") == "Parts on Order" and job.get("kind","dispatch") in ("dispatch","sales_lead")
            and not str(job.get("source") or "").upper().startswith("LEGACY"))


def dated_intake(job):
    # The desk intake date starts blank. A date on an original saved desk ticket was selected.
    return bool(job.get("pds_register") and job.get("date") and
                (job.get("desk_intake_key") or job.get("intake_calendar_date") == job["date"]) and
                not job.get("calendar_queue_reopened") and not job.get("status_history"))


def placed_date(job):
    day = job.get("date")
    if not day or job.get("calendar_queue_reopened"):
        return False
    if job.get("calendar_queue_placed_date") == day:
        return True
    # Older queue drops recorded the date on both fields, then discarded their
    # placement marker when the office changed Scheduled back to Dispatch.
    return job.get("scheduled_date") == day and any(
        isinstance(entry, dict) and entry.get("from") == "Scheduled" and entry.get("to") == job.get("status")
        for entry in job.get("status_history") or []
    )


def awaits_calendar_date(job):
    if dated_intake(job) or placed_date(job) or str(job.get("source") or "").upper().startswith("LEGACY"):
        return False
    if job.get("calendar_queue_reopened") and job.get("status") in ("Dispatch","Sales Lead"):
        return True
    if job.get("scheduled_date") and job["scheduled_date"] != job.get("date"):
        return False
    status = str(job.get("status") or "").strip().casefold()
    kind = job.get("kind", "dispatch")
    eligible = (kind == "dispatch" and status in {"dispatch", "new"}
                or kind == "sales_lead" and status in {"sales lead", "new"})
    return eligible and lacks_crew_and_slot(job, primary_only=True)


def open_work_bucket(job):
    """The primary ticket can await placement while a separate return visit is booked."""
    if parts_on_order(job) and not (dated_intake(job) or placed_date(job)):
        return "parts_on_order"
    if awaits_calendar_date(job):
        return job.get("kind") or "dispatch"
    return ""


def primary_on_calendar(job):
    if not job.get("date") or open_work_bucket(job):
        return False
    status=str(job.get("status") or "").casefold()
    if status in {"canceled","cancelled"}:
        return False
    visit=primary_visit(job)
    return bool(dated_intake(job) or status in {"scheduled","in progress"} or job.get("calendar_queue_placed_date")
                or visit["employee_ids"] or visit["time"] or visit["order"]
                or job.get("scheduled_date")==job["date"] or job.get("completion_forms")
                or any(isinstance(h,dict) and "Scheduled" in (h.get("from"),h.get("to")) for h in job.get("status_history") or [])
                or str(job.get("source","")).upper().startswith("LEGACY") and status in {"complete","done","invoiced"})
