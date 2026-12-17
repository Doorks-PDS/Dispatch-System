"""Read-only PDS estimator selection for one authorized assessment visit."""
from collections import defaultdict
from datetime import date, timedelta
from functools import lru_cache
import gzip
import json
import re
from types import SimpleNamespace

from fastapi import HTTPException

from app.services import pds_document_routing as routing, socal_addresses, pds_trade_terms
from app.services.pds_address_tax import SUFFIX, clean_address
from app.services.pds_roles import FIELD_ROLES
from app.services.pds_visit_slot import primary_visit


def _key(value):
    return ' '.join(str(value or '').casefold().split())


@lru_cache(maxsize=1)
def _region():
    # County ranks in the bundled address index (see resources/socal/SOURCES.txt):
    # San Diego, Orange, Riverside, Los Angeles and San Bernardino.
    cities = defaultdict(set)
    for path in socal_addresses.DATA.glob('*.json.gz'):
        with gzip.open(path) as source:
            for _, city, zipcode, _, county, _ in json.load(source):
                if county in (0, 1, 2, 3, 4) and city and zipcode:
                    cities[_key(city)].add(zipcode)
    return cities


def _city(address):
    value = clean_address(str(address or ''))
    site = re.fullmatch(r"\d{1,7}\s+[\w.'’ -]{1,100}?(?:,\s*|\s+(?:" + SUFFIX + r"|plaza|loop)\.?\s+)"
                        r"([a-z.'’ -]{2,70}),?\s+(?:CA|California)(?:[ ,]+(\d{5})(?:-\d{4})?)?", value, re.I)
    if site:
        city = _key(site[1])
        codes = _region().get(city)
        if codes and (not site[2] or site[2] in codes):
            return city
    return ''


def service_site(address):
    """Check regional coverage only. A postal match is not proof of a building."""
    try:
        return bool(_city(address))
    except (OSError, ValueError, TypeError):
        return False


def _holiday(day):
    # Hold common closure dates for office review even before holiday timecards post.
    if ((day.month == 5 and day.weekday() == 0 and day.day >= 25)
            or (day.month == 9 and day.weekday() == 0 and day.day <= 7)
            or (day.month == 11 and day.weekday() == 3 and 22 <= day.day <= 28)):
        return True
    fixed = {(1, 1), (7, 4), (12, 25)}
    observed = day + timedelta(days={4: 1, 0: -1}.get(day.weekday(), 0))
    return (day.month, day.day) in fixed or (observed.month, observed.day) in fixed


def _roster(state):
    from app.routers.pds_scheduling import active_people, visit_eligible
    # The production store getters can backfill files. Read snapshots under the
    # caller's locks and pass them to the same resolver used by the scheduler.
    def read(store, method):
        rows = json.loads(store.path.read_text())['items'] if getattr(store, 'path', None) else getattr(store, method)()
        if not isinstance(rows, list):
            raise TypeError
        return [p for p in rows if (p.get('platform') or 'pds') == 'pds']

    employees = read(state.employees_store, 'list')
    stores = SimpleNamespace(employees_store=SimpleNamespace(list=lambda: employees))
    if getattr(state, 'users_store', None):
        users = read(state.users_store, 'list_users')
        stores.users_store = SimpleNamespace(list_users=lambda: users)
    roster = active_people(stores)
    return [p for p in roster if visit_eligible(p) and p.get('login_user_id') and
            sum(row['id'] == p['id'] or row['login_user_id'] == p['login_user_id'] or
                _key(row['name']) == _key(p['name']) for row in roster) == 1]


def _aliases(person):
    return {_key(person[k]) for k in ('id', 'login_user_id', 'name')} - {''}


class _Review(ValueError):
    """A specific office action, safe to display instead of a storage error."""


def _commitments(req, jobs, when):
    from app.routers import pds_calendar_tasks as tasks
    day = when.isoformat()
    unavailable = set()
    visits = defaultdict(list)
    for row in req.app.state.timeoff_store.list_items(calendar_range=(day, day)):
        if (row.get('platform') or 'pds') != 'pds' or _key(row.get('status')) in ('denied','rejected','cancelled','canceled'):
            continue
        if row['start_date'] <= day <= (row.get('end_date') or row['start_date']):
            if not (row.get('employee_id') or row.get('employee_name')):
                raise _Review('Review the unassigned absence or holiday before scheduling.')
            unavailable.update((_key(row.get('employee_id')), _key(row.get('employee_name'))))
    for task in tasks.read(tasks.path_for(req)).values():
        if task.get('deleted') or task.get('done') or (task.get('platform') or 'pds') != 'pds':
            continue
        if day in tasks.open_dates(task, when, when):
            if not task.get('employee_id') and re.search(r'\b(holiday|office closed|all staff|company closed)\b', task.get('title',''), re.I):
                raise _Review('Check the office calendar for a closure or staff event.')
            unavailable.update((_key(task.get('employee_id')), _key(task.get('assignee'))))

    def register(ids, job, clock):
        if not isinstance(ids, list):
            raise TypeError
        for ident in ids:
            if ident:
                visits[_key(ident)].append((clock, job.get('address') or job.get('service_address')))

    for job in jobs:
        if (job.get('platform') or 'pds') != 'pds' or _key(job.get('status')) in ('canceled','cancelled'):
            continue
        if day == job.get('date'):
            main = primary_visit(job)
            register(main['employee_ids'], job, main['time'])
        if day == (job.get('scheduled_date') or job.get('date')):
            # A tentative plan may differ from the primary published appointment.
            planned = (job.get('planned_employee_ids') or []) + [job.get('planned_employee_id')]
            if day != job.get('date') and not any(planned):
                planned = primary_visit(job)['employee_ids']
            register(planned, job, job.get('scheduled_time'))
        for visit in job.get('schedule_visits') or []:
            if visit['date'] == day:
                register(visit['employee_ids'], job, visit.get('time'))
    return unavailable, visits


def fit(req, details, *, today):
    """Return an estimator or a reason for office review. Never change the rotation."""
    try:
        when = date.fromisoformat(details['day'])
        clock = details['time']
        if when <= today or when.weekday() >= 5 or not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', clock):
            raise ValueError
    except (ValueError, TypeError, KeyError):
        raise ValueError('Choose a future weekday and a specific time for the assessment.') from None
    if _holiday(when):
        raise ValueError('Check holiday hours with the office before scheduling.')
    if not service_site(details.get('address')):
        raise ValueError('Verify the service address and coverage with the office.')
    try:
        state = req.app.state
        store = state.calendar_store
        data = json.loads(store.path.read_text()) if getattr(store, 'path', None) else store._load()
        people = _roster(state)
        eligible = {p['id']:p for p in routing.eligible(people)}
        config = data.get('document_routing', routing.defaults(list(eligible.values())))
        if config['enabled'] is not True:
            raise _Review('Estimator routing is disabled. Select the estimator manually.')
        # Use the actual assessment scope, not an inherited thread subject.
        families = pds_trade_terms.families(str(details.get('scope') or '').replace('-', ' '))
        specialty = 'Automatic Door' if 'Automatic Door' in families else families[0] if len(families) == 1 else ''
        specialist = config.get('specialties', {}).get(specialty)
        pool = [ident for ident in config['rotation'] if ident in eligible]
        last = data.get('document_routing_last')
        if last in pool:
            offset = pool.index(last) + 1
            pool = pool[offset:] + pool[:offset]
        if specialist in eligible:
            pool.insert(0, specialist)
        unavailable, visits = _commitments(req, data['jobs'], when)
    except _Review as exc:
        raise ValueError(str(exc)) from None
    except (OSError, HTTPException, TypeError, KeyError, AttributeError, ValueError, OverflowError) as exc:
        raise ValueError('Check estimator routing, staff availability and the PDS calendar with the office.') from exc
    if not pool:
        raise ValueError('Choose an active PDS estimator in document routing before scheduling.')

    # PDS stores start times but no reliable durations or drive times. Even a
    # different start time cannot establish a gap on a day with another stop.
    candidates = [eligible[key] for key in dict.fromkeys(pool)]
    for person in candidates:
        if _aliases(person).isdisjoint(unavailable | visits.keys()):
            match = specialty + ' specialist' if person['id'] == specialist else 'Estimator rotation'
            return dict(id=person['id'], name=person['name'], reason=match + ' · No other PDS stops, tasks or leave that day.')
    city = _city(details['address'])
    for person in candidates + [p for p in people if p['role'] in FIELD_ROLES]:
        ids = _aliases(person)
        stops = [stop for ident in ids for stop in visits.get(ident, ())]
        if (ids.isdisjoint(unavailable) and stops and all(time != clock for time, _ in stops)
                and any(_city(address) == city for _, address in stops)):
            raise ValueError(f"No clear estimator day. {person['name']} has a stop in {city.title()}. "
                             'Check visit duration and travel time before scheduling manually.')
    raise ValueError('No estimator has a clear day. Review visits, tentative plans, tasks and leave or offer another date.')
