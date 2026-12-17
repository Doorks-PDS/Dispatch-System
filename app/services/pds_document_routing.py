"""PDS document ownership. The routing cursor and the job commit together."""
from fastapi import HTTPException
from app.services.pds_roles import OFFICE_ROLES, can_view_prices
from app.services.pds_quote_followup import invoice_owner, review_documents

FIELDS = {"estimate": "quote_assigned_to", "invoice": "invoice_assigned_to"}


def eligible(people):
    return [p for p in people if p["role"] in OFFICE_ROLES and p.get("login_user_id")]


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
    roster = eligible(people)
    rules = data.get("document_routing") or defaults(roster)
    if not rules["enabled"]:
        return False
    active = {p["id"]: p for p in roster}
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
        route(data, job, roster())


def personal_board(request, board, people, jobs):
    from app.routers.pds_personal_paperwork import active_owner
    from app.routers.pds_scheduling import _current_employee_id
    if not can_view_prices(request):
        raise HTTPException(403, "PDS office access required.")
    user = request.state.auth_user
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
