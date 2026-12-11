"""Owner PIN recovery via a password-verified session and the provisioned owner mailbox."""
import hashlib
import json
import os
import secrets
import time
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app.services import login_guard, moses_email_transport, pds_mail_routing, staff_sessions
from app.services.file_transaction import atomic_write_text, file_transaction

router = APIRouter(prefix="/auth/owner-pin")
FORM = Path(__file__).resolve().parents[2] / "static" / "owner-pin.html"


class NewPin(BaseModel):
    code: str = Field(min_length=16, max_length=16, pattern="^[a-fA-F0-9]{16}$")
    pin: str = Field(min_length=4, max_length=4, pattern="^[0-9]{4}$")


def owner(request):
    user = request.app.state.users_store.get_by_id(request.session.get("pending_user_id"))
    if not staff_sessions.valid(request.session, user, pending=True):
        raise HTTPException(401, "Enter your Doorks username and password to start recovery.")
    configured = request.app.state.pin_recovery_owner
    if (user.get("role") != "office_admin"
            or user.get("username", "").strip().casefold() != configured["username"].casefold()):
        raise HTTPException(403, "An office admin can reset your PIN in Employees / Users.")
    return user


def check_origin(request):
    origin = request.headers.get("origin")
    if (request.headers.get("x-doorks-recovery") != "1"
            or (origin and urlsplit(origin).netloc != request.url.netloc)):
        raise HTTPException(403, "Use the recovery page on this Doorks site.")


def read_state(path):
    return json.loads(path.read_text()) if path.exists() else {}


def save_state(path, state):
    atomic_write_text(path, json.dumps(state))


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


@router.get("", include_in_schema=False)
def recovery_page():
    return FileResponse(FORM, media_type="text/html", headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})


@router.get("/session")
def recovery_session(request: Request):
    owner(request)
    return {"ready": True}


@router.post("/send")
def send_code(request: Request):
    check_origin(request)
    user = owner(request)
    path = Path(request.app.state.data_dir) / "owner-pin-recovery.json"
    now = int(time.time())
    challenge, code = secrets.token_urlsafe(32), secrets.token_hex(8)
    with file_transaction(path):
        state = read_state(path)
        recent = [t for t in state.get("sent", []) if t > now - 3600]
        if recent and (recent[-1] > now - 60 or len(recent) >= 5):
            raise HTTPException(429, "A recovery email was requested recently. Use the latest code in the browser where you requested it, or try again later.")
        save_state(path, {"sent": recent + [now], "expires": now + staff_sessions.PENDING,
                          "challenge": challenge, "hash": digest(code), "attempts": 0,
                          "credential": staff_sessions.credential_stamp(user)})
    address = request.app.state.pin_recovery_owner["email"]
    sender = pds_mail_routing.MOSES if address.casefold().endswith("@prioritydoors.com") else os.getenv("MOSES_DOCUMENTS_FROM", "").strip()
    try:
        moses_email_transport.send_resend({
            "from": sender, "reply_to": sender, "to": address,
            "subject": "Your Doorks owner PIN recovery code",
            "text": f"Your Doorks recovery code is {code}. Enter it in the same browser where you requested it, within five minutes of entering your password. If you did not request this, your PIN has not changed."
        }, idempotency_key="owner-pin-" + challenge)
    except (HTTPException, OSError, RuntimeError) as error:
        raise HTTPException(503, "Doorks could not confirm delivery of the recovery email. Try again in one minute.") from error
    request.session["owner_pin_challenge"] = challenge
    return {"sent": True}


@router.post("/reset")
def reset_pin(payload: NewPin, request: Request):
    check_origin(request)
    store = request.app.state.users_store
    owner(request)
    path = Path(request.app.state.data_dir) / "owner-pin-recovery.json"
    with file_transaction(path), file_transaction(store.path):
        user = owner(request)
        state = read_state(path)
        challenge = request.session.get("owner_pin_challenge")
        if (not challenge or state.get("challenge") != challenge
                or state.get("credential") != staff_sessions.credential_stamp(user)
                or state.get("expires", 0) <= time.time() or state.get("attempts", 0) >= 5):
            raise HTTPException(400, "Start recovery again and request a fresh code.")
        if not secrets.compare_digest(state["hash"], digest(payload.code.lower())):
            state["attempts"] += 1
            save_state(path, state)
            raise HTTPException(400, "The email code does not match.")
        if not store.set_pin(user["id"], payload.pin):
            raise HTTPException(409, "Account changed. Start recovery again.")
        login_guard.success(request, user["id"], "pin")
        save_state(path, {"sent": state["sent"]})
    request.session.clear()
    return {"updated": True}
