"""Lifetime of an authenticated staff browser session."""
import hashlib
import os
import secrets
import time
from pathlib import Path

from app.services.file_transaction import atomic_write_text, file_transaction

IDLE = 2 * 3600
LIFETIME = 12 * 3600
PENDING = 300


def signing_key(folder):
    configured = os.getenv("DOORKS_SESSION_SECRET", "").strip()
    if configured:
        return configured
    path = Path(folder) / ".staff-session-key"
    with file_transaction(path):
        if not path.exists():
            atomic_write_text(path, secrets.token_urlsafe(48))
        return path.read_text().strip()


def credential_stamp(user):
    values=[str(user.get(k) or "") for k in ("id","password_hash","pin_hash")]
    if user.get("session_revision"):
        values.append(str(user["session_revision"]))
    return hashlib.sha256("\0".join(values).encode()).hexdigest()


def begin(session, user, *, pending=False):
    now = int(time.time())
    session["staff_started_at"] = session["staff_active_at"] = now
    session["staff_credential"] = credential_stamp(user)
    if pending:
        session["pending_user_id"] = user["id"]


def valid(session, user, *, pending=False):
    if not user or not user.get("active",True):
        return False
    now=int(time.time())
    return (0 <= now-int(session.get("staff_started_at") or 0) < (PENDING if pending else LIFETIME)
            and 0 <= now-int(session.get("staff_active_at") or 0) < IDLE
            and secrets.compare_digest(str(session.get("staff_credential") or ""),credential_stamp(user)))


def check_after(session):
    deadline = min(int(session.get("staff_active_at") or 0) + IDLE,
                   int(session.get("staff_started_at") or 0) + LIFETIME)
    return max(1,deadline - int(time.time()))


def lock_idle(session):
    """Strip identity and privileges before any route sees an idle cookie."""
    if not session.get("staff_device") or not session.get("user_id"):
        return
    now = int(time.time())
    if now-int(session.get("staff_active_at") or 0) < IDLE:
        return
    started = int(session.get("staff_started_at") or 0)
    device = session["staff_device"]
    platform = session.get("active_platform")
    session.clear()
    if 0 <= now-started < LIFETIME and platform in ("pds","sdc"):
        session.update(staff_locked=device,staff_locked_platform=platform)
