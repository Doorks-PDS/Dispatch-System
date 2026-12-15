"""Show an absence in both staff views using the original record as its single source."""
import json
from datetime import date, timedelta


def sibling_items(path, filename):
    sibling = path.with_name(filename)
    if not sibling.is_file():
        return []
    return json.loads(sibling.read_text(encoding="utf-8"))["items"]


def holiday_requests(cards):
    for row in cards:
        if not row.get("is_holiday") or not row.get("date") or not row.get("id"):
            continue
        yield dict(id="holiday-" + row["id"], linked_timecard_id=row["id"], reason="holiday",
                   employee_name=row.get("technician_name", ""), employee_id=row.get("employee_id", ""),
                   start_date=row["date"], end_date=row["date"], status="approved",
                   notes=row.get("holiday_label") or "Holiday", created_at=row.get("created_at", ""),
                   holiday_hours=row.get("holiday_hours", 0))


def sick_timecards(requests, month=""):
    for row in requests:
        if row.get("reason") != "sick" or row.get("status") not in {"approved", "pending"}:
            continue
        try:
            first = date.fromisoformat(row["start_date"])
            last = date.fromisoformat(row.get("end_date") or row["start_date"])
        except (ValueError, TypeError, KeyError):
            continue
        if month:
            if first.isoformat()[:7] > month or last.isoformat()[:7] < month:
                continue
        for delta in range((last - first).days + 1):
            day = (first + timedelta(days=delta)).isoformat()
            if month and not day.startswith(month):
                continue
            requested=row.get("pto_hours") if row.get("use_pto") else 0
            note=(f"Out sick · {requested:g} PTO hours for this absence" if isinstance(requested,(int,float)) and requested else "Out sick")
            yield dict(id=f"sick-{row['id']}-{day}", linked_timeoff_id=row["id"], date=day,
                       is_sick=True, technician_name=row["employee_name"], employee_id=row.get("employee_id", ""),
                       notes=note, sick_requested_pto=requested or 0, status=row["status"], created_at=row.get("created_at", ""),
                       start_time="", end_time="", use_pto=False, pto_hours=0)
