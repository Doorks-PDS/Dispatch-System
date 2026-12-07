"""Work-date hours and California daily meal review for PDS timecards."""
from collections import defaultdict
from datetime import time
from decimal import Decimal, ROUND_HALF_UP


def minutes(value):
    t = time.fromisoformat(value)
    return t.hour * 60 + t.minute


def shift(card):
    """Only recorded, nonoverlapping off-duty intervals reduce worked minutes."""
    if not card.get("start_time") and not card.get("end_time"):
        return 0, [], False
    try:
        first, last = minutes(card.get("start_time")), minutes(card.get("end_time"))
    except (TypeError, ValueError):
        return 0, [], True
    if first > last:
        return 0, [], True
    intervals = []
    invalid = False
    for seq, enabled, start, end in [
        (1, card.get("lunch_taken"), card.get("lunch_start"), card.get("lunch_end")),
        (2, card.get("second_meal") == "taken", card.get("second_meal_start"), card.get("second_meal_end")),
    ]:
        if not enabled:
            continue
        try:
            begin, finish = minutes(start), minutes(end)
            if not first <= begin < finish <= last or (intervals and begin < intervals[-1][2]):
                raise ValueError
            intervals.append((seq, begin, finish))
        except (TypeError, ValueError):
            invalid = True
    taken = sum(finish - begin for _, begin, finish in intervals)
    return last-first-taken, intervals, invalid


def work_hours(card):
    duration, _, invalid = shift(card)
    return Decimal(duration) / 60, invalid


def meal_status(worked, breaks, answers):
    if worked <= 600:
        return "", False
    first = next((b for b in breaks if b[0] == 1), None)
    second = next((b for b in breaks if b is not first), None)
    flags = []
    if first is None:
        flags.append("First meal unrecorded")
    elif first[1] < 30 or first[2] > 300:
        flags.append("Review first meal")
    if second is not None:
        if second[1] < 30:
            flags.append("Second meal under 30 min")
        if second[2] > 600:
            flags.append("Second meal late")
        summary = "Second meal recorded"
    elif "waived" in answers:
        summary = "Second meal waiver reported"
        if worked > 720 or first is None or first[1] < 30:
            flags.append("Second meal waiver needs review")
    else:
        description = {"paid": "Second meal on duty", "missed": "Second meal missed"}
        flags.append(next((description[k] for k in description if k in answers), "Second meal unrecorded"))
        summary = ""
    return " · ".join(flags) if flags else summary, bool(flags)


def allocate(cards):
    worked = 0
    breaks, answers, out = [], set(), []
    def excess(mins):
        return (Decimal(max(0, mins-720))/60).quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
    for source in sorted(cards, key=lambda c: (c.get("start_time") or "", c.get("id") or "")):
        duration, intervals, invalid = shift(source)
        prior_breaks = 0
        for sequence, begin, finish in intervals:
            breaks.append((sequence, finish-begin, worked+begin-minutes(source["start_time"])-prior_breaks))
            prior_breaks += finish-begin
        answers.add(source.get("second_meal") or "")
        suggested = excess(worked + duration) - excess(worked)
        worked += duration
        entered = Decimal(str(source.get("double_time_hours") or source.get("dt_hours") or 0))
        mode = source.get("double_time_mode") or ("manual" if entered or source.get("supervisor_approved") else "ca_daily")
        actual = suggested if mode == "ca_daily" else entered
        issue = ""
        if invalid:
            issue = "Check shift and meal times."
        if actual < 0 or actual > Decimal(duration)/60 + Decimal(".005"):
            issue = (issue + " Double time is outside the worked hours.").strip()
        out.append(dict(source, double_time_mode=mode, double_time_hours=float(actual),
                        worked_hours=round(duration/60, 2), suggested_double_time_hours=float(suggested),
                        hours_review=bool(issue), hours_issue=issue))
    note, review = meal_status(worked, breaks, answers)
    for card in out:
        ca = card["double_time_mode"] != "other"
        card.update(workday_hours=round(worked/60, 2), second_meal_due=ca and worked>600,
                    meal_note=note if ca else "", meal_review=bool(ca and review))
    return out


def decorate(cards):
    ids = defaultdict(set)
    for c in cards:
        if c.get("employee_id"):
            ids[str(c.get("technician_name") or "").strip().casefold()].add(c["employee_id"])
    groups = defaultdict(list)
    for c in cards:
        name = str(c.get("technician_name") or "").strip().casefold()
        identifier = c.get("employee_id") or (next(iter(ids[name])) if len(ids[name])==1 else name)
        groups[identifier, c.get("date")].append(c)
    by_id = {c["id"]: c for group in groups.values() for c in allocate(group)}
    return [by_id[c["id"]] for c in cards]
