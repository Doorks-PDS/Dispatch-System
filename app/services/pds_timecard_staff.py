"""Resolve the employee who worked a PDS shift separately from the user entering it."""
from app.services.pds_roles import FIELD_ROLES
from fastapi import HTTPException
from app.routers.pds_scheduling import _people, _current_employee_id


def field_staff(request, *, include_unlinked=False):
    return [p for p in _people(request, include_unlinked=include_unlinked) if p["role"] in FIELD_ROLES
            and (include_unlinked or p.get("login_user_id"))]


def resolve(request, employee_id="", name=""):
    role = request.state.auth_role
    if role in FIELD_ROLES:
        own_id = _current_employee_id(request, request.state.auth_user)
        if employee_id and employee_id != own_id:
            raise HTTPException(403, "You can only file your own timecard.")
        employee_id = own_id
    elif role not in {"office", "office_admin"}:
        raise HTTPException(403, "PDS staff access required.")
    staff = field_staff(request)
    if employee_id:
        matches = [p for p in staff if p["id"] == employee_id]
    else:
        matches = [p for p in staff if p["name"].casefold() == name.strip().casefold()]
    if len(matches) != 1:
        raise HTTPException(422, "Select an active technician, lead or hybrid employee for this timecard.")
    return matches[0]


def entry_fields(request, person):
    actor = request.state.auth_user
    return {"employee_id": person["id"], "technician_name": person["name"],
            "entered_by_user_id": actor["id"], "entered_by_name": actor.get("name") or actor.get("username", "")}
