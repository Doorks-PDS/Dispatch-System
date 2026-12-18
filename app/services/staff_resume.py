"""Reopen one idle, previously authenticated staff tab with its original staff PIN.

The tab keeps a random proof only in memory. The signed browser cookie holds
a separate session id. Neither can unlock a different session or extend the
original sign-in deadline. Accounting and other secondary grants are discarded.
"""
from hashlib import sha256
import secrets
import time

from fastapi import HTTPException
from app.services import login_guard, staff_sessions
from app.services.file_transaction import file_transaction
from app.services.user_store import verify_password

SIGN_IN = "Please sign in with your password to continue."


def _hash(value):
    return sha256(value.encode("utf-8")).hexdigest()


def _stamp(user):
    return _hash(staff_sessions.credential_stamp(user) + ":" + str(user.get("resume_revision") or ""))


def _prepare(db):
    db.execute("""CREATE TABLE IF NOT EXISTS staff_tabs (
        proof TEXT PRIMARY KEY, family TEXT NOT NULL, staff_id TEXT NOT NULL,
        platform TEXT NOT NULL, role TEXT NOT NULL, credential TEXT NOT NULL,
        started INTEGER NOT NULL)""")
    db.execute("DELETE FROM staff_tabs WHERE started <= ?", (int(time.time()) - staff_sessions.LIFETIME,))


def forget(request):
    session = request.session
    family = session.get("staff_device") or session.get("staff_locked")
    if family:
        with login_guard._db(request) as db:
            _prepare(db)
            db.execute("DELETE FROM staff_tabs WHERE family=?", (_hash(family),))


def bind(request, user_id, platform):
    user = getattr(request.state, "auth_user", None)
    session = request.session
    if not user or user.get("id") != user_id or session.get("active_platform") != platform:
        raise HTTPException(401, SIGN_IN)
    if platform not in ("pds","sdc") or (platform == "sdc" and user["role"] != "office_admin"):
        raise HTTPException(401, SIGN_IN)
    raw = request.app.state.users_store.get_by_id(user_id)
    if not staff_sessions.valid(session,raw) or not raw.get("pin_hash") or raw["role"] != user["role"]:
        raise HTTPException(401, SIGN_IN)
    # Sessions established before the upgrade have no device id yet.
    if not session.get("staff_device"):
        session["staff_device"] = secrets.token_urlsafe(24)
    proof = secrets.token_urlsafe(32)
    family = _hash(session["staff_device"])
    with login_guard._db(request) as db:
        _prepare(db)
        db.execute("BEGIN IMMEDIATE")
        db.execute("""DELETE FROM staff_tabs WHERE rowid IN (
            SELECT rowid FROM staff_tabs WHERE family=? ORDER BY rowid DESC LIMIT -1 OFFSET 31)""",(family,))
        db.execute("INSERT INTO staff_tabs VALUES(?,?,?,?,?,?,?)",
                   (_hash(proof),family,user_id,platform,raw["role"],_stamp(raw),session["staff_started_at"]))
    return {"proof":proof, "check_after":staff_sessions.check_after(session)}


def resume(request, proof, pin):
    session = request.session
    family = session.get("staff_locked")
    if not family or session.get("user_id") or session.get("pending_user_id") or len(proof) != 43:
        raise HTTPException(401, SIGN_IN)
    store = request.app.state.users_store
    # Serialize PIN attempts and recheck the credential under the account writer's lock.
    with file_transaction(store.path):
        with login_guard._db(request) as db:
            _prepare(db)
            entry = db.execute("""SELECT staff_id,platform,role,credential,started FROM staff_tabs
                    WHERE proof=? AND family=?""",(_hash(proof), _hash(family))).fetchone()
        if not entry:
            raise HTTPException(401, SIGN_IN)
        uid,platform,role,stamp,started = entry
        raw = store.get_by_id(uid)
        if (not raw or not raw.get("active",True) or not raw.get("pin_hash")
                or not secrets.compare_digest(_stamp(raw),stamp)
                or raw.get("role") != role or session.get("staff_locked_platform") != platform
                or not 0 <= time.time()-started < staff_sessions.LIFETIME):
            raise HTTPException(401, SIGN_IN)
        login_guard.check(request,raw["username"])
        login_guard.check(request,uid,"pin")
        if pin is None:
            return {"pin_only": True}
        if len(pin)!=4 or not pin.isascii() or not pin.isdigit() or not verify_password(pin,raw["pin_hash"]):
            login_guard.failure(request,uid,"pin")
            raise HTTPException(401,"Invalid PIN")
        # If another tab signed out or resumed during verification, require a fresh check.
        with login_guard._db(request) as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("DELETE FROM staff_tabs WHERE proof=? AND family=?",(_hash(proof),_hash(family))).rowcount!=1:
                raise HTTPException(401, SIGN_IN)
            db.execute("DELETE FROM staff_tabs WHERE family=?",(_hash(family),))
        now = int(time.time())
        if not 0 <= now-started < staff_sessions.LIFETIME:
            raise HTTPException(401, SIGN_IN)
        login_guard.success(request,uid,"pin")
        session.clear()
        session.update(user_id=uid, active_platform=platform, staff_credential=staff_sessions.credential_stamp(raw),
                       staff_started_at=started,staff_active_at=now,staff_device=secrets.token_urlsafe(24))
        return {"ok":True}
