"""PDS gross-pay report. Dates are work dates and wages use the Roll Up profile."""
import csv
import hashlib
import io
import json
import re
from calendar import monthrange
from collections import defaultdict
from datetime import date, datetime, timezone, timedelta
from decimal import Decimal, ROUND_HALF_UP

from fastapi import HTTPException

from app.services.pds_sick_leave import office_today
from app.services.pds_daily_hours import allocate, shift, work_hours

ZERO = Decimal(0)
CENT = Decimal(".01")
FACTORS = {"regular": Decimal(1), "ot": Decimal("1.5"), "dt": Decimal(2),
           "pto": Decimal(1), "holiday": Decimal(1)}
LABELS = {"regular": "Regular", "ot": "OT", "dt": "Double time", "pto": "PTO", "holiday": "Holiday"}
COUNTS = ("worked", *FACTORS, *(k + "_pay" for k in FACTORS), "gross", "accrued", "used",
          "balance", "pto_shortfall", "salary_pay", "rollup", "approved", "pending", "unpriced", "review", "week_review", "meal_review", "sick_days", "reported_timecards")


def number(value):
    return Decimal(str(value or 0))


def rounded(value):
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def total(rows, keys=COUNTS):
    rows = list(rows)
    return {k: sum((r.get(k, 0) for r in rows), ZERO) for k in keys}


def effective(history, key, day, fallback=None):
    entries = [r for r in history if r[key] <= day]
    return max(entries, key=lambda r: r[key])["value"] if entries else fallback


def hourly(profile, day):
    base = profile.get("wage")
    # Earlier Roll Up versions used zero as the placeholder for an unset base wage.
    history = [{"effective": r["effective_month"], "value": r["wage"]}
               for r in profile.get("wage_history", []) if r.get("effective_month") and "wage" in r]
    value = effective(history, "effective", day[:7], base if number(base) > 0 else None)
    return number(value) if value is not None else None


def setting_key(section, name):
    if name in section:
        return name
    matches = [key for key in section if key.strip().casefold() == name.strip().casefold()]
    return matches[0] if len(matches) == 1 else name


def employee_setting(data, section, name, default=None):
    values = data.get(section, {})
    return values.get(setting_key(values, name), default)


def revision(data, name):
    values = [employee_setting(data, key, name) for key in
              ("rollup_profiles", "pto_bank", "ot_bank", "pto_accrual_rates", "payroll_history")]
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()[:24]


def change_setting(store, name, kind, on, value, expected, *, reason="", actor=None, origin="payroll"):
    today = office_today().isoformat()
    def edit(data):
        if revision(data, name) != expected:
            raise HTTPException(409, "Settings changed. Reopen the employee and try again.")
        if kind == "wage":
            month = on[:7]
            profile = data["rollup_profiles"].setdefault(setting_key(data["rollup_profiles"], name), {})
            previous = hourly(profile, on)
            if not reason.strip() or not actor or not actor.get("id"):
                raise HTTPException(422, "Enter a reason for the wage change.")
            if previous == value:
                raise HTTPException(422, "This wage is already in effect.")
            history_name = setting_key(data["payroll_history"], setting_key(data["rollup_profiles"], name))
            audit = data["payroll_history"].setdefault(history_name, {}).setdefault("wage_changes", [])
            audit.append({"effective_month": month, "previous_wage": float(previous) if previous is not None else None,
                          "wage": float(value), "reason": reason.strip(), "source": origin,
                          "actor_id": actor["id"], "actor_name": actor.get("name") or actor.get("username") or actor["id"],
                          "changed_at": datetime.now(timezone.utc).isoformat()})
            history = profile.setdefault("wage_history", [])
            legacy = profile.get("wage")
            # A future raise doesn't establish today's rate. Preserve the base
            # when adding past wages, just as we do with an empty history.
            if (month < today[:7] and number(legacy) > 0 and
                    not any(r["effective_month"] <= today[:7] for r in history)):
                history.append({"effective_month": today[:7], "wage": legacy})
            history[:] = [r for r in history if r["effective_month"] != month]
            history.append({"effective_month": month, "wage": float(value)})
            history.sort(key=lambda r: r["effective_month"])
        elif kind == "salary":
            if not reason.strip() or not actor or not actor.get("id") or int(on[-2:]) not in (1, 16):
                raise HTTPException(422, "Choose the 1st or 16th and enter a reason.")
            records = data["payroll_history"].setdefault(setting_key(data["payroll_history"], name), {}).setdefault("salary", [])
            if number(salary_rate(records, on)) == value:
                raise HTTPException(422, "This salary is already in effect.")
            records.append({"date": on, "value": float(value), "reason": reason.strip(),
                            "actor_id": actor["id"], "actor": actor.get("name") or actor["id"],
                            "recorded_at": datetime.now(timezone.utc).isoformat()})
        elif kind == "opening_balance":
            if on > today or value < 0 or not actor or not actor.get("id") or not reason.strip():
                raise HTTPException(422, "Enter a verified closing balance, date and reason.")
            entries = data["payroll_history"].setdefault(setting_key(data["payroll_history"], name), {}).setdefault(kind, [])
            entries.append({"date": on, "value": float(value), "reason": reason.strip(),
                            "actor": actor.get("name") or actor["id"], "actor_id": actor["id"],
                            "recorded_at": datetime.now(timezone.utc).isoformat()})
        else:
            history = data["payroll_history"].setdefault(setting_key(data["payroll_history"], name), {}).setdefault(kind, [])
            history[:] = [r for r in history if r["date"] != on]
            history.append({"date": on, "value": float(value)})
            history.sort(key=lambda r: r["date"])
            if kind == "accrual":
                data["pto_accrual_rates"][setting_key(data["pto_accrual_rates"], name)] = effective(history, "date", today, 0)
    store.change(edit)


def credits(history, cutoff):
    if not history:
        return []
    month = date.fromisoformat(min(r["date"] for r in history)).replace(day=1)
    out = []
    while month.isoformat() <= cutoff:
        for n in (1, 15):
            day = month.replace(day=n).isoformat()
            rate = number(effective(history, "date", day))
            if day <= cutoff and rate:
                out.append({"date": day, "kind": "Accrual", "hours": rate})
        month = date(month.year + (month.month == 12), month.month % 12 + 1, 1)
    return out


def salary_rate(records, day):
    entry = max((r for r in records if r["date"] <= day),
                key=lambda r: (r["date"], r["recorded_at"]), default=None)
    return number(entry["value"]) if entry else None


def salary_periods(records, start, end):
    current, stop = date.fromisoformat(start), date.fromisoformat(end)
    while current <= stop:
        first = current.replace(day=1 if current.day <= 15 else 16)
        last = first.replace(day=15 if first.day == 1 else monthrange(first.year, first.month)[1])
        through = min(last, stop)
        rate = salary_rate(records, first.isoformat())
        if rate is not None:
            length = (last - first).days + 1
            before = (current - first).days
            after = (through - first).days + 1
            # Round cumulative amounts so adjacent partial periods reconcile to the cent.
            yield {"start": current.isoformat(), "end": through.isoformat(), "rate": rate,
                   "pay": rounded(rate * after / length) - rounded(rate * before / length)}
        current = through + timedelta(days=1)


def person_report(name, cards, leave, rolls, data, start, end, today, *, office=False, jobs=None):
    profile = employee_setting(data, "rollup_profiles", name, {})
    settings = employee_setting(data, "payroll_history", name, {})
    salaries = settings.get("salary", [])
    asof = min(end, today)
    days = defaultdict(lambda: {"cards": [], "leave": [], "review": 0})
    accrual_history = settings.get("accrual", [])
    # Older rates were applied manually to the opening bank and have no effective date.
    legacy_rate = number(employee_setting(data, "pto_accrual_rates", name)) if not accrual_history else ZERO
    events = credits(accrual_history, asof)
    paid_by_day = defaultdict(Decimal)
    approved_by_day = defaultdict(Decimal)
    lookback = (date.fromisoformat(start) - timedelta(days=6)).isoformat()
    for card in cards:
        day = str(card.get("date") or "")[:10]
        if not day:
            continue
        pto = number(card.get("pto_hours")) if card.get("use_pto") else ZERO
        paid_by_day[day] += pto
        if pto and card.get("supervisor_approved"):
            approved_by_day[day] += pto
            events.append({"date": day, "kind": "PTO timecard", "hours": -pto, "id": card.get("id")})
        if lookback <= day <= end:
            days[day]["cards"].append(card)
    # A paid request can cover the same hours as a timecard. Only add uncovered hours.
    for row in sorted(leave, key=lambda r: r.get("start_date", "")):
        first = str(row.get("start_date") or "")
        last = str(row.get("end_date") or first)
        if row.get("reason")=="sick" and row.get("status") in {"approved","pending"} and first and last:
            day=max(date.fromisoformat(start), date.fromisoformat(first))
            through=min(date.fromisoformat(end),date.fromisoformat(last))
            while day<=through:
                days[day.isoformat()].setdefault("sick",[]).append({
                    "id":row.get("id"),"revision":row.get("updated_at",""),"status":row["status"],"start":first,"end":last,
                    "requested_pto":number(row.get("pto_hours")) if row.get("use_pto") else ZERO})
                day+=timedelta(days=1)
        if not first or first > end or row.get("status") != "approved" or not row.get("use_pto"):
            continue
        hours = number(row.get("pto_hours") or row.get("hours"))
        def uncovered(recorded):
            remaining = hours
            for day in sorted(d for d in recorded if first <= d <= last):
                take = min(remaining, recorded[day])
                remaining -= take
                recorded[day] -= take
            return remaining
        paid, used = uncovered(paid_by_day), uncovered(approved_by_day)
        if start <= first and paid:
            days[first]["leave"].append({"id": row.get("id"), "hours": paid, "start": first, "end": last})
        if used:
            events.append({"date": first, "kind": "Approved PTO request", "hours": -used, "id": row.get("id")})

    for entry in settings.get("pto_adjustment", []):
        events.append({"date": entry["date"], "kind": "Bank adjustment", "hours": number(entry["value"])})
    for entry in settings.get("ot_adjustment", []):
        if start <= entry["date"] <= end:
            days[entry["date"]]["ot_adjustment"] = number(entry["value"])

    detail = []
    regular_by_day = {}
    worked_days = set()
    for day, row in sorted(days.items()):
        worked, dt, pto, holiday = (ZERO,) * 4
        row["cards"] = allocate(row["cards"])
        rate = hourly(profile, day)
        salary = salary_rate(salaries, day)
        salaried_day = salary is not None or (office and rate is None)
        if salaried_day:
            rate = None
        prior_hours = dict.fromkeys(FACTORS, ZERO)
        premium = ZERO
        for card in row["cards"]:
            duration, invalid = work_hours(card)
            recorded_dt = number(card.get("double_time_hours") or card.get("dt_hours"))
            worked += duration
            dt += recorded_dt
            row["review"] += int(card["hours_review"])
            pto += number(card.get("pto_hours")) if card.get("use_pto") else ZERO
            holiday += number(card.get("holiday_hours")) if card.get("is_holiday") else ZERO
            base_so_far = max(ZERO, rounded(worked) - dt)
            cumulative = dict(regular=min(Decimal(8), base_so_far), ot=max(ZERO, base_so_far - 8),
                              dt=dt, pto=pto, holiday=holiday)
            daily_regular = cumulative["regular"]
            newly_regular = max(ZERO,daily_regular - (prior_hours["regular"] + premium))
            if card.get("pay_basis")=="overtime":
                premium += newly_regular
            cumulative["regular"] -= premium
            cumulative["ot"] += premium
            lines = {}
            for k, factor in FACTORS.items():
                hours = cumulative[k] - prior_hours[k]
                if hours:
                    amount = rounded(cumulative[k] * (rate or ZERO) * factor) - rounded(prior_hours[k] * (rate or ZERO) * factor)
                    lines[k] = {"hours": hours, "amount": amount if rate is not None else None}
            minutes, meals, _ = shift(card)
            meal_minutes = sum(end - begin for _, begin, end in meals)
            card["pay_detail"] = {"lines": lines, "elapsed_minutes": minutes + meal_minutes, "meal_minutes": meal_minutes,
                                  "worked_minutes": minutes, "gross": sum((v["amount"] for v in lines.values()), ZERO)
                                  if rate is not None and not card["hours_review"] else None}
            prior_hours = cumulative
        worked = rounded(worked)
        base = max(ZERO, worked - dt)
        pto += sum((x["hours"] for x in row["leave"]), ZERO)
        row.update(date=day, rate=rate, salaried=salaried_day, jobs=list((jobs or {}).get(day, {}).values()), worked=worked, regular=min(Decimal(8), base)-premium,
                   ot=max(ZERO, base - 8) + premium + row.get("ot_adjustment", ZERO), dt=dt, pto=pto, holiday=holiday)
        if not row.get("sick"):
            for c in row["cards"]:
                if c.get("start_time") or c.get("end_time"):
                    continue
                if c.get("is_sick") or re.fullmatch(r"(?:i(?:['’]m| am) )?(?:out sick|sick day)[.!]?", str(c.get("notes") or "").strip(),re.I):
                    row["sick"]=[dict(id=c.get("id"),source="timecard",status="approved" if c.get("supervisor_approved") else "pending",
                                      start=day,end=day,requested_pto=number(c.get("pto_hours")) if c.get("use_pto") else ZERO)]
                    break
        row["sick_days"]=int(bool(row.get("sick")))
        row["reported_timecards"] = len(row["cards"]) or row["sick_days"]
        row["meal_note"] = next((c["meal_note"] for c in row["cards"] if c.get("meal_note")), "")
        row["meal_review"] = int(any(c.get("meal_review") for c in row["cards"]))
        row["unpriced"] = int(not salaried_day and rate is None and any(row[k] for k in FACTORS))
        for key, factor in FACTORS.items():
            row[key + "_pay"] = rounded(row[key] * (row["rate"] or ZERO) * factor)
        row["gross"] = sum(row[k + "_pay"] for k in FACTORS)
        row["approved"] = sum(bool(c.get("supervisor_approved")) for c in row["cards"])
        row["pending"] = len(row["cards"]) - row["approved"]
        day_date = date.fromisoformat(day)
        regular_by_day[day_date] = min(Decimal(8), base) if worked else ZERO
        if worked:
            worked_days.add(day_date)
        week = [day_date-timedelta(days=i) for i in range(7)]
        row["week_review"] = bool(worked and (sum(regular_by_day.get(d, ZERO) for d in week) > 40 or
                                   all(d in worked_days for d in week)))
        if day >= start:
            detail.append(row)

    events = sorted([e for e in events if e["date"] <= asof], key=lambda e: (e["date"], e["kind"]))
    verified = [r for r in settings.get("opening_balance", []) if r["date"] <= asof]
    baseline = max(verified, key=lambda r: (r["date"], r.get("recorded_at", "")), default={})
    legacy = employee_setting(data, "pto_bank", name)
    opening = number(baseline.get("value", legacy))
    period_usage = -sum((e["hours"] for e in events if e["date"] >= start and
                         e["kind"].startswith(("PTO", "Approved"))), ZERO)
    # An undated starting balance cannot establish which past credits or leave it already includes.
    excluded_usage = [e for e in events if e["kind"].startswith(("PTO", "Approved")) and e["date"] >= start and
                      (not baseline or e["date"] <= baseline["date"])]
    # Credits between verified closings count as earnings in their period.
    # The latest closing already includes them, so never post them to the bank again.
    first_close = min((r["date"] for r in verified), default=asof)
    prior_accrual = [e for e in events if e["kind"] == "Accrual" and e["date"] >= start
                     and baseline and first_close < e["date"] <= baseline["date"]]
    events = [e for e in events if baseline and e["date"] > baseline["date"]]
    balance = opening
    for event in events:
        balance += event["hours"]
        event["balance"] = max(ZERO, balance)
        event["pto_shortfall"] = max(ZERO, -balance)
    period = [e for e in events if e["date"] >= start]
    summary = total(detail)
    summary.update(accrued=sum((e["hours"] for e in prior_accrual + period if e["kind"] == "Accrual"), ZERO),
                   used=period_usage,
                   balance=max(ZERO, balance), pto_shortfall=max(ZERO, -balance),
                   rollup=sum((r["hours"] for r in rolls), ZERO))
    periods = list(salary_periods(salaries, start, end))
    summary["salary_pay"] = sum((part["pay"] for part in periods), ZERO)
    summary["gross"] += summary["salary_pay"]
    return {"name": name, "pay_basis": "salary" if office else "hourly",
            "salary_periods": periods, "salary_rate": salary_rate(salaries, end) or ZERO, "days": detail, "totals": summary, "events": events, "rolls": rolls,
            "prior_usage": excluded_usage, "prior_accrual": prior_accrual,
            "opening": opening, "rate": hourly(profile, end), "profile": profile, "settings": settings,
            "pto_bank_detail": {
                "opening_recorded": bool(baseline) or legacy is not None,
                "opening_date": baseline.get("date"),
                "earned": sum((e["hours"] for e in events if e["kind"] == "Accrual"), ZERO),
                "adjustments": sum((e["hours"] for e in events if e["kind"] == "Bank adjustment"), ZERO),
                "used": -sum((e["hours"] for e in events if e["kind"].startswith(("PTO","Approved"))), ZERO),
            },
            "legacy_ot": employee_setting(data, "ot_bank", name, 0),
            "accrual_needs_date": bool(legacy_rate),
            "accrual": effective(accrual_history, "date", asof, legacy_rate),
            "revision": revision(data, name)}


def report(request, start, end):
    from app.routers.pds_scheduling import _people
    if start > end or (end - start).days > 366 * 2:
        raise HTTPException(422, "Choose a pay period of up to two years.")
    start, end = start.isoformat(), end.isoformat()
    state = request.app.state
    data = state.shared_settings_store.get_all()
    roster = [p for p in _people(request) if p.get("login_user_id")]
    office_names = {p["name"] for p in roster if p["role"] in {"office", "office_admin"}}
    jobs_by_day = defaultdict(lambda: defaultdict(dict))
    by_name = {p["name"].strip().casefold(): p["name"] for p in roster}
    by_id = {identifier: p["name"] for p in roster for identifier in (p["id"], p["login_user_id"])}
    cards, leave, rolls = defaultdict(list), defaultdict(list), defaultdict(list)

    def owner(row):
        if row.get("employee_id"):
            return by_id.get(str(row["employee_id"]))
        name = row.get("technician_name") or row.get("employee_name") or row.get("employee") or ""
        return by_name.get(name.strip().casefold())

    for card in state.timecards_store.payroll_items():
        if (card.get("platform") or "pds") != "pds":
            continue
        name = owner(card)
        day = str(card.get("date") or "")[:10]
        if name and (day <= end or card.get("use_pto")):
            cards[name].append(card)
    for row in state.timeoff_store.list_items(status="approved", calendar_range=("1900-01-01", end)):
        name = owner(row)
        if name and (row.get("use_pto") or row.get("reason")=="sick") and (row.get("platform") or "pds") == "pds":
            leave[name].append(row)
    for row in state.timeoff_store.list_items(status="pending",calendar_range=(start,end)):
        name=owner(row)
        if name and row.get("status")=="pending" and row.get("reason")=="sick" and (row.get("platform") or "pds")=="pds":
            leave[name].append(row)
    for job in state.calendar_store.report_jobs():
        if (job.get("platform") or "pds") != "pds":
            continue
        for form in job.get("completion_forms") or []:
            if not isinstance(form, dict):
                continue
            reported = form.get("date") or form.get("form_date") or form.get("created_at")
            day = str(reported or job.get("date") or job.get("created_at") or "")[:10]
            if not start <= day <= end:
                continue
            name = owner({**form, "technician_name": form.get("technician_name") or form.get("tech") or form.get("technician")})
            if not name:
                continue
            rollup = str(form.get("door_type") or form.get("doorType") or "").strip().casefold() == "roll up"
            if report_id := job.get("id"):
                kind = form.get("form_kind") or ("recommendation" if job.get("kind") == "sales_lead" else "completion")
                if reported and kind == "completion":
                    entry = jobs_by_day[name][day].setdefault(report_id, {
                        "id": report_id, "job_number": job.get("job_number"), "customer": job.get("customer"), "rollup": False})
                    entry["rollup"] |= rollup
            if rollup:
                hours = next((form[k] for k in ("rollup_adjusted_hours", "time_onsite_hours", "hours", "time") if form.get(k) is not None), 0)
                rolls[name].append({"date": day, "job_number": job.get("job_number"), "customer": job.get("customer"),
                                    "hours": number(hours), "location": form.get("door_location")})
    today = office_today().isoformat()
    rows = [person_report(n, cards[n], leave[n], rolls[n], data, start, end, today,
                          office=n in office_names, jobs=jobs_by_day[n]) for n in sorted(set(by_name.values()), key=str.casefold)]
    return {"start": start, "end": end, "asof": min(end, today), "people": rows, "totals": total(r["totals"] for r in rows)}


def export(result, employee=None):
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    people = [p for p in result["people"] if employee is None or p["name"] == employee]
    if employee is not None and not people:
        raise HTTPException(404, "Employee not found in this report.")
    columns = [("paid_hours", "Total paid hours"), ("worked", "Worked hours")] + [(k, LABELS[k] + " hours") for k in FACTORS]
    columns += [(k + "_pay", LABELS[k] + " pay") for k in FACTORS]
    columns += [("salary_pay", "Salary pay"), ("gross", "Gross pay"), ("rollup", "Roll Up hours"), ("accrued", "PTO earned hours"),
                ("used", "Approved PTO used hours"), ("balance", "PTO balance hours"), ("pto_shortfall", "PTO shortfall hours"), ("approved", "Approved cards"),
                ("pending", "Pending cards"), ("unpriced", "Days missing wage"), ("review", "Cards needing review"), ("week_review", "Work dates for weekly OT review"), ("meal_review", "Meal review dates")]
    writer.writerow(["Line", "Employee", "Period start", "Period end", "Work date", "Hourly rate",
                     *(label for _, label in columns), "Start", "End", "Lunch start", "Lunch end",
                     "Second meal", "Second meal start", "Second meal end", "Meal note",
                     "Source", "Approval", "Notes", "PTO opening hours", "PTO hours per credit"])
    def safe_text(value):
        text = str(value or "")
        return "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) or text.startswith(("\t", "\r")) else text
    def write(label, name, row, day="", rate="", source=None, person=None):
        source = source or {}
        if "regular" in row:
            row = {**row, "paid_hours": sum(row[k] for k in FACTORS)}

        safe = safe_text(name)
        writer.writerow([label, safe, result["start"], result["end"], day, rate if rate is not None else "",
                         *(("" if row.get("unpriced") and (k == "gross" or k.endswith("_pay")) else row.get(k, "")) for k, _ in columns),
                         *(safe_text(source.get(k)) for k in ("start_time","end_time","lunch_start","lunch_end","second_meal",
                                                        "second_meal_start","second_meal_end","meal_note","id","approval","notes")),
                         person["opening"] if person else "", person["accrual"] if person else ""])
    for p in people:
        for day in p["days"]:
            for sick in day.get("sick",[]):
                write("Out sick",p["name"],{},day["date"],source={"id":sick["id"],"approval":sick["status"],
                      "notes":f'{sick["requested_pto"]} PTO hours requested for {sick["start"]} through {sick["end"]}'})
        if employee is not None:
            for day in p["days"]:
                write("Day", p["name"], day, day["date"], day["rate"])
                for card in day["cards"]:
                    notes=card.get("notes") or ""
                    if card.get("pay_basis")=="overtime":
                        notes=" · ".join(filter(None,(notes,"Shift rate: time and a half")))
                    write("Timecard", p["name"], {}, day["date"], source={**card, "notes":notes, "approval":
                          "Approved" if card.get("supervisor_approved") else "Pending"})
            for period in p.get("salary_periods", []):
                write("Salary", p["name"], {"salary_pay": period["pay"], "gross": period["pay"]}, period["start"],
                      source={"notes": f'{period["start"]} through {period["end"]} at {period["rate"]} per half-month'})
            for r in p["rolls"]:
                write("Roll Up form", p["name"], {"rollup": r["hours"]}, r["date"],
                      source={"id": r["job_number"], "notes": r["customer"]})
            for event in p.get("prior_accrual", []):
                write("Accrual", p["name"], {}, event["date"],
                      source={"notes": str(event["hours"])+" h included in closing balance"})
            for event in p["events"]:
                if event["date"] >= result["start"]:
                    write(event["kind"], p["name"], {"balance": event["balance"], "pto_shortfall": event["pto_shortfall"]}, event["date"],
                          source={"id": event.get("id"), "notes": str(event["hours"])+" h"})
        write("Employee total", p["name"], p["totals"], person=p)
    if employee is None:
        write("Company total", "PDS", result["totals"])
    return "\ufeff" + stream.getvalue()
