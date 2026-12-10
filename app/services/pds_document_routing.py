"""PDS document ownership. The routing cursor and the job commit together."""
from app.services.file_transaction import file_transaction
from app.services.pds_quote_followup import invoice_owner, review_documents

FIELDS = {"estimate": "quote_assigned_to", "invoice": "invoice_assigned_to"}
ROLES = {"office_admin", "office", "hybrid", "lead"}


def eligible(people):
    return [p for p in people if p["role"] in ROLES and p.get("login_user_id")]


def defaults(people):
    def unique(*names):
        matches = [p["id"] for p in people if p["name"].strip().casefold() in names]
        return matches[0] if len(matches) == 1 else ""
    nick = unique("nicholas serrano", "nick serrano")
    dave = unique("dave cresswell", "david cresswell")
    return {"enabled": True, "invoice_owner": unique("jason brewster"),
            "specialties": {door: owner for door, owner in
                (("Automatic Door", nick), ("Roll Up", dave)) if owner},
            "rotation": [owner for owner in (nick, dave) if owner], "revision": 0}


def owner(job, kind):
    return invoice_owner(job) if kind == "invoice" else job.get(FIELDS[kind], "")


def route(data, job, people, kinds=None):
    """Fill unowned work. A specific door can refine a provisional rotating assignment."""
    if job.get("platform") not in (None, "", "pds"):
        return False
    rules = data.get("document_routing") or defaults(people)
    if not rules["enabled"]:
        return False
    active = {p["id"]: p for p in people}
    changed = False
    meta = job.get("document_routing", {})
    for kind in (review_documents(job) if kinds is None else kinds):
        before = meta.get(kind, {})
        existing = owner(job, kind)
        provisional = before.get("source") == "rotation" and existing == before.get("value") and kind == "estimate"
        if before.get("source") == "manual" or (existing and not provisional):
            continue
        if kind == "invoice":
            target, source = rules["invoice_owner"], "invoice"
        else:
            forms = job.get("completion_forms") or []
            doors = {f.get("door_type") for f in forms if isinstance(f, dict) and f.get("door_type")}
            if not doors:
                doors = {job.get("door_type") or job.get("job_type")}
            picks = {rules["specialties"].get(d) for d in doors} - {None, ""}
            target = next(iter(picks)) if len(picks) == 1 else ""
            source = "specialty"
            if target not in active:
                if provisional:
                    continue
                pool = [p for p in rules["rotation"] if p in active]
                if not pool:
                    continue
                last = data.get("document_routing_last")
                target = pool[(pool.index(last)+1) % len(pool)] if last in pool else pool[0]
                data["document_routing_last"] = target
                source = "rotation"
        if target not in active:
            continue
        who = active[target]
        value = who["name"] if sum(p["name"].casefold() == who["name"].casefold() for p in people) == 1 else target
        job[FIELDS[kind]] = value
        meta[kind] = {"source": source, "id": target, "value": value}
        job["document_routing"] = meta
        changed = True
    return changed


def route_job(store, data, job):
    roster = getattr(store, "routing_staff", None)
    if roster and review_documents(job):
        route(data, job, eligible(roster()))


def authorize_personal_write(request, job_id, kind):
    from fastapi import HTTPException
    from app.routers.pds_scheduling import _people, _current_employee_id
    from app.routers.pds_personal_paperwork import active_owner
    job = request.app.state.calendar_store.get_job(job_id) or {}
    if active_owner(owner(job, kind), _people(request)) != _current_employee_id(request,request.state.auth_user):
        raise HTTPException(403,"This document is assigned to another employee.")


def claim_field_work(request, job_id, kind):
    """Only an authenticated field author can take an automatic assignment on save."""
    if not job_id or getattr(request.state, "auth_role", "") not in {"lead","hybrid"} or request.session.get("active_platform") != "pds":
        return
    from app.routers.pds_scheduling import _people
    people = eligible(_people(request))
    user = request.state.auth_user
    person = next((p for p in people if user.get("id") in (p["id"],p["login_user_id"])), None)
    if not person:
        return
    store = request.app.state.calendar_store
    with file_transaction(store.path):
        data = store._load()
        job = next((j for j in data["jobs"] if j.get("id") == job_id), None)
        if not job or job.get("platform") not in ("pds", "", None):
            return
        meta = job.get("document_routing", {}).get(kind, {})
        if meta.get("source") not in {"rotation","invoice","specialty"} or owner(job,kind) != meta.get("value"):
            return
        store.update_job(job_id, {FIELDS[kind]:person["name"] if sum(p["name"].casefold()==person["name"].casefold() for p in people)==1 else person["id"],
                                  "_manual_document_owner":kind, "last_modified_by":user.get("id","")})


def personal_board(request, board, people, jobs):
    from app.routers.pds_personal_paperwork import active_owner
    from app.routers.pds_scheduling import _current_employee_id
    user = request.state.auth_user
    from fastapi import HTTPException
    try:
        me = _current_employee_id(request, user)
    except HTTPException as error:
        if error.status_code not in (403,409):
            raise
        # A missing or ambiguous employee profile can only see its login-owned drafts.
        me = ''
    aliases = {a for a in (me.casefold(), str(user["id"]).casefold()) if a}
    for p in people:
        if p["id"] == me and active_owner(p["name"], people) == me:
            aliases.add(p["name"].strip().casefold())
    def visible(row):
        if row.get("kind") not in FIELDS:
            return False
        if me and active_owner(owner(jobs.get(row.get("job_id"), {}), row["kind"]),people) == me:
            return True
        if row.get("created_by_id"):
            return str(row["created_by_id"]).casefold() == str(user["id"]).casefold()
        author = row.get("created_by") or (row.get("prepared_by") if row.get("number") else "")
        return str(author or "").strip().casefold() in aliases
    return {**board, "rows":[r for r in board["rows"] if visible(r)],
            "other_drafts":[r for r in board.get("other_drafts",[]) if visible(r)]}
