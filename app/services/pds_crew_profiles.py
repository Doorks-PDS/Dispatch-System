"""Resolve private company crew defaults against the active roster, then apply saved employee choices."""
import json
import os


def company_defaults(people):
    raw = os.getenv("PDS_CREW_DEFAULTS", "")
    if not raw:
        return {}
    try:
        settings=json.loads(raw)
    except ValueError:
        import logging
        logging.getLogger(__name__).warning("Invalid company crew defaults. Using saved employee profiles.")
        return {}
    if not isinstance(settings,list):
        return {}

    def resolve(names):
        aliases = {name.strip().casefold() for name in names if isinstance(name,str) and name.strip()} if isinstance(names,list) else set()
        matches = [p["id"] for p in people if p["name"].casefold() in aliases
                   or (p["name"].split() or [""])[0].casefold() in aliases]
        return matches[0] if len(matches) == 1 else None

    defaults = {}
    for entry in settings:
        if not isinstance(entry,dict):continue
        uid = resolve(entry.get("names",[]))
        if not uid:
            continue
        partner = resolve(entry.get("partner", []))
        defaults[uid] = {"crew_preference": entry.get("crew_preference", "flexible"),
                         "dispatch_priority": entry.get("dispatch_priority", "standard"),
                         "partner_id": partner or ""}
        if type(entry.get("can_lead_crew")) is bool:
            defaults[uid]["can_lead_crew"]=entry["can_lead_crew"]
    return defaults


def profiles(people, employees, stores=None):
    defaults = company_defaults(people)
    saved = {p["id"]: p.get("scheduling_profile") or {} for p in employees}
    # A job title used to imply crew leadership. Preserve that default for
    # existing staff only. Current company and employee rules always win.
    def prior(attr):
        read = getattr(getattr(stores, attr, None), "former_crew_leads", None)
        return read() if read else set()
    by_employee = prior("employees_store")
    by_user = prior("users_store")
    result = {}
    for p in people:
        ident = p["id"]
        profile = {**defaults.get(ident, {}), **saved.get(ident, {})}
        if (ident in by_employee or p.get("login_user_id") in by_user or
                p.get("role") in {"lead", "hybrid"}):
            profile.setdefault("can_lead_crew", True)
        result[ident] = profile
    return result


def may_lead(profile):
    return profile.get("can_lead_crew") is not False and profile.get("crew_preference") != "partner_required"


def journal(employee):
    return employee.get("crew_revisions") or [dict(revision=0,actor="Original profile",saved_at="",profile=employee.get("scheduling_profile") or {})]


def revision(employee,number):
    from fastapi import HTTPException
    found=next((v for v in journal(employee) if v["revision"]==number),None)
    if not found:
        raise HTTPException(404,"Crew profile version unavailable.")
    return found["profile"]


def write(request,person,profile,expected=None,restore=None):
    from datetime import datetime,timezone
    from fastapi import HTTPException
    from app.services.file_transaction import file_transaction
    from contextlib import nullcontext
    store=request.app.state.employees_store
    with (file_transaction(store.path) if hasattr(store,"path") else nullcontext()):
        employee=next((v for v in store.list() if v.get("id")==person),None)
        if not employee:
            raise HTTPException(404,"Employee unavailable.")
        history=journal(employee)
        current=history[-1]["revision"]
        if expected is not None and expected!=current:
            raise HTTPException(409,"The crew profile changed. Reopen the employee before saving.")
        if restore is not None:
            profile=revision(employee,restore)
        actor=request.state.auth_user
        history=[*history,dict(revision=current+1,actor=actor.get("name") or actor["id"],saved_at=datetime.now(timezone.utc).isoformat(),
                               restored_from=restore,profile=profile)]
        saved=store.update(person,{"scheduling_profile":profile,"crew_revisions":history})
        if not saved or saved.get("scheduling_profile")!=profile:
            raise HTTPException(503,"Crew profile storage unavailable.")
    return {"ok":True,"technician_id":person,"profile":profile,"revision":current+1}
