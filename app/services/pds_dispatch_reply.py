"""Tentative customer-facing service windows from the current PDS dispatch board."""
from collections import Counter, defaultdict
from datetime import datetime, timedelta
import re
from zoneinfo import ZoneInfo

from app.services import office_preferences, pds_inquiry_reading, reply_windows
from app.services.pds_roles import FIELD_ROLES
from app.services.pds_visit_slot import primary_visit, scheduled_visits


def service_window(req, now=None, *, lead_days=0, prefers_mornings=False):
    from app.routers.pds_scheduling import visit_roster

    unknown = "Let me check with dispatch and get back to you with a window."
    if req is None or not all(getattr(req.app.state, key, None) for key in
                              ('employees_store','calendar_store','timeoff_store')):
        return unknown
    people = [p for p in visit_roster(req) if p['role'] in FIELD_ROLES]
    if not people:
        return unknown
    moment = (now or datetime.now(ZoneInfo('America/Los_Angeles'))).astimezone(ZoneInfo('America/Los_Angeles'))
    today = moment.date()
    next_monday = today + timedelta(days=7-today.weekday())
    start = today + timedelta(days=lead_days)
    end = max(next_monday, start) + timedelta(days=4)
    days = [start + timedelta(days=i) for i in range((end-start).days+1)]
    roster = {p['id'] for p in people}
    aliases = {key:p['id'] for p in people for key in (p['id'],p.get('login_user_id'),p['name'].casefold()) if key}
    busy = defaultdict(set)
    unassigned = Counter()
    for job in scheduled_visits(req.app.state.calendar_store.list_jobs(), calendar_only=True):
        date = job.get('date') or job.get('scheduled_date')
        if not date or not today.isoformat() <= date <= end.isoformat():
            continue
        ids = primary_visit(job)['employee_ids'] or job.get('planned_employee_ids') or []
        if ids:
            busy[date].update(aliases[i] for i in ids if i in aliases)
        elif job.get('kind','dispatch') == 'dispatch':
            unassigned[date] += 1
    leave = req.app.state.timeoff_store.list_items(status='approved',calendar_range=(today.isoformat(),end.isoformat()),limit=100000)
    for day in days:
        if day.weekday() >= 5 or day == today and moment.hour >= 17:
            continue
        iso = day.isoformat()
        away = {aliases.get(row.get('employee_id')) or aliases.get(row.get('employee_name','').casefold())
                for row in leave if row.get('start_date','') <= iso <= (row.get('end_date') or row.get('start_date',''))}
        if len(roster - busy[iso] - away) <= unassigned[iso]:
            continue
        if day == today:
            return "We may be able to get someone out today. I’ll check with dispatch and confirm."
        if day >= next_monday + timedelta(days=7):
            window = "in about two weeks" if lead_days >= 10 else "the week after next"
            if prefers_mornings:
                window = "a morning " + window
            return f"I’ll check with dispatch about {window} and get back to you."
        week = 'next week' if day >= next_monday else 'this week'
        window = ('early ' if day.weekday() < 2 else 'the middle of ' if day.weekday() == 2 else 'the end of ') + week
        if prefers_mornings:
            window = "a morning " + ("in " if window.startswith("the ") else "") + window
        return f"I’ll check with dispatch about {window} and get back to you."
    return unknown


def service_reply(req,row):
    scope = row.get('scope') or ''
    part = re.search(r'\b(?:bottom latch|top latch|door latch|door closer|roll[- ]up door|automatic door|storefront door)\b',scope,re.I)
    opening = 'Thanks for letting us know' + (' about the '+part[0].lower() if part else '') + '.'
    if row.get('job_number'):
        opening += f" I’ve opened job {row['job_number']} for this."
    if re.search(r'\b(?:emergency|urgent|cannot secure|can’t secure|unable to secure)\b', scope,re.I):
        return opening + " I’ll check with dispatch about the quickest way to get someone there and get back to you."
    text = (pds_inquiry_reading.reply_request(row.get('subject', ''), row['body'], row.get('sender', ''))
            if row.get('body') else scope)
    if reply_windows.STOP.search(text):
        return "Thanks for letting us know. I’ll review your message with dispatch before we make any changes."
    if reply_windows.checking(text):
        return "Thanks for checking in. I’ll verify the current arrival window with dispatch and get back to you."
    if reply_windows.TIMING.search(text):
        slot = reply_windows.preference(text)
        window = f"availability for {slot}" if slot else "your timing"
        return f"{opening} I’ll check {window} with dispatch and get back to you."
    preferences = office_preferences.scheduling(req, 'pds')
    if preferences.get("ask_availability"):
        return opening + ' ' + reply_windows.question(req, 'pds') + ' I’ll check with dispatch and get back to you.'
    return opening + ' ' + service_window(req, lead_days=preferences['lead_days'],
                                           prefers_mornings=preferences['prefers_mornings'])
