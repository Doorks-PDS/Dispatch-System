"""Staff visibility into customer portal access, without creating customer sessions."""

import time
from fastapi import HTTPException

from app.services import pds_customer_portal as portal


def overview(request):
    now = int(time.time())
    customers = {r["id"]: r["company_name"] for r in request.app.state.crm_store.list_customers()}
    with portal.db(request) as db:
        total, recent = db.execute(
            "SELECT COUNT(*), COUNT(CASE WHEN first_verified >= ? THEN 1 END) FROM verified_mailboxes",
            (now - 30 * 86400,),
        ).fetchone()
        pending = db.execute(
            "SELECT COUNT(*) FROM requests WHERE kind='reschedule' AND status='Awaiting office review'"
        ).fetchone()[0]
        select = """SELECT v.customer AS customer_id,v.email,v.first_verified,v.last_verified,v.sign_ins,
                    EXISTS(SELECT 1 FROM paused_access p WHERE p.customer=v.customer AND p.email=v.email) AS paused
                    FROM verified_mailboxes v """

        def named(rows):
            return [
                dict(row, company=customers.get(row["customer_id"], "Archived customer")) for row in rows
            ]

        new = named(db.execute(select + "ORDER BY first_verified DESC,customer_id,email LIMIT 30"))
        active = named(db.execute(select + "ORDER BY last_verified DESC,customer_id,email LIMIT 30"))
        paused = named(
            db.execute(
                "SELECT p.customer AS customer_id,p.email,1 AS paused,v.first_verified,v.last_verified "
                "FROM paused_access p LEFT JOIN verified_mailboxes v ON p.customer=v.customer AND p.email=v.email "
                "ORDER BY p.email,p.customer LIMIT 100"
            )
        )
        activity = named(
            db.execute(
                "SELECT customer AS customer_id,email,created,actor,action FROM office_history ORDER BY id DESC LIMIT 20"
            )
        )
    base = portal.origin()
    return dict(
        public_url=base + "/pds-portal" if base else "",
        verified=total,
        new_30d=recent,
        pending_changes=pending,
        newest=new,
        recent=active,
        paused=paused,
        activity=activity,
        can_manage=request.state.auth_role == "office_admin",
    )


def mailbox(value):
    email = value.strip().casefold()
    if not portal.EMAIL.fullmatch(email):
        raise HTTPException(422, "Enter a valid contact email.")
    return email


def lookup(request, raw_email):
    email = mailbox(raw_email)
    accounts = portal.eligible_accounts(request, email)
    with portal.db(request) as db:
        paused = {r[0] for r in db.execute("SELECT customer FROM paused_access WHERE email=?", (email,))}
        visits = {
            r["customer"]: dict(r)
            for r in db.execute(
                "SELECT customer,first_verified,last_verified,sign_ins FROM verified_mailboxes WHERE email=?",
                (email,),
            )
        }
    return {
        "items": [
            dict(
                customer_id=cid,
                company=c["company_name"],
                email=email,
                paused=cid in paused,
                first_verified=visits.get(cid, {}).get("first_verified"),
                last_verified=visits.get(cid, {}).get("last_verified"),
            )
            for cid, c in sorted(accounts.items(), key=lambda row: row[1]["company_name"].casefold())
        ]
    }


def log(db, request, action, cid, email):
    user = request.state.auth_user
    db.execute(
        "INSERT INTO office_history(created,actor,action,customer,email) VALUES(?,?,?,?,?)",
        (int(time.time()), str(user.get("username") or user["id"]), action, cid, email),
    )


def set_access(request, payload):
    email, cid = mailbox(payload.email), payload.customer_id
    eligible = cid in portal.eligible_accounts(request, email)
    with portal.db(request) as db:
        db.execute("BEGIN IMMEDIATE")
        existing = bool(
            db.execute("SELECT 1 FROM paused_access WHERE customer=? AND email=?", (cid, email)).fetchone()
        )
        if not existing and not eligible:
            raise HTTPException(404, "That mailbox has no portal access for this customer.")
        if existing != payload.paused:
            if payload.paused:
                db.execute("INSERT INTO paused_access VALUES(?,?)", (cid, email))
                db.execute("DELETE FROM sessions WHERE customer=? AND email=?", (cid, email))
                db.execute("DELETE FROM challenges WHERE customer=? AND email=?", (cid, email))
            else:
                db.execute("DELETE FROM paused_access WHERE customer=? AND email=?", (cid, email))
            log(db, request, "Paused access" if payload.paused else "Restored access", cid, email)
    return dict(paused=payload.paused)


def preview(request, payload):
    email, cid = mailbox(payload.email), payload.customer_id
    customer = portal.memberships(request, email).get(cid)
    if not customer:
        raise HTTPException(404, "No active portal access for that customer and mailbox.")
    # The customer-facing record filter is the single source of truth for both views.
    jobs, docs, requests = portal.records(request, dict(email=email, cid=cid, customer=customer))
    with portal.db(request) as db:
        log(db, request, "Viewed read-only preview", cid, email)
    readable = ("kind", "number", "address", "job_number", "balance", "as_of", "payments")
    documents = [{k: row[k] for k in readable if k in row} for row, _ in docs.values()]
    return dict(
        company=customer["company_name"], email=email, jobs=jobs, documents=documents, requests=requests
    )
