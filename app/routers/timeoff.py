from __future__ import annotations
from decimal import Decimal
from uuid import UUID

from datetime import date
from typing import Optional

from fastapi import APIRouter, Header, HTTPException, Query, Request
from pydantic import BaseModel, Field
from app.services.pds_sick_leave import directory, office_today, require_office

router = APIRouter(prefix="/timeoff", tags=["timeoff"])


def _store(request: Request):
    return request.app.state.timeoff_store


def _require(request: Request, x_api_key: Optional[str]):
    role = request.app.state.require_key(x_api_key)
    if role in {"tech", "lead", "hybrid"}:
        raise HTTPException(403, "Sign in to access your own time off.")
    return role


def _auth_user(request: Request):
    return getattr(request.state, "auth_user", None)


def _auth_role(request: Request) -> str:
    return str(getattr(request.state, "auth_role", "") or ((_auth_user(request) or {}).get("role") or ""))


def _self_name(request: Request) -> str:
    user = _auth_user(request) or {}
    return str(user.get("name") or user.get("username") or "").strip()


class TimeOffCreate(BaseModel):
    employee_name: str = ""
    start_date: str = ""
    end_date: str = ""
    notes: str = ""
    emergency: bool = False
    use_pto: bool = False
    pto_hours: float = Field(default=0, ge=0, allow_inf_nan=False)
    status: str = "pending"


class TimeOffUpdate(BaseModel):
    employee_name: Optional[str] = None
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    notes: Optional[str] = None
    emergency: Optional[bool] = None
    use_pto: Optional[bool] = None
    pto_hours: Optional[float] = Field(default=None, ge=0, allow_inf_nan=False)
    status: Optional[str] = None


class SickCall(BaseModel):
    employee_id: str = Field(default="", max_length=100)
    employee_ids: list[str] = Field(default_factory=list, max_length=250)
    start_date: date
    end_date: date


def sick_roster(request):
    if not _auth_user(request):
        raise HTTPException(401, "Sign in to record sick time.")
    if _auth_role(request) in {"office", "office_admin"}:
        require_office(request)
        return True, directory(request)
    return holiday_staff(request)


@router.get("/out-sick")
def sick_options(request: Request):
    office, people = sick_roster(request)
    return {"office": office, "employees": [{"id":p["id"],"name":p["name"]} for p in people], "today": office_today().isoformat()}


@router.post("/out-sick")
def record_sick(request: Request, payload: SickCall):
    office, roster = sick_roster(request)
    if not 0 <= (payload.end_date - payload.start_date).days < 366:
        raise HTTPException(400, "Select a date range of up to one year.")
    ids = set(payload.employee_ids)
    if payload.employee_id:
        ids.add(payload.employee_id)
    people = [p for p in roster if p["id"] in ids]
    if not ids or len(people) != len(ids):
        raise HTTPException(409 if office else 403, "Choose a current employee you can record time for.")
    try:
        results = _store(request).record_sick_batch(people, payload.start_date.isoformat(),
            payload.end_date.isoformat(), _auth_user(request)["id"], approved=office)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"item": results[0][0], "items": [item for item, _ in results], "created": any(new for _, new in results)}



@router.get("/calendar")
def calendar_timeoff(request: Request, date_from: date, date_to: date,
                     x_api_key: Optional[str] = Header(default=None)):
    if not _auth_user(request):
        _require(request, x_api_key)
    if not 0 <= (date_to - date_from).days < 42:
        raise HTTPException(422, "Choose a calendar range of one to 42 days.")
    personal = _auth_role(request) in {"tech", "lead", "hybrid"}
    rows = _store(request).list_items(employee_name=_self_name(request) if personal else "",
                                      status="approved", exact_owner=personal,
                                      calendar_range=(date_from.isoformat(), date_to.isoformat()))
    return {"items": rows}


@router.get("")
def list_timeoff(request: Request, x_api_key: Optional[str] = Header(default=None), employee_name: str = Query(default=""), employee: str = Query(default=""), status: str = Query(default=""), limit: int = Query(default=500, ge=1, le=5000)):
    user = _auth_user(request)
    role = _auth_role(request)
    if not user:
        _require(request, x_api_key)
    if not employee_name and employee:
        employee_name = employee
    if role in {"tech", "lead", "hybrid"}:
        return {"ok": True, "items": _store(request).list_items(employee_name=_self_name(request), status=status,
                                                                  limit=limit, exact_owner=True)}
    return {"ok": True, "items": _store(request).list_items(employee_name=employee_name, status=status, limit=limit)}


@router.post("")
def create_timeoff(request: Request, payload: TimeOffCreate, x_api_key: Optional[str] = Header(default=None)):
    user = _auth_user(request)
    role = _auth_role(request)
    if not user:
        _require(request, x_api_key)
    data = payload.dict()
    if role in {"tech", "lead", "hybrid"}:
        data["employee_name"] = _self_name(request)
        data["status"] = "pending"
    try:
        return {"ok": True, "item": _store(request).create_item(data)}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.put("/{item_id}")
def update_timeoff(request: Request, item_id: str, payload: TimeOffUpdate, x_api_key: Optional[str] = Header(default=None)):
    user = _auth_user(request)
    role = _auth_role(request)
    if not user:
        _require(request, x_api_key)
    update = payload.dict(exclude_unset=True)
    if role in {"tech", "lead", "hybrid"}:
        items = _store(request).list_items(employee_name=_self_name(request), limit=5000, exact_owner=True)
        target = next((x for x in items if str(x.get("id") or "") == str(item_id)), None)
        if not target:
            raise HTTPException(status_code=403, detail="You can only edit your own time off requests")
        if "status" in update:
            update.pop("status", None)
        if target.get("status") == "approved" and any(k in update and update[k] != target.get(k) for k in
                ("use_pto","pto_hours","start_date","end_date")):
            update["status"] = "pending"
        update["employee_name"] = _self_name(request)
    try:
        return {"ok": True, "item": _store(request).update_item(item_id, update)}
    except KeyError:
        raise HTTPException(status_code=404, detail="Time off request not found")
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.delete("/{item_id}")
def delete_timeoff(request: Request, item_id: str, x_api_key: Optional[str] = Header(default=None)):
    user = _auth_user(request)
    role = _auth_role(request)
    if not user:
        _require(request, x_api_key)
    if role in {"tech", "lead", "hybrid"}:
        items = _store(request).list_items(employee_name=_self_name(request), limit=5000, exact_owner=True)
        target = next((x for x in items if str(x.get("id") or "") == str(item_id)), None)
        if not target:
            raise HTTPException(status_code=403, detail="You can only delete your own time off requests")
    try:
        _store(request).delete_item(item_id)
        return {"ok": True}
    except KeyError:
        raise HTTPException(status_code=404, detail="Time off request not found")
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

class HolidayBatch(BaseModel):
    employee_ids: list[str] = Field(min_length=1, max_length=250)
    dates: list[date] = Field(min_length=1, max_length=31)
    hours: Decimal = Field(gt=0, le=24, multiple_of=Decimal("0.25"))
    label: str = Field(default="Holiday", min_length=1, max_length=120)
    operation_id: UUID
    revision: str = Field(default="", pattern=r"^(?:[a-f0-9]{64})?$")


def holiday_staff(request):
    from app.services import pds_timecard_staff as staff
    from app.services.pds_roles import FIELD_ROLES
    if not _auth_user(request) or request.session.get("active_platform") != "pds":
        raise HTTPException(403, "Sign in to PDS.")
    role = _auth_role(request)
    if role in {"office", "office_admin"}:
        return True, staff.field_staff(request)
    if role in FIELD_ROLES:
        return False, [staff.resolve(request)]
    raise HTTPException(403, "PDS staff access required.")


@router.get("/holiday-staff")
def holiday_choices(request: Request):
    office, people = holiday_staff(request)
    return {"office":office, "people":[{k:p[k] for k in ("id","name","role")} for p in people]}


@router.post("/holiday-batch")
def holiday_batch(request: Request, payload: HolidayBatch):
    office, roster = holiday_staff(request)
    actor = _auth_user(request)
    ids = set(payload.employee_ids)
    people = [person for person in roster if person["id"] in ids]
    if len(people) != len(ids) or not payload.label.strip():
        raise HTTPException(422, "Select active field employees and enter a holiday name.")
    return request.app.state.timecards_store.holiday_batch(people, sorted({d.isoformat() for d in payload.dates}),
        float(payload.hours), payload.label.strip(), actor, str(payload.operation_id), payload.revision, office)


class HolidayNote(BaseModel):
    text: str = Field(min_length=2, max_length=1000)


@router.post("/holiday-draft")
def holiday_draft(request: Request, payload: HolidayNote):
    """Propose editable fields only. Payroll writes require the reviewed batch route."""
    import re
    from app.services.pds_conversation_tasks import language_fields
    holiday_staff(request)
    note = payload.text.strip()
    result = language_fields("Extract a holiday name, first and last explicitly dated days (YYYY-MM-DD), and hours per employee per day from this staff note as JSON keys label,start,end,hours. Omit missing or ambiguous fields. Never choose employees. A half day is four hours.", note)
    draft = {}
    explicit = re.findall(r"\b\d{4}-\d{2}-\d{2}\b", note)
    for key, fallback in (("start",explicit[0] if explicit else None),("end",explicit[-1] if explicit else None)):
        try:
            draft[key] = date.fromisoformat(str(fallback or result.get(key) or "")).isoformat()
        except ValueError:
            pass
    hours = re.search(r"\b(\d+(?:\.\d+)?)\s*(?:hours?|hrs?|h)\b", note, re.I)
    words = re.search(r"\b(one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)\s+hours?\b", note, re.I)
    amount_word = "zero one two three four five six seven eight nine ten eleven twelve".split().index(words[1].lower()) if words else None
    value = hours[1] if hours else amount_word if words else 4 if re.search(r"\bhalf[- ]day\b",note,re.I) else result.get("hours")
    try:
        amount = Decimal(str(value))
        if amount.is_finite() and 0 < amount <= 24 and amount % Decimal(".25")==0:
            draft["hours"] = float(amount)
    except ArithmeticError:
        pass
    label = result.get("label")
    if isinstance(label,str) and label.strip():
        draft["label"] = label.strip()[:120]
    else:
        match = re.search(r"\b(Christmas(?: Eve| Day)?|New Year[’']?s?(?: Eve| Day)?|Labor Day|Memorial Day|Thanksgiving|Independence Day)\b",note,re.I)
        if match:
            draft["label"] = match[1]
    return {"draft":draft}


def holiday_command(message):
    import re
    return bool(re.search(r"\b(?:record|add|create|log|mark|enter|set up|give|put|make)\b.{0,120}\bholiday\b", message, re.I)
                and not re.search(r"\b(?:don't|do not|cancel|remove|delete|what if|policy)\b", message, re.I))


def holiday_review(request, message):
    import re
    draft = holiday_draft(request, HolidayNote(text=message[:1000]))["draft"]
    office, people = holiday_staff(request)
    if office:
        everyone = re.search(r"\b(?:everyone|everybody|all (?:the )?(?:field staff|field employees))\b", message, re.I)
        draft["employee_ids"] = [p["id"] for p in people if everyone or
                                 re.search(r"(?<!\w)" + re.escape(p["name"]) + r"(?!\w)", message, re.I)]
    return dict(workspace="pds", read_only=True, holiday_draft=draft, matches=[], navigation=[],
                answer="Review the holiday dates, employees and hours, then confirm to record time off and holiday pay.")
