"""Secondary PIN for sensitive PDS payroll and roll-up views.

The PIN is a supplement to employee-role permissions, not a replacement.
Do not put the PIN in the JS bundle or print it to logs.
"""
from __future__ import annotations

import hmac
import os
from datetime import date
from decimal import Decimal
from typing import Literal, Optional

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field
from app.services import pds_payroll

router = APIRouter(prefix="/pds-office-reports", tags=["pds-office-reports"])

class PinInput(BaseModel):
    pin: str

def _office(request: Request) -> str:
    account = getattr(request.state, "auth_user", None)
    role = getattr(request.state, "auth_role", None)
    if not isinstance(account, dict) or role not in ("office", "office_admin"):
        raise HTTPException(403, "Office access required")
    if request.session.get("active_platform", "pds") not in (None, "pds"):
        raise HTTPException(403, "PDS workspace required")
    uid = str(account.get("id") or "")
    if not uid:
        raise HTTPException(401, "Employee sign-in required")
    return uid

@router.get("/access")
def access(request: Request):
    uid = _office(request)
    return {"unlocked": hmac.compare_digest(str(request.session.get("pds_office_report_user") or ""), uid)}

@router.post("/unlock")
def unlock(payload: PinInput, request: Request):
    uid = _office(request)
    from app.services import login_guard
    login_guard.check(request,uid,"office-report")
    expected = os.getenv("PDS_OFFICE_REPORT_PIN", "2005")
    if not hmac.compare_digest(payload.pin.encode(), expected.encode()):
        login_guard.failure(request,uid,"office-report")
        raise HTTPException(403, "Incorrect PIN")
    login_guard.success(request,uid,"office-report")
    request.session["pds_office_report_user"] = uid
    request.session.pop("pds_office_report_failures", None)
    request.session.pop("pds_office_report_block_until", None)
    return {"unlocked": True}

@router.post("/lock")
def lock(request: Request):
    _office(request)
    request.session.pop("pds_office_report_user", None)
    return {"unlocked": False}


@router.get("/sales-tax")
def sales_tax(request: Request, period: str = "month", month: str = "", year: str = "", start: str = "", end: str = "", response: Response = None):
    if response is not None:
        response.headers["Cache-Control"] = "no-store"
    from app.services.pds_tax_report import report
    return report(request, period, month, year, start, end)


@router.get("/sales-tax.csv")
def sales_tax_csv(request: Request, period: str = "month", month: str = "", year: str = "", start: str = "", end: str = ""):
    from fastapi.responses import Response
    from app.services.pds_tax_report import export
    data = sales_tax(request, period, month, year, start, end)
    filename = "pds-sales-tax-" + (data["start"] + "-to-" + data["end"] if data["start"] else "all-time") + ".csv"
    return Response(export(data), media_type="text/csv", headers={"Content-Disposition": f'attachment; filename="{filename}"',
                                                                "Cache-Control": "no-store"})


@router.get("/my-activity")
def my_activity(request: Request, month: str, response: Response):
    from app.services.pds_field_activity import report
    response.headers["Cache-Control"] = "private, no-store"
    return report(request, month)


@router.get("/employee-activity")
def employee_activity(request: Request, month: str, response: Response = None):
    if response is not None:
        response.headers['Cache-Control'] = 'private, no-store'
    _office(request)
    from app.services.pds_employee_work import report
    return report(request, month)

def require_rollup_pin(request):
    if request.session.get("active_platform") != "pds" or not access(request)["unlocked"]:
        raise HTTPException(403, "Roll Up Data requires the office report PIN")


@router.get("/rollup")
def rollup_month(request: Request, response: Response, month: str):
    from datetime import date
    from app.services.job_history import display_jobs
    require_rollup_pin(request)
    try:
        if date.fromisoformat(month + "-01").strftime("%Y-%m") != month:
            raise ValueError
    except ValueError:
        raise HTTPException(422, "Choose a month in YYYY-MM format")
    response.headers["Cache-Control"] = "no-store"
    jobs = []
    for job in request.app.state.calendar_store.report_jobs():
        forms = [f for f in job.get("completion_forms") or [] if isinstance(f, dict)
                 and str(f.get("door_type") or "").lower() == "roll up"
                 and str(f.get("date") or f.get("form_date") or f.get("created_at") or job.get("date") or job.get("created_at") or "").startswith(month)]
        if forms:
            jobs.append(dict(job, completion_forms=forms))
    timecards = [row for row in request.app.state.timecards_store.list(limit=5000)
                 if str(row.get("date") or row.get("created_at") or "").startswith(month)]
    return {"month": month, "jobs": display_jobs(request, jobs), "timecards": timecards}



class PayrollSetting(BaseModel):
    employee: str = Field(min_length=1, max_length=180)
    kind: Literal["wage", "salary", "accrual", "pto_adjustment", "ot_adjustment"]
    effective: date
    value: Decimal = Field(ge=-10000, le=1000000, decimal_places=2)
    revision: str = Field(min_length=24, max_length=24)
    reason: str = Field(default="", max_length=300)
    source: Literal["payroll","rollup"] = "payroll"


@router.get("/payroll")
def payroll(request: Request, response: Response, start: date, end: date):
    require_rollup_pin(request)
    response.headers["Cache-Control"] = "private, no-store"
    return pds_payroll.report(request, start, end)


@router.get("/payroll.csv")
def payroll_csv(request: Request, start: date, end: date, employee: Optional[str] = None):
    require_rollup_pin(request)
    data = pds_payroll.report(request, start, end)
    return Response(pds_payroll.export(data, employee), media_type="text/csv",
                    headers={"Cache-Control": "private, no-store",
                             "Content-Disposition": f'attachment; filename="PDS-payroll-{start}-{end}.csv"'})


class AbsencePTO(BaseModel):
    hours: float=Field(ge=0,allow_inf_nan=False)
    revision: str


@router.put("/payroll/sick/{absence_id}/pto")
def sick_pto(request:Request,absence_id:str,payload:AbsencePTO):
    require_rollup_pin(request)
    return request.app.state.timeoff_store.set_sick_pto(absence_id,payload.hours,payload.revision,request.state.auth_user["id"])


class ShiftPayBasis(BaseModel):
    basis: Literal["standard","overtime"]
    approved: Optional[bool]=None
    revision: str

@router.put("/payroll/timecards/{card_id}/pay-basis")
def shift_pay_basis(request: Request,card_id:str,payload:ShiftPayBasis):
    require_rollup_pin(request)
    return request.app.state.timecards_store.set_pay_basis(card_id,payload.basis,payload.revision,request.state.auth_user,payload.approved)

@router.put("/payroll/settings")
def payroll_setting(request: Request, payload: PayrollSetting):
    require_rollup_pin(request)
    if not 2000 <= payload.effective.year < 2100 or (payload.kind in {"wage", "salary", "accrual"} and payload.value < 0):
        raise HTTPException(422, "Check the effective date and amount.")
    if payload.kind != "salary" and payload.value > 10000:
        raise HTTPException(422, "Check the amount.")
    name = payload.employee.strip()
    if payload.kind == "salary":
        from app.routers.pds_scheduling import _people
        matches = [p for p in _people(request) if p.get("login_user_id") and p["name"].casefold() == name.casefold()]
        if len(matches) != 1 or matches[0]["role"] not in {"office", "office_admin"} or payload.source != "payroll":
            raise HTTPException(422, "Select an active office employee in Payroll.")
        name = matches[0]["name"]
    if not name:
        raise HTTPException(422, "Select an employee.")
    pds_payroll.change_setting(request.app.state.shared_settings_store, name, payload.kind,
                               payload.effective.isoformat(), payload.value, payload.revision,
                               reason=payload.reason, actor=request.state.auth_user, origin=payload.source)
    return {"ok": True}
