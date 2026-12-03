import hashlib
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, Field
from app.services import pds_customer_portal as portal

router = APIRouter()
PRIVATE = {
    "Cache-Control": "no-store",
    "Vary": "Cookie",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
}


class Mailbox(BaseModel):
    email: str = Field(min_length=3, max_length=254)


class Token(BaseModel):
    token: str = Field(min_length=32, max_length=128)


class Message(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


class ServiceRequest(BaseModel):
    kind: Literal["dispatch", "reschedule"]
    job_id: str = Field(default="", max_length=100)
    address: str = Field(default="", max_length=350)
    details: str = Field(min_length=1, max_length=3500)
    request_key: str = Field(pattern=r"^[A-Za-z0-9_-]{12,100}$")


def same_site(request):
    base = portal.origin()
    if not base:
        raise HTTPException(404, "Customer portal unavailable.")
    if (
        request.headers.get("origin") != base
        or request.headers.get("content-type", "").split(";")[0] != "application/json"
    ):
        raise HTTPException(403, "Use the customer portal on its configured HTTPS address.")


def ip(request):
    return request.client.host if request.client else "unknown"


@router.get("/pds-portal", include_in_schema=False)
def landing():
    if not portal.origin():
        raise HTTPException(404, "Customer portal unavailable.")
    return FileResponse(
        Path(__file__).resolve().parents[2] / "templates/pds_portal_650.html", headers=PRIVATE
    )


def deliver_if_authorized(request, email):
    choices = portal.memberships(request, email)
    if choices:
        portal.mail_login(request, email, choices)


@router.post("/pds-portal/login")
def login(request: Request, payload: Mailbox, tasks: BackgroundTasks):
    same_site(request)
    email = payload.email.strip().casefold()
    if not portal.EMAIL.fullmatch(email):
        raise HTTPException(422, "Enter a valid email address.")
    if portal.limit(request, "login-ip:" + ip(request), 40) and portal.limit(request, "login:" + email, 4):
        tasks.add_task(deliver_if_authorized, request, email)
    return JSONResponse(
        {"message": "If this address has access, check your email for a sign-in link."}, headers=PRIVATE
    )


@router.post("/pds-portal/verify")
def verify(request: Request, payload: Token):
    same_site(request)
    if not portal.limit(request, "verify:" + ip(request), 90):
        raise HTTPException(429, "Please wait before trying another link.")
    token = portal.verify(request, payload.token)
    result = JSONResponse({"ok": True}, headers=PRIVATE)
    result.set_cookie(
        portal.COOKIE,
        token,
        max_age=28800,
        secure=True,
        httponly=True,
        samesite="strict",
        path="/pds-portal",
    )
    return result


@router.get("/pds-portal/me")
def me(request: Request):
    return JSONResponse(portal.dashboard(request, portal.principal(request)), headers=PRIVATE)


@router.post("/pds-portal/logout")
def logout(request: Request):
    same_site(request)
    portal.principal(request, True)
    with portal.db(request) as db:
        db.execute(
            "DELETE FROM sessions WHERE token=?", (portal.digest(request.cookies.get(portal.COOKIE, "")),)
        )
    result = JSONResponse({"ok": True}, headers=PRIVATE)
    result.delete_cookie(portal.COOKIE, path="/pds-portal", secure=True, httponly=True, samesite="strict")
    return result


@router.post("/pds-portal/moses")
def moses(request: Request, payload: Message):
    same_site(request)
    p = portal.principal(request, True)
    if not portal.limit(request, "chat:" + p["email"], 45):
        raise HTTPException(429, "Please wait before asking Moses again.")
    return JSONResponse(portal.chat(request, p, payload.text.strip()), headers=PRIVATE)


@router.post("/pds-portal/requests")
def submit(request: Request, payload: ServiceRequest):
    same_site(request)
    p = portal.principal(request, True)
    if not portal.limit(request, "request:" + p["email"], 30):
        raise HTTPException(429, "Please wait before submitting another request.")
    return JSONResponse(portal.submit(request, p, payload), headers=PRIVATE)


@router.get("/pds-portal/documents/{filename}")
def download(request: Request, filename: str):
    p = portal.principal(request)
    _, docs, _ = portal.records(request, p)
    if filename not in docs:
        raise HTTPException(404, "Document unavailable.")
    snap = docs[filename][1]
    path, _ = portal.numbers.invoice_attachment(request, filename)
    roots = [
        request.app.state.documents_store.dir.resolve(),
        (Path(request.app.state.data_dir) / "pds_desktop_pdfs").resolve(),
    ]
    if path.resolve().parent not in roots or not path.is_file() or path.stat().st_size > 10 * 1024 * 1024:
        raise HTTPException(404, "Document unavailable.")
    raw = path.read_bytes()
    if not raw.startswith(b"%PDF") or hashlib.sha256(raw).hexdigest() != snap.get("pdf_sha256"):
        raise HTTPException(409, "This issued copy needs office review.")
    return Response(
        raw,
        media_type="application/pdf",
        headers={**PRIVATE, "Content-Disposition": f'attachment; filename="{filename}"'},
    )


def office(request):
    from app.services import pds_business_mail as mail

    mail.guard(request)
    if request.state.auth_role not in ("office", "office_admin"):
        raise HTTPException(403, "PDS office access required.")


@router.get("/pds-office/customer-requests")
def pending(request: Request):
    office(request)
    with portal.db(request) as db:
        rows = db.execute(
            "SELECT id,job_id,customer,address,details FROM requests WHERE kind='reschedule' AND status='Awaiting office review' ORDER BY created"
        ).fetchall()
    jobs = {j["id"]: j for j in request.app.state.calendar_store.list_jobs()}
    return {
        "items": [
            dict(
                id=r["id"],
                job_id=r["job_id"],
                address=r["address"],
                details=r["details"],
                customer=jobs[r["job_id"]]["customer"],
            )
            for r in rows
            if jobs.get(r["job_id"], {}).get("customer_id") == r["customer"]
        ]
    }


class Decision(BaseModel):
    status: Literal["Reviewed by dispatch", "Declined by dispatch"]


@router.post("/pds-office/customer-requests/{ident}")
def resolve(request: Request, ident: str, payload: Decision):
    office(request)
    with portal.db(request) as db:
        change = db.execute(
            "UPDATE requests SET status=? WHERE id=? AND kind='reschedule' AND status='Awaiting office review'",
            (payload.status, ident),
        )
        if not change.rowcount:
            raise HTTPException(409, "This request was already reviewed.")
    return {"status": payload.status}
