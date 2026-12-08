"""Group saved field reports into on-site visits without editing the underlying paperwork."""
from collections import defaultdict
from datetime import date, datetime

from app.services.pds_invoice_wording import opening_label


def service_day(form):
    value = str(form.get("form_date") or form.get("date") or "").strip()
    try:
        return date.fromisoformat(value[:10]).isoformat()
    except ValueError:
        for fmt in ("%m/%d/%Y", "%m/%d/%y"):
            try:
                return datetime.strptime(value, fmt).date().isoformat()
            except ValueError:
                continue
    return ""


def clock(value):
    for fmt in ("%H:%M", "%I:%M %p", "%I:%M%p"):
        try:
            time = datetime.strptime(str(value or "").strip().upper(), fmt)
            return time.hour * 60 + time.minute
        except ValueError:
            continue
    return None


def interval(form):
    start, end = clock(form.get("time_in")), clock(form.get("time_out"))
    if start is None or end is None or start == end:
        return None
    return start, end if end > start else end + 1440


def field_visits(forms):
    """Explicit visit IDs take precedence. Overlapping clock reports can identify a legacy crew."""
    days = defaultdict(list)
    for form in forms:
        days[service_day(form)].append(form)
    visits = []
    for day in sorted(days, key=lambda d: (not d, d)):
        named = defaultdict(list)
        loose = []
        for form in days[day]:
            key = str(form.get("visit_id") or form.get("schedule_visit_id") or "").strip()
            if key:
                named[key].append(form)
            else:
                loose.append(form)
        windows = {key: [slot for f in group if (slot := interval(f))]
                   for key, group in named.items()}
        def location(form):
            return opening_label(str(form.get("door_location") or ""),str(form.get("door_type") or "")).casefold() if form.get("door_location") else ""

        unplaced, uncertain = [], []
        for form in loose:
            slot = interval(form)
            matches = [key for key, ranges in windows.items() if slot and any(
                max(slot[0], start) < min(slot[1], end) for start, end in ranges)]
            if not matches and named:
                area = location(form)
                matches = [key for key, group in named.items() if (not slot or not windows[key])
                           and area and any(location(f)==area for f in group)]
            if day and len(matches) == 1:
                named[matches[0]].append(form)
            elif day and (len(matches) > 1 or named and not slot):
                uncertain.append(form)
            else:
                unplaced.append(form)
        groups = list(named.items())
        if uncertain:
            groups.append((None, uncertain))
        # Without complete clocks, preserve the existing single daily labor allowance.
        if unplaced and day and all(interval(f) for f in unplaced):
            current, until = [], -1
            for form in sorted(unplaced, key=interval):
                start, end = interval(form)
                if current and start >= until:
                    groups.append(("", current))
                    current = []
                current.append(form)
                until = max(until, end)
            groups.append(("", current))
        elif unplaced:
            groups.append(("", unplaced))
        groups.sort(key=lambda g: min((slot[0] for f in g[1] if (slot := interval(f))), default=1440))
        visits.extend((day, key, group) for key, group in groups)
    return visits


def narrative_visits(forms):
    """Continuous work at one site can have a separate field report for each opening."""
    visits = []
    last_crew = set()
    last_end = None
    for day, key, group in field_visits(forms):
        intervals = [(interval(f), str(f.get("technician_name") or f.get("tech_name") or "").strip().casefold()) for f in group]
        complete = bool(day and key == "" and all(slot and name for slot, name in intervals))
        start = min(slot[0] for slot, _ in intervals) if complete else None
        end = max(slot[1] for slot, _ in intervals) if complete else None
        at_start = {name for slot, name in intervals if slot and slot[0] == start}
        if (complete and visits and visits[-1][0] == day and last_end is not None
                and 0 <= start - last_end <= 10 and at_start & last_crew):
            visits[-1][2].extend(group)
        else:
            visits.append((day, key, list(group)))
        last_crew = {name for slot, name in intervals if slot and slot[1] == end}
        last_end = end
    return visits
