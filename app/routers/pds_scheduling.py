"""PDS optional technician assignments and restricted personal work queue.

Assignments are tentative, may remain empty, and do not alter job status or date.
No distance/travel-time estimates are made from unverified addresses.
"""
from __future__ import annotations

from app.services.pds_roles import ACCOUNT_ROLES, FIELD_ROLES, can_view_prices, effective_role
from app.services.job_history import display_jobs, editor_fields
from app.services.pds_job_visibility import visible_jobs
from datetime import date
from uuid import UUID
from typing import Annotated, Literal
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, field_validator
from app.services.pds_visit_slot import instruction_lines, primary_visit, scheduled_visits, visit_slot

router = APIRouter(prefix='/pds-scheduling', tags=['pds-scheduling'])
DOOR_TYPES = ('Automatic Door', 'Man Door', 'Storefront Door', 'Herculite Door',
              'Roll Up', 'Glass', 'Roll/Swing Gate', 'Other')


EXPERIENCE_RATINGS = ('Overall experience', 'Troubleshooting', 'Installation', 'Hardware repair', 'Field measurements', 'Crew leadership')


def _identity(request: Request):
    user = getattr(request.state, 'auth_user', None)
    role = effective_role(str(getattr(request.state, 'auth_role', '') or ''))
    if not isinstance(user, dict) or role not in ACCOUNT_ROLES:
        raise HTTPException(403, 'PDS sign-in required')
    if request.session.get('active_platform') != 'pds':
        raise HTTPException(403, 'Select the PDS workspace')
    return user, role


def _admin(request: Request):
    _, role = _identity(request)
    if role != 'office_admin':
        raise HTTPException(403, 'PDS office administrator required')


def _dispatcher(request: Request):
    _, role = _identity(request)
    if not can_view_prices(request, role):
        raise HTTPException(403, 'PDS office access required for scheduling')


def _people(request: Request, *, include_unlinked=False):
    """Active staff from PDS employees and sign-in directory; no duplicate names.

    An office-only login without a separate employee row is still assignable.
    Avoid exposing credentials or other private login fields in the roster.
    """
    return active_people(request.app.state, include_unlinked=include_unlinked)


def active_people(stores, *, include_unlinked=False):
    raw_employees = stores.employees_store.list()
    if not isinstance(raw_employees, list):
        raise HTTPException(503, 'Employee directory unavailable')
    users_store = getattr(stores, 'users_store', None)
    users = users_store.list_users() if users_store else []
    if not isinstance(users, list):
        users = []
    roster = []
    inactive_identities = set()
    for item in raw_employees:
        if not isinstance(item, dict):
            continue
        active = item.get('active') is not False and str(item.get('status') or 'Active').strip().lower() == 'active'
        if not active:
            for value in (item.get('name'), item.get('email'), item.get('login_user_id')):
                if str(value or '').strip():inactive_identities.add(str(value).strip().casefold())
            continue
        role = str(item.get('role') or '').strip().lower()
        role = 'office_admin' if role == 'office admin' else effective_role(role)
        if role not in ACCOUNT_ROLES:
            continue
        row = {'id': str(item.get('id') or ''), 'name': str(item.get('name') or ''),
               'email': str(item.get('email') or ''), 'role': role,
               'login_user_id': str(item.get('login_user_id') or '')}
        if row['id'] and row['name']:
            roster.append(row)
    for user in users:
        if not isinstance(user, dict) or user.get('active') is False:
            continue
        role = effective_role(str(user.get('role') or '').strip().lower())
        if role not in ACCOUNT_ROLES:
            continue
        uid = str(user.get('id') or '').strip()
        mail = str(user.get('email') or '').strip()
        name = str(user.get('name') or user.get('username') or '').strip()
        if not uid or not name:
            continue
        if any(value.casefold() in inactive_identities for value in (uid, name, mail) if value):
            continue
        linked = [e for e in roster if uid in {e['id'], e.get('login_user_id')}]
        if not linked:
            unlinked = [e for e in roster if not e.get('login_user_id')]
            by_name = [e for e in unlinked if e['name'].casefold() == name.casefold()]
            by_email = [e for e in unlinked if mail and e['email'].casefold() == mail.casefold()]
            same_mail = [u for u in users if u.get('active') is not False and str(u.get('email') or '').strip().casefold()==mail.casefold()] if mail else []
            same_name = [u for u in users if u.get('active') is not False and str(u.get('name') or u.get('username') or '').strip().casefold()==name.casefold()]
            linked = by_name if len(by_name) == len(same_name) == 1 else by_email if len(same_mail) == 1 else []
        if len(linked) == 1:
            linked[0]['login_user_id'] = uid
            linked[0]['role'] = role
        elif not linked:
            roster.append({'id': uid, 'login_user_id': uid, 'name': name,
                           'email': mail, 'role': role})
    # New assignments should be limited to active sign-in accounts when the
    # login directory is present. Employee rows without a working login remain
    # in historical jobs, but are not offered as new scheduler choices.
    if users_store is not None:
        active_logins={str(u.get('id') or '') for u in users if isinstance(u,dict)
                       and u.get('active') is not False and u.get('id')}
        disabled={str(u.get(k) or "").strip().casefold() for u in users if isinstance(u,dict) and u.get("active") is False for k in ("name","email","username") if str(u.get(k) or "").strip()}
        roster=[entry for entry in roster if entry.get('login_user_id') in active_logins
                or (include_unlinked and not entry.get('login_user_id') and not disabled.intersection({entry['name'].strip().casefold(),entry['email'].strip().casefold()}))]
    return roster


def _person(request: Request, person_id: str):
    matches = [e for e in _people(request) if e['id'] == person_id]
    if len(matches) != 1:
        raise HTTPException(404, 'Active staff profile not found')
    return matches[0]


def visit_eligible(person):
    return " ".join(person["name"].casefold().split()) != "victoria williamson"


def visit_roster(request):
    return [p for p in _people(request) if visit_eligible(p)]


def _visit_person(request, person_id):
    person = _person(request, person_id)
    if not visit_eligible(person):
        raise HTTPException(422, "Choose a staff member available for visits.")
    return person


def _technician(request: Request, technician_id: str):
    person = next((p for p in _people(request,include_unlinked=True) if p['id']==technician_id),None)
    if not person:raise HTTPException(404,'Active employee not found')
    if person['role'] not in FIELD_ROLES:
        raise HTTPException(403, 'Skill ratings are only available for field staff')
    # Skill persistence requires the existing employee record, not a login-only row.
    record = next((e for e in request.app.state.employees_store.list()
                   if str(e.get('id') or '') == technician_id), None)
    if not isinstance(record, dict):
        raise HTTPException(409, 'Create the technician employee profile before rating skills')
    return record


def _current_employee_id(request: Request, user: dict):
    employees = _people(request)
    uid = str(user.get('id') or '').strip().casefold()
    mail = str(user.get('email') or '').strip().casefold()
    name = str(user.get('name') or user.get('username') or '').strip().casefold()
    for field, value in (('login_user_id', uid), ('email', mail), ('name', name)):
        if not value:
            continue
        matches = [e for e in employees if str(e.get(field) or '').strip().casefold() == value]
        if len(matches) == 1:
            return str(matches[0]['id'])
        if len(matches) > 1:
            raise HTTPException(409, 'Staff identity ambiguous; contact the office')
    raise HTTPException(403, 'Your employee profile is not linked to your login')


@router.get('/assignable-staff')
def assignable_staff(request: Request, field_only: bool = False, job_id: str = "", visits_only: bool = False):
    _dispatcher(request)
    people = visit_roster(request) if visits_only else _people(request)
    staff = [{"id": p["id"], "name": p["name"], "role": p["role"]}
             for p in people if not field_only or p["role"] in FIELD_ROLES]
    result = {"ok": True, "staff": staff}
    if not field_only and not visits_only:
        result["note"] = "Active PDS staff"
    elif job_id:
        job = request.app.state.calendar_store.get_job(job_id)
        if not job:
            raise HTTPException(404, "Job not found")
        assigned = set(primary_visit(job)["employee_ids"])
        assigned.update(job.get("planned_employee_ids") or [])
        assigned.add(job.get("planned_employee_id") or "")
        for visit in job.get("schedule_visits") or []:
            assigned.update(visit.get("employee_ids") or [])
        assigned.difference_update(p["id"] for p in staff)
        if assigned - {""}:
            users = getattr(request.app.state, "users_store", None)
            rows = (users.list_users() if users else []) + request.app.state.employees_store.list()
            result["previous_names"] = {p["id"]: p["name"] for p in rows
                                        if p.get("id") in assigned and p.get("name")}
    return result


class Assignment(BaseModel):
    lead_id: str = Field(default='', max_length=80)
    employee_ids: list[str] = Field(default_factory=list, max_length=30)
    technician_ids: list[str] = Field(default_factory=list, max_length=30)  # older clients
    tentative: bool = True


@router.put('/jobs/{job_id}/assignment')
def assign(job_id: str, payload: Assignment, request: Request):
    """Office-admin assignment; shared calendar visibility and job status unchanged."""
    _dispatcher(request)
    store = request.app.state.calendar_store
    job = store.get_job(job_id)
    if not isinstance(job, dict):
        raise HTTPException(404, 'Job not found')
    ids = payload.employee_ids if payload.employee_ids else payload.technician_ids
    if len(set(ids)) != len(ids):
        raise HTTPException(422, 'Duplicate employee IDs')
    for person_id in ids:
        if not person_id or len(person_id) > 80:
            raise HTTPException(422, 'Invalid employee ID')
        _visit_person(request, person_id)
    if payload.lead_id:
        _visit_person(request, payload.lead_id)  # office staff can coordinate sales leads too
        if payload.lead_id in ids:
            raise HTTPException(422, 'Assigned lead should not be listed twice')
    update = {'assigned_lead_id': payload.lead_id,
              'assigned_employee_ids': ids, 'assigned_technician_ids': [],
              'assignment_tentative': bool(payload.tentative)}
    saved = store.update_job(job_id, {**update, **editor_fields(request)})
    if (saved.get('assigned_lead_id', '') != payload.lead_id or
            saved.get('assigned_employee_ids', []) != ids):
        raise HTTPException(503, 'Assignment storage not enabled')
    return {'ok': True, 'job_id': job_id, 'assignment': update,
            'job_date_unchanged': str(saved.get('date') or '') == str(job.get('date') or ''),
            'status_unchanged': str(saved.get('status') or '') == str(job.get('status') or ''),
            'shared_calendar_unchanged': True}


class VisitPlan(BaseModel):
    employee_id: str = Field(default='', max_length=80)  # legacy single-person client
    employee_ids: list[str] = Field(default_factory=list, max_length=30)
    scheduled_date: str = Field(default='', max_length=10)
    scheduled_time: str = Field(default='', max_length=5)
    stop_order: int | None = Field(default=None,ge=1,le=99)
    update_to_schedule: bool = False


@router.put('/jobs/{job_id}/visit-plan')
def visit_plan(job_id: str, payload: VisitPlan, request: Request):
    """Store an optional future visit without changing the historical job date.

    The explicit Update to Schedule action atomically copies the planned date
    to the shared calendar, marks Scheduled and assigns the selected employee.
    No notifications or external messages are sent by this endpoint.
    """
    import re
    _dispatcher(request)
    store = request.app.state.calendar_store
    job = store.get_job(job_id)
    if not isinstance(job, dict) or str(job.get('id') or '') != job_id:
        raise HTTPException(404, 'PDS job not found')
    if str(job.get('source') or '').upper().startswith('LEGACY'):
        raise HTTPException(409, 'Historical jobs cannot be rescheduled here')
    employee_ids = [str(v).strip() for v in (payload.employee_ids if payload.employee_ids else ([payload.employee_id] if payload.employee_id else []))]
    if any(not v for v in employee_ids) or len(set(employee_ids)) != len(employee_ids):
        raise HTTPException(422, 'Choose unique employees')
    for identifier in employee_ids:
        _visit_person(request, identifier)
    employee_id = employee_ids[0] if employee_ids else ''
    visit_date = payload.scheduled_date.strip()
    visit_time = payload.scheduled_time.strip()
    if employee_id:
        _visit_person(request, employee_id)
    if visit_date:
        try:
            if date.fromisoformat(visit_date).isoformat() != visit_date:
                raise ValueError('Invalid date')
        except ValueError as exc:
            raise HTTPException(422, 'Scheduled date must be YYYY-MM-DD') from exc
    if visit_time and not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', visit_time):
        raise HTTPException(422, 'Scheduled time must be HH:MM')
    if payload.update_to_schedule and not (employee_ids and visit_date):
        raise HTTPException(422, 'Choose an employee and date before Update to Schedule')
    updates = {'planned_employee_id': employee_id,
               'planned_employee_ids': employee_ids,
               'scheduled_date': visit_date, 'scheduled_time': visit_time}
    order = str(payload.stop_order or '') if 'stop_order' in payload.model_fields_set else str(job.get('stop_order') or '')
    updates['stop_order']=order
    if payload.update_to_schedule:
        updates['published_stop_order']=order
        updates['published_visit_time'] = visit_time
    else:
        published=visit_slot(job)
        updates.setdefault('published_visit_time',published['visit_time'])
        updates.setdefault('published_stop_order',str(published['visit_order'] or ''))
    if payload.update_to_schedule:
        updates.update({'date': visit_date, 'status': 'Scheduled',
                        'assigned_employee_ids': employee_ids,
                        'assigned_lead_id': '', 'assigned_technician_ids': [], 'assignment_tentative': False})
    saved = store.update_job(job_id, {**updates, **editor_fields(request)})
    if (not isinstance(saved, dict) or
        any(str(saved.get(key) or '') != value for key, value in (
            ('planned_employee_id', employee_id), ('scheduled_date', visit_date),
            ('scheduled_time', visit_time)))):
        raise HTTPException(503, 'Visit plan not confirmed by saved job')
    if payload.update_to_schedule and (
        saved.get('status') != 'Scheduled' or saved.get('date') != visit_date or
        saved.get('assigned_employee_ids') != employee_ids):
        raise HTTPException(503, 'Schedule update not confirmed by saved job')
    return {'ok': True, 'job_id': job_id, 'updated_to_schedule': payload.update_to_schedule,
            'job_date': str(saved.get('date') or ''), 'status': saved.get('status'),
            'planned_employee_id': employee_id, 'planned_employee_ids': employee_ids,
            'assigned_employee_ids': saved.get('assigned_employee_ids') or [], 'scheduled_date': visit_date,
            'scheduled_time': visit_time, 'stop_order':order, 'assignment_confirmed': bool(payload.update_to_schedule)}


class VisitNotes(BaseModel):
    crew_note: str = Field(default="", max_length=600)
    technician_notes: dict[str, Annotated[str, Field(max_length=600)]] = Field(default_factory=dict, max_length=30)


class VisitSnapshot(VisitNotes):
    date: str
    employee_ids: list[str] = Field(max_length=30)
    time: str = Field(max_length=5)
    order: str = Field(max_length=2)


class VisitChange(VisitNotes):
    intake_identity: list[str] | None = Field(default=None,min_length=2,max_length=2)
    date: date
    employee_ids: list[str] | None = Field(default=None, max_length=30)
    time: str | None = Field(default=None, pattern=r"^(?:(?:[01]\d|2[0-3]):[0-5]\d)?$")
    order: int | None = Field(default=None, ge=1, le=99)
    expected: VisitSnapshot | None = None


class RouteOrder(BaseModel):
    day: date
    origin: tuple[str,str]
    destination: tuple[str,str]
    after: bool = False
    approval: str = Field(default="",pattern=r"^(?:[a-f0-9]{64})?$")


@router.post('/route-order')
def route_order(change: RouteOrder, request: Request):
    _dispatcher(request)
    try:
        return request.app.state.calendar_store.reorder_crew_route(change.day.isoformat(),change.origin,change.destination,
                         change.after,change.approval,editor_fields(request))
    except ValueError as exc:
        raise HTTPException(409,str(exc)) from exc


@router.put('/jobs/{job_id}/visits/{visit_id}')
def save_visit(job_id: str, visit_id: str, payload: VisitChange, request: Request):
    _dispatcher(request)
    if visit_id != 'primary':
        try:
            UUID(visit_id)
        except ValueError:
            raise HTTPException(422, 'Invalid visit reference')
    store = request.app.state.calendar_store
    job = store.get_job(job_id)
    if not job:
        raise HTTPException(404, 'Job not found')
    if str(job.get('source') or '').upper().startswith('LEGACY'):
        raise HTTPException(409, 'Historical jobs cannot be rescheduled here')
    current = next((v for v in [primary_visit(job), *job.get('schedule_visits', [])]
                    if v['id'] == visit_id), {})
    if visit_id == 'primary' and payload.expected is None:
        raise HTTPException(422, 'Current visit details are required')
    fields = {'date': payload.date.isoformat()}
    if payload.employee_ids is not None:
        ids = payload.employee_ids
        if len(set(ids)) != len(ids) or any(not value.strip() for value in ids):
            raise HTTPException(422, 'Choose unique employees')
        for employee_id in set(ids) - set(current.get('employee_ids', [])):
            _visit_person(request, employee_id)
        fields['employee_ids'] = ids
    note_keys = payload.model_fields_set & {"crew_note", "technician_notes"}
    if "crew_note" in note_keys:
        fields["crew_note"] = payload.crew_note.strip()
    if "technician_notes" in note_keys:
        ids = fields.get("employee_ids", current.get("employee_ids", []))
        if set(payload.technician_notes) - set(ids):
            raise HTTPException(422, "Individual instructions require a technician assigned to this visit.")
        fields["technician_notes"] = {key: note.strip() for key, note in payload.technician_notes.items() if note.strip()}
    if payload.time is not None:
        fields['time'] = payload.time
    if 'order' in payload.model_fields_set:
        fields['order'] = str(payload.order or '')
    expected = {**payload.expected.model_dump(exclude_unset=True), 'id': visit_id} if payload.expected else None
    if expected is not None:
        for key in note_keys:
            expected.setdefault(key, {} if key == "technician_notes" else "")
    try:
        saved = store.save_visit(job_id, visit_id, fields, expected, editor_fields(request),
                                 **({"intake_identity":payload.intake_identity} if payload.intake_identity is not None else {}))
    except KeyError as exc:
        raise HTTPException(404, 'Job not found') from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {'ok': True, 'job': display_jobs(request, [saved])[0], 'visit_id': visit_id}


class Skills(BaseModel):
    revision:int|None=Field(default=None,ge=0)
    ratings: dict[str, int] = Field(default_factory=dict)
    preferences: list[str] = Field(default_factory=list, max_length=20)
    can_lead_crew: bool = False
    crew_preference: Literal["flexible","solo_preferred","partner_required"] = "flexible"
    dispatch_priority: Literal["standard","first","preferred"] = "standard"
    partner_id: str = Field(default="",max_length=100)


@router.put('/technicians/{technician_id}/skills')
def save_skills(technician_id: str, payload: Skills, request: Request):
    _admin(request)
    employee = _technician(request, technician_id)
    if any(k not in DOOR_TYPES + EXPERIENCE_RATINGS or isinstance(v, bool) or v < 1 or v > 10
           for k, v in payload.ratings.items()):
        raise HTTPException(422, 'Use recognized skills and integer ratings 1–10')
    if any(not isinstance(v, str) or len(v) > 100 for v in payload.preferences):
        raise HTTPException(422, 'Invalid scheduling preference')
    profile = {'ratings': payload.ratings, 'preferences': payload.preferences,
               'can_lead_crew': payload.can_lead_crew}
    if payload.partner_id and (payload.partner_id==technician_id or not any(
            p['id']==payload.partner_id and p['role'] in FIELD_ROLES for p in _people(request,include_unlinked=True))):
        raise HTTPException(422,"Choose a different active field employee as the preferred partner.")
    for key in ("dispatch_priority","crew_preference","partner_id"):
        if key in payload.model_fields_set:
            profile[key]=getattr(payload,key)
        elif key in (employee.get("scheduling_profile") or {}):
            profile[key]=employee["scheduling_profile"][key]
    from app.services import pds_crew_profiles
    return pds_crew_profiles.write(request,technician_id,profile,payload.revision)



@router.get('/technicians/{technician_id}/skills')
def read_skills(technician_id: str, request: Request):
    _admin(request)
    row = _technician(request, technician_id)
    from app.services import pds_crew_profiles
    people=[p for p in _people(request,include_unlinked=True) if p['role'] in FIELD_ROLES]
    profile=pds_crew_profiles.profiles(people,[row], request.app.state).get(technician_id,{})
    return {'revision':pds_crew_profiles.journal(row)[-1]['revision'],'technician_id':technician_id,'profile':{'ratings':{},'preferences':[],'can_lead_crew':False,**profile},
            'partners':[{'id':p['id'],'name':p['name']} for p in people if p['id']!=technician_id],
            'rating_categories': list(EXPERIENCE_RATINGS + DOOR_TYPES), 'unrated_means_unknown': True}


@router.get('/week')
def office_week(request: Request, start: str):
    """Authorized PDS office board, with a bounded seven-day, read-only record view."""
    from datetime import timedelta
    _dispatcher(request)
    try:
        monday = date.fromisoformat(start)
        if monday.weekday() != 0 or monday.isoformat() != start:
            raise ValueError('Expected Monday')
    except ValueError as exc:
        raise HTTPException(422, 'Week start must be a Monday in YYYY-MM-DD format') from exc
    end = monday + timedelta(days=7)
    staff = _people(request,include_unlinked=True)
    linked={key for p in staff for key in (p['id'],p.get('login_user_id')) if p.get('login_user_id') or getattr(request.app.state,'users_store',None) is None}
    names = {key: person['name'] for person in staff for key in (person['id'], person.get('login_user_id')) if key}
    jobs = request.app.state.calendar_store.list_jobs()
    if not isinstance(jobs, list):
        raise HTTPException(503, 'PDS dispatch data unavailable')
    output=[]
    for job in scheduled_visits(jobs, calendar_only=True):
        if not isinstance(job, dict) or not job.get('id'):
            continue
        if str(job.get('source') or '').upper().startswith('LEGACY'):
            continue
        day = str(job.get('date') or '')
        planned = str(job.get('scheduled_date') or '')
        if not any(monday.isoformat() <= value < end.isoformat() for value in (day, planned)):
            continue
        ids = primary_visit(job)['employee_ids']
        output.append({
            'id':str(job['id']), 'visit_id':job['visit_id'], 'visit_snapshot':primary_visit(job), 'job_number':str(job.get('job_number') or ''),
            'customer':str(job.get('customer') or '')[:160], 'address':str(job.get('address') or '')[:300],
            'date':day, 'status':str(job.get('status') or ''),
            'scheduled_date':planned, 'scheduled_time':str(job.get('scheduled_time') or ''),
            'stop_order':str(job.get('stop_order') or ''), **visit_slot(job),
            'planned_employee_id':str(job.get('planned_employee_id') or ''),
            'planned_employee_ids':job.get('planned_employee_ids') or [],
            'assigned_employee_ids':[str(v) for v in ids],
            'assigned_names':[names[str(i)] for i in ids if str(i) in names and (i in linked or i in (job.get('planned_employee_ids') or []))],
        })
    output.sort(key=lambda row:(row['date'],row['visit_sort'],row['job_number']))
    return {'ok':True,'week_start':start,'jobs':output,'count':len(output),'read_only':True}


@router.get('/my-jobs')
def my_jobs(request: Request, day: str = '', pending_only: bool = False):
    """Only assigned tickets for the signed-in staff member, including sales leads."""
    user, role = _identity(request)
    if role not in ACCOUNT_ROLES:
        raise HTTPException(403, 'Staff access required')
    employee_id = _current_employee_id(request, user)
    if day:
        try:
            date.fromisoformat(day)
        except ValueError:
            raise HTTPException(422, 'Date must be YYYY-MM-DD')
    jobs = request.app.state.calendar_store.list_jobs()
    from app.services import pds_visit_paperwork as forms
    from app.services.pds_sick_leave import office_today
    ids, names = forms.identities(user, _person(request, employee_id)) if pending_only else ({employee_id}, set())
    today = office_today().isoformat() if pending_only else ""
    found = []
    for job in scheduled_visits(jobs, calendar_only=bool(day) or pending_only):
        if not isinstance(job, dict):
            continue
        assigned = list(dict.fromkeys((job.get('assigned_employee_ids') or []) + (job.get('assigned_technician_ids') or [])))
        if not ids.intersection([*assigned, job.get('assigned_lead_id')]):
            continue
        if day and str(job.get('date') or '') != day:
            continue
        if str(job.get('status') or '').lower() in ('cancelled', 'canceled'):
            continue
        if pending_only and (str(job.get("date") or "") < today or
                             forms.has_form(job, job.get("date"), forms.required_kind(job, job["visit_id"], job["date"], ids), ids, names)):
            continue
        # Allowlist keeps private office notes and other customers' records out.
        found.append({k: str(job.get(k) or '')[:200] for k in
                      ('id', 'visit_id', 'job_number', 'date', 'scheduled_date', 'scheduled_time', 'customer', 'address', 'status', 'contact')})
        published=visit_slot(job)
        found[-1].update(published,scheduled_date=found[-1]['date'],scheduled_time=published['visit_time'])
        found[-1]['instructions'] = instruction_lines(job, employee_id)
        found[-1]['tentative'] = bool(job.get('assignment_tentative', True))
    found.sort(key=lambda j: (j['date'],j['visit_sort'], j['job_number']))
    return {'ok': True, 'jobs': visible_jobs(request, found), 'count': len(found),
            'order_type': 'date_stop_order_time_job_number',
            'note': 'Assignments are tentative and may change; all jobs remain on the shared calendar'}


class DispatchRanking(BaseModel):
    ranked: list[str] = Field(max_length=3)
    previous: list[str] = Field(max_length=3)
    crew_size:int|None=Field(default=None,ge=1,le=99)
    previous_size:int|None=Field(default=None,ge=1,le=99)


@router.get('/dispatch-ranks-roster')
def preference_roster(request:Request):
    from app.services.pds_dispatch_ranks import roster
    return {'roster':roster(request),'ranked':[],'crew_size':1}


@router.get('/dispatch-ranks/day/{day}')
def rank_day(day: date,request: Request):
    from app.services.pds_dispatch_ranks import suggest
    return {'items':suggest(request,day.isoformat())}


@router.get('/dispatch-ranks/{job_id}')
def read_rank(job_id: str,request: Request):
    from app.services.pds_dispatch_ranks import preferences
    return preferences(request,job_id)


@router.put('/dispatch-ranks/{job_id}')
def write_rank(job_id: str,payload: DispatchRanking,request: Request):
    from app.services.pds_dispatch_ranks import save
    return save(request,job_id,payload.ranked,payload.previous,payload.crew_size,payload.previous_size)


class WeekChoice(BaseModel):
    job: str
    day: date
    staff: list[str] = Field(min_length=1,max_length=30)


class WeekApproval(BaseModel):
    flex_count:int=Field(default=2,ge=0,le=2)
    revision: str
    rows: list[WeekChoice] = Field(min_length=1,max_length=500)


@router.get('/week-proposal')
def week_proposal(request: Request, next_week: bool = True, flex_count:int|None=None):
    from datetime import timedelta
    from app.services import pds_week_planner as planner
    _dispatcher(request)
    today=planner.office_today()
    monday=today+timedelta(days=(7 if next_week else 0)-today.weekday())
    if flex_count not in (None,0,1,2):raise HTTPException(422,'Choose zero, one or two flexible stops.')
    return {**planner.build(request,monday,request.app.state.calendar_store.list_jobs(),flex_count),'start':monday}


@router.post('/week-proposal/{start}')
def save_week_proposal(request: Request,start: date,payload: WeekApproval):
    from app.services import pds_week_planner as planner
    _dispatcher(request)
    return request.app.state.calendar_store.approve_week(
        lambda jobs:planner.build(request,start,jobs,payload.flex_count),payload,editor_fields(request))


from app.services import pds_operations_settings as operations


class OperationsUpdate(BaseModel):
    revision: int = Field(ge=0)
    rules: operations.Rules


@router.get('/operations-settings')
def operations_settings(request: Request):
    _admin(request)
    return operations.read(request)


@router.put('/operations-settings')
def update_operations_settings(request: Request, payload: OperationsUpdate):
    _admin(request)
    return operations.save(request,payload.revision,payload.rules)


class Revert(BaseModel):
    revision:int=Field(ge=0)
    restore:int=Field(ge=0)


@router.get('/operations-settings/history')
def operations_history(request: Request):
    _admin(request)
    return {"items":operations.revisions.history(request,"operations")}


@router.post('/operations-settings/revert')
def revert_operations(request: Request,payload: Revert):
    _admin(request)
    version,data=operations.revisions.store(request,"operations",payload.revision,None,operations.Rules().model_dump(),payload.restore)
    return {"revision":version,"rules":data}


@router.get('/operations-settings/history/{number}')
def preview_operations_revision(request:Request,number:int):
    _admin(request)
    return {"data":operations.revisions.at(request,"operations",number,operations.Rules().model_dump())}


from uuid import UUID


class EmployeeIntake(BaseModel):
    request_id:UUID
    username:str=Field(min_length=1,max_length=160)
    name:str=Field(min_length=1,max_length=160)
    role:Literal["tech","office","office_admin"]
    password:str=Field(min_length=1,max_length=500)
    pin:str=Field(min_length=4,max_length=4)
    email:str=Field(default="",max_length=320)
    phone:str=Field(default="",max_length=80)
    address:str=Field(default="",max_length=400)

    @field_validator("role", mode="before")
    @classmethod
    def _field_alias(cls, value):
        return effective_role(value)


@router.post('/employee-intake')
def provision_employee(request:Request,payload:EmployeeIntake):
    from app.services.pds_staff_intake import provision
    _admin(request)
    return provision(request,payload)

@router.get('/technicians/{person}/skills/history')
def crew_history(person:str,request:Request):
    from app.services.pds_crew_profiles import journal
    _admin(request)
    return {"items":[{k:v for k,v in row.items() if k!="profile"} for row in reversed(journal(_technician(request,person)))]}


@router.get('/technicians/{person}/skills/history/{number}')
def crew_version(person:str,number:int,request:Request):
    from app.services.pds_crew_profiles import revision
    _admin(request)
    return {"data":revision(_technician(request,person),number)}


@router.post('/technicians/{person}/skills/revert')
def revert_crew(person:str,request:Request,payload:Revert):
    from app.services import pds_crew_profiles
    _admin(request)
    _technician(request,person)
    return pds_crew_profiles.write(request,person,None,payload.revision,payload.restore)


@router.get('/approved-weeks')
def scheduled_history(request:Request):
    _dispatcher(request)
    return {"items":request.app.state.calendar_store.week_approvals()}


@router.post('/approved-weeks/{ident}/restore')
def undo_week(request:Request,ident:str):
    from app.services.pds_week_planner import office_today
    _dispatcher(request)
    return request.app.state.calendar_store.undo_week(ident,editor_fields(request),office_today())
