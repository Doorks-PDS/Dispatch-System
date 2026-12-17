from __future__ import annotations
from app.services.job_history import display_jobs, editor_fields
from app.services.pds_job_visibility import visible_job, visible_jobs
from app.services import pds_desktop_references, pds_service_history
from decimal import Decimal, InvalidOperation

from collections import defaultdict
from datetime import datetime
from pathlib import Path
import json
import uuid
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel, Field

from app.services.storage import bootstrap_data_file
from app.services.pds_roles import can_view_prices, scope_text
from app.services.pds_catalog_guard import atomic_json, catalog_lock

router = APIRouter(prefix="/data", tags=["data"])


def _require_key(request: Request, x_api_key: Optional[str]) -> str:
    require_key = getattr(request.app.state, "require_key", None)
    if callable(require_key):
        return require_key(x_api_key)
    return "tech"


def _calendar(request: Request):
    store = getattr(request.app.state, "calendar_store", None)
    if store is None:
        raise HTTPException(status_code=500, detail="Calendar store not configured")
    return store


def _legacy(request: Request):
    store = getattr(request.app.state, "legacy_store", None)
    if store is None:
        raise HTTPException(status_code=500, detail="Legacy store not configured")
    return store


def _timecards(request: Request):
    store = getattr(request.app.state, "timecard_store", None) or getattr(request.app.state, "timecards_store", None)
    if store is None:
        raise HTTPException(status_code=500, detail="TimeCard store not configured")
    return store


def _parts_path(request: Request) -> Path:
    root = Path(getattr(request.app.state, "project_root", "."))
    return bootstrap_data_file(root, "parts_catalog.json")


def _read_json_file(path: Path, default: Any):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _write_json_file(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=False), encoding="utf-8")


def _read_parts_catalog(path: Path) -> dict:
    """Never replace an unreadable existing catalog with an empty fallback."""
    if not path.exists():
        return {"items": []}
    try:
        result = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(result, dict) or not isinstance(result.get("items"), list):
            raise ValueError("Invalid catalog structure")
        if any(not isinstance(row, dict) for row in result["items"]):
            raise ValueError("Invalid catalog row")
    except (OSError, ValueError, UnicodeError) as exc:
        raise HTTPException(503, "Parts catalog needs repair; existing data was preserved") from exc
    return result


def _parse_sort_date(value: Any):
    s = _norm(value)
    if not s:
        return datetime.min
    for fmt in ("%Y-%m-%d", "%m-%d-%y", "%m/%d/%Y", "%m/%d/%y"):
        try:
            return datetime.strptime(s, fmt)
        except Exception:
            pass
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except Exception:
        return datetime.min


def _norm(v: Any) -> str:
    if v is None:
        return ""
    s = str(v).strip()
    if s.endswith(".0"):
        s = s[:-2]
    if s in {"â€”", "â€“", "—", "–", "None", "null"}:
        return ""
    return s


def _date_key(j: Dict[str, Any]) -> str:
    return _norm(j.get("date") or j.get("scheduled_date") or j.get("updated_at"))


def _job_key(j: Dict[str, Any]):
    return (
        _norm(j.get("customer") or j.get("customer_name")),
        _norm(j.get("contact") or j.get("contact_name")),
        _norm(j.get("job_number") or j.get("lead_number")),
        _norm(j.get("estimate_no") or j.get("estimate_number")),
        _norm(j.get("invoice_no") or j.get("invoice_number")),
        _norm(j.get("po_no") or j.get("po_number")),
        _norm(j.get("address")),
        _date_key(j),
        _norm(j.get("source") or j.get("_source")),
    )


def _filter_jobs(jobs: List[Dict[str, Any]], q: str = "", date: Optional[str] = None, status: Optional[str] = None) -> List[Dict[str, Any]]:
    q = _norm(q).lower()
    status = _norm(status).lower()
    out = []
    for j in jobs:
        if date and not str(j.get("date") or j.get("scheduled_date") or "").startswith(date):
            continue
        if status and _norm(j.get("status")).lower() != status:
            continue
        if q:
            fields = [
                _norm(j.get("customer") or j.get("customer_name")).lower(),
                _norm(j.get("contact") or j.get("contact_name")).lower(),
                _norm(j.get("job_number") or j.get("lead_number")).lower(),
                _norm(j.get("estimate_no") or j.get("estimate_number")).lower(),
                _norm(j.get("invoice_no") or j.get("invoice_number")).lower(),
                _norm(j.get("po_no") or j.get("po_number")).lower(),
                _norm(j.get("address")).lower(),
            ]
            for ref in j.get("qb_documents", []):
                label = "invoice" if ref["kind"] == "invoice" else "po"
                fields += [ref["local"].lower(), ref["number"].lower(),
                           "qb "+label+" "+ref["number"].lower(), "quickbooks "+label+" "+ref["number"].lower()]
            if not any(q in f for f in fields) and not pds_service_history.matches(j, q):
                continue
        out.append(j)
    return out


ROLLUP_ALLOWED_STATUSES = {"Additional Work", "Complete/Additional Work", "Complete"}


@router.get("/rollup")
def rollup_data(
    month: Optional[str] = None,
    request: Request = None,
    x_api_key: Optional[str] = Header(default=None),
):
    from app.routers.pds_office_reports import require_rollup_pin
    require_rollup_pin(request)
    _require_key(request, x_api_key)
    cal = _calendar(request)

    jobs = cal.all() if hasattr(cal, "all") else cal.list_jobs()
    if month:
        jobs = [j for j in jobs if str(j.get("date") or "").startswith(month)]

    jobs = [
        j for j in jobs
        if (j.get("door_type") or "").strip() == "Roll Up"
        and (j.get("status") or "") in ROLLUP_ALLOWED_STATUSES
    ]

    totals = defaultdict(float)
    for j in jobs:
        tech = (j.get("tech_name") or "").strip() or "Unassigned"
        bh = float(j.get("billed_hours") or 0.0)
        totals[tech] += bh

    totals_list = [{"tech": k, "billed_hours": round(v, 2)} for k, v in sorted(totals.items(), key=lambda x: (-x[1], x[0]))]
    return {"ok": True, "jobs": visible_jobs(request, jobs), "totals": totals_list}


@router.get("/all-jobs")
def list_all_jobs(
    request: Request,
    x_api_key: Optional[str] = Header(default=None),
    date: Optional[str] = None,
    status: Optional[str] = None,
    q: Optional[str] = None,
    limit: int = 500,
):
    _require_key(request, x_api_key)
    cal = _calendar(request)
    legacy = _legacy(request)

    combined: List[Dict[str, Any]] = []

    try:
        for j in (cal.all() if hasattr(cal, "all") else cal.list_jobs()):
            item = dict(j)
            item["source"] = "CURRENT"
            combined.append(item)
    except Exception:
        pass

    try:
        for j in legacy.all():
            item = dict(j)
            item["source"] = str(item.get("source") or item.get("_source") or "LEGACY").upper()
            combined.append(item)
    except Exception:
        pass

    pds_desktop_references.annotate_jobs(request,combined)
    filtered = _filter_jobs(combined, q=q or "", date=date, status=status)

    seen = set()
    deduped = []
    for j in filtered:
        k = _job_key(j)
        if k in seen:
            continue
        seen.add(k)
        deduped.append(j)

    def sort_key(j: Dict[str, Any]):
        has_job = 0 if _norm(j.get("job_number") or j.get("lead_number")) else 1
        parsed = _parse_sort_date(j.get("date") or j.get("scheduled_date") or j.get("updated_at"))
        customer = _norm(j.get("customer") or j.get("customer_name")).lower()
        return (has_job, -parsed.timestamp() if parsed != datetime.min else float("inf"), customer)

    deduped.sort(key=sort_key)
    return {"ok": True, "jobs": display_jobs(request, deduped[: max(1, min(int(limit), 5000))])}


@router.get("/job-pages")
def job_pages(request: Request, q: str = "", page: int = 1, x_api_key: Optional[str] = Header(default=None)):
    from app.services.pds_job_pages import history_page
    _require_key(request, x_api_key)
    return history_page(request, q, page)


@router.get("/job-board")
def job_board(request: Request, status: str = "", page: int = 1, assignments: bool = False, x_api_key: Optional[str] = Header(default=None)):
    from app.services.pds_job_pages import board_page
    _require_key(request, x_api_key)
    return board_page(request, status, page, include_assignments=assignments and can_view_prices(request))


@router.get("/archived-ticket/{record_id}")
def archived_ticket(request: Request, record_id: str, quick_read: bool = False, x_api_key: Optional[str] = Header(default=None)):
    from app.services.pds_quick_read import quick_read as summarize
    _require_key(request, x_api_key)
    row = _legacy(request).get(record_id)
    if not row:
        raise HTTPException(404, "Archived ticket unavailable")
    if quick_read:
        from app.routers.pds_scheduling import _identity
        _identity(request)
        return {"sections": summarize(visible_job(request, row))}
    return {"job": display_jobs(request, [row])[0]}


@router.get("/service-history/{job_id}")
def history_ticket(job_id: str, request: Request):
    from app.routers.pds_scheduling import _identity
    from app.services.pds_conversation_tasks import visible_job as can_access_job
    _identity(request)
    job = _calendar(request).get_job(job_id)
    if not can_access_job(request, job):
        raise HTTPException(404, "Ticket unavailable")
    return display_jobs(request, [job])[0]


@router.post("/legacy/{record_id}/promote")
def promote_legacy_job(
    request: Request,
    record_id: str,
    x_api_key: Optional[str] = Header(default=None),
    date: Optional[str] = None,
    kind: Optional[str] = None,
    job_number: Optional[str] = None,
    intake_id: uuid.UUID | None = None,
):
    _require_key(request, x_api_key)
    legacy = _legacy(request)
    cal = _calendar(request)

    row = legacy.get(record_id)
    if not row:
        raise HTTPException(status_code=404, detail="Legacy job not found")

    payload = {
        "kind": "sales_lead" if str(kind or "").strip().lower() == "sales_lead" else "dispatch",
        "date": (date or "") if request.session.get("active_platform") == "pds" and intake_id else (date or row.get("date") or datetime.utcnow().strftime("%Y-%m-%d")),
        "status": "Sales Lead" if str(kind or "").strip().lower() == "sales_lead" else "Dispatch",
        "customer": row.get("customer") or row.get("customer_name") or "",
        "contact": row.get("contact") or row.get("contact_name") or "",
        "address": row.get("address") or "",
        "estimate_number": row.get("estimate_number") or row.get("estimate_no") or "",
        "invoice_number": row.get("invoice_number") or row.get("invoice_no") or "",
        "po_number": row.get("po_number") or row.get("po_no") or "",
        "job_notes": row.get("job_notes") or row.get("description") or row.get("tech_notes") or "",
        "office_notes": row.get("work_performed") or "",
        "job_number": str(job_number or "").strip(),
    }
    desk_key = ""
    if request.session.get("active_platform") == "pds":
        from app.routers.pds_scheduling import _identity
        from app.services.pds_roles import require_job_author
        user, role = _identity(request)
        require_job_author(role)
        editor = editor_fields(request)
        payload.update(pds_register=True, created_by=user["id"], created_by_name=editor.get("last_modified_by_name",""))
        if intake_id:
            desk_key = f"{user['id']}:{intake_id}"
    try:
        job = cal.create_job(payload, desk_key=desk_key, desk_digest=f"legacy:{record_id}:{payload['kind']}:{payload['date']}")
    except ValueError as error:
        raise HTTPException(422,str(error)) from error
    return {"ok": True, "job": visible_job(request, job)}


# Separate append-only PDS inventory ledger. Existing master parts remain untouched;
# missing stock history means no verified stock rather than an invented balance.
def _pds_stock_path(request: Request) -> Path:
    import os
    root = getattr(request.app.state, "data_dir", None)
    if not root:
        raise HTTPException(503, "Durable PDS data storage is not configured")
    return Path(root) / "pds_parts_stock_events.json"


def _stock_records(path: Path) -> list[dict]:
    if not path.exists():
        return []
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise ValueError('Invalid inventory ledger')
        return rows
    except (OSError, ValueError, TypeError) as exc:
        raise HTTPException(503, "PDS inventory ledger unavailable; stock changes disabled") from exc


def _pds_stock_balances(request: Request) -> dict[str, int]:
    balances: dict[str, int] = {}
    from app.routers.pds_purchase_orders import _receive_events
    for event in (row for entry in _receive_events(request, "pds") for row in entry.get("allocated_lines") or [entry]):
        if event.get("warehouse") and event.get("part_id"):
            ident = event["part_id"]
            balances[ident] = balances.get(ident, 0) + int(event["quantity"])
    for item in _stock_records(_pds_stock_path(request)):
        try:
            part_id = str(item['part_id'])
            delta = int(item['delta'])
            if not part_id or isinstance(item['delta'], bool):
                raise ValueError('invalid entry')
        except (TypeError, ValueError, KeyError) as exc:
            raise HTTPException(503, 'PDS inventory ledger requires review') from exc
        balances[part_id] = balances.get(part_id, 0) + delta
        if balances[part_id] < 0:
            raise HTTPException(503, 'PDS inventory ledger contains negative stock')
    # Van loads/returns affect the warehouse count, not the original receipt ledger.
    # Import locally to avoid circular import at module initialization.
    from app.routers.pds_van_stock import warehouse_transfer_deltas
    for part_id, delta in warehouse_transfer_deltas(request).items():
        if part_id not in balances and delta < 0:
            raise HTTPException(503, 'Unverified warehouse transfer found')
        balances[part_id] = balances.get(part_id, 0) + delta
        if balances[part_id] < 0:
            raise HTTPException(503, 'Warehouse inventory reconciliation required')
    return balances


def _pds_stock_office(request: Request) -> str:
    user = getattr(request.state, 'auth_user', None)
    if not isinstance(user, dict) or not can_view_prices(request) or request.session.get('active_platform') != 'pds':
        raise HTTPException(403, 'PDS office permission required for inventory changes')
    return str(user.get('name') or user.get('id') or 'office')[:100]


class PdsStockAdjustment(BaseModel):
    request_id: str = Field(default="", max_length=120)
    delta: int = Field(ge=-100000, le=100000)
    reason: str = Field(min_length=3, max_length=300)


@router.post('/parts/{part_id}/adjust-stock')
def adjust_pds_part_stock(part_id: str, payload: PdsStockAdjustment, request: Request):
    """Explicit office-only, audited stock adjustment with cross-worker lock."""
    with catalog_lock(_parts_path(request)):
        import os
        import fcntl
        from datetime import datetime, timezone
        actor = _pds_stock_office(request)
        catalog = _read_parts_catalog(_parts_path(request))
        found = next((p for p in catalog.get('items', []) if isinstance(p, dict) and _norm(p.get('id')) == part_id), None)
        if not found:
            raise HTTPException(404, 'PDS part not found')
        if found.get('catalog_archived') is True:
            raise HTTPException(409, 'Restore the import batch before changing stock for this archived part')
        if found.get('item_type') == 'service':
            raise HTTPException(400, 'Services are not warehouse inventory')
        path = _pds_stock_path(request)
        path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = path.with_name(path.name + '.lock')
        with lock_path.open('a+') as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                events = _stock_records(path)
                balance = _pds_stock_balances(request).get(part_id, 0)
                if payload.request_id:
                    previous = next((e for e in events if e.get('request_id') == payload.request_id), None)
                    if previous:
                        if (previous['part_id'],previous['delta'],previous['actor'],previous['reason']) != (part_id,payload.delta,actor,payload.reason.strip()):
                            raise HTTPException(409,'This receipt ID belongs to a different adjustment')
                        return {'ok':True,'event_id':previous['id'],'stock_on_hand':balance,'verified':True}
                if balance + payload.delta < 0:
                    raise HTTPException(409, 'Cannot reduce stock below zero')
                if payload.delta == 0:
                    raise HTTPException(422, 'Stock adjustment must change the quantity')
                event = {'id': uuid.uuid4().hex, 'part_id': part_id, 'delta': payload.delta,
                         'reason': payload.reason.strip(), 'actor': actor,
                         'created_at': datetime.now(timezone.utc).isoformat()}
                if payload.request_id:
                    event['request_id'] = payload.request_id
                events.append(event)
                tmp = path.with_name('.' + path.name + '.' + uuid.uuid4().hex + '.tmp')
                try:
                    with tmp.open('x', encoding='utf-8') as stream:
                        json.dump(events, stream, ensure_ascii=False, indent=2)
                        stream.flush()
                        os.fsync(stream.fileno())
                    os.replace(tmp, path)
                finally:
                    tmp.unlink(missing_ok=True)
                return {'ok': True, 'part_id': part_id, 'stock_on_hand': balance + payload.delta,
                        'event_id': event['id'], 'verified': True}
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


class PartPayload(BaseModel):
    moses_catalog_draft: bool = False
    id: str = ""
    store_segment: str = "commercial"
    category: str = ""
    ship_weight_lb: float | str = ""
    ship_length_in: float | str = ""
    ship_width_in: float | str = ""
    ship_height_in: float | str = ""
    ship_profile: str = Field(default="", max_length=80)
    ship_profile_basis: str = Field(default="", max_length=1500)
    price_source_url: str = Field(default="", max_length=1500)
    price_source_date: str = Field(default="", max_length=1500)
    price_kind: str = Field(default="", max_length=1500)
    price_unit: str = Field(default="", max_length=32)
    verification_status: str = Field(default="", max_length=1500)
    core_return_required: bool = False
    core_charge: float | str = ""  # Internal only; not automatically charged
    store_inquiry_only: bool = False
    manufacturer: str = ""
    part_number: str = ""
    description: str = ""
    price: float | str = ""
    supplier: str = ""
    supplier_id: str = Field(default="", max_length=160)
    image_url: str = ""
    product_url: str = ""
    supplier_rate: float | str = ""  # new optional field; legacy catalog prices retained
    min_stock: Optional[int] = Field(default=None, ge=0, le=100000)
    item_type: str = "part"  # part or service; services never represent stocked inventory
    supplier_quote_number: str = Field(default="", max_length=160)
    supplier_quote_id: str = Field(default="", max_length=100)


def catalog_supplier(request, payload, existing=None):
    from app.services.pds_supplier_archive import snapshot, validate_references, is_archived
    name = _norm(payload.supplier)
    ident = payload.supplier_id.strip()
    if existing and not ({"supplier", "supplier_id"} & payload.model_fields_set):
        name = _norm(existing.get("supplier"))
    if existing and "supplier_id" not in payload.model_fields_set and name == _norm(existing.get("supplier")):
        ident = existing.get("supplier_id") or ""
    validate_references(request, {"supplier": name, "supplier_id": ident})
    rows = snapshot(request)[0]["items"]
    if ident:
        row = next((r for r in rows if r.get("id") == ident), None)
        if not row or is_archived(row) or (row.get("deactivated_at") and ident != (existing or {}).get("supplier_id")):
            raise HTTPException(422, "Choose an active supplier from the directory")
        return {"supplier": row["name"], "supplier_id": ident}
    matches = [r for r in rows if name and not is_archived(r) and not r.get("deactivated_at")
               and _norm(r.get("name")).casefold() == name.casefold()]
    return {"supplier": name, "supplier_id": matches[0]["id"] if len(matches) == 1 else ""}


def catalog_prices(payload, existing=None, *, required=False):
    values = {}
    for key, label in (("price", "Customer price"), ("supplier_rate", "Supplier price")):
        if existing is not None and key not in payload.model_fields_set:
            continue
        value = getattr(payload, key)
        if not required and value == "" and (existing or {}).get(key, "") in ("", None):
            if existing is None:
                values[key] = ""
            continue
        try:
            amount = Decimal(str(value))
            valid = amount.is_finite() and amount >= 0
        except InvalidOperation:
            valid = False
        if not valid:
            raise HTTPException(422, label + " is required and must be zero or greater")
        values[key] = value
    return values


def _core_amount(value: float | str) -> str:
    """Private reference amount for core return handling, never auto-collected."""
    if value is None or value == "":
        return ""
    try:
        amount = Decimal(str(value).strip())
    except (InvalidOperation, ValueError) as exc:
        raise HTTPException(422, "Invalid core charge") from exc
    cents = amount * 100
    if (not amount.is_finite() or amount < 0 or amount > 100000 or
            cents != cents.to_integral_value()):
        raise HTTPException(422, "Core charge must be $0–$100,000 with at most two decimals")
    return format(amount, ".2f")


def _shipping_measurement(value) -> str:
    """Store optional per-unit packed shipping spec, never derive from description."""
    if value is None or str(value).strip() == "":
        return ""
    try:
        d = Decimal(str(value).strip())
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise HTTPException(422, "Invalid shipping dimension/weight") from exc
    if not d.is_finite() or d <= 0 or d > 500 or (d*100) != (d*100).to_integral_value():
        raise HTTPException(422, "Shipping dimensions and weight must be positive, up to 500, max two decimals")
    return format(d, '.2f')


def _part_https_url(value: str) -> str:
    from urllib.parse import urlsplit
    url = _norm(value)
    if not url:
        return ""
    try:
        parsed = urlsplit(url)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or len(url) > 1500:
            raise ValueError()
    except ValueError:
        raise HTTPException(400, "Part URLs must be public HTTPS links")
    return url


_PART_REFERENCE_FIELDS = ("ship_profile", "ship_profile_basis", "price_source_url",
                          "price_source_date", "price_kind", "price_unit", "verification_status")
_PART_PRICE_UNITS = {"each", "pair", "set", "kit", "foot", "inch", "roll", "box",
                     "case", "pack", "sheet", "unknown", ""}
_PART_SHIP_PROFILES = {"", "hardware_small", "lockset", "closer", "closer_arm",
                       "exit_device", "power_hardware", "quote_only"}


def _part_reference_value(key: str, value: str) -> str:
    value = _norm(value)
    if key == "price_source_url":
        return _part_https_url(value)
    if key == "price_unit":
        value = value.lower().rstrip(".")
        value = {"ea": "each", "ft": "foot", "in": "inch", "st": "set",
                 "bx": "box", "pr": "pair", "pk": "pack"}.get(value, value)
        if value not in _PART_PRICE_UNITS:
            raise HTTPException(422, "Invalid part price unit")
    if key == "ship_profile" and value not in _PART_SHIP_PROFILES:
        raise HTTPException(422, "Invalid shipping package profile")
    return value


def _catalog_editor(request, key):
    if not can_view_prices(request, _require_key(request, key)):
        raise HTTPException(403, "Only the office may change parts or services.")


def _field_part(row):
    # Do not pass through pricing references, ERP data, notes or supplier quotes.
    part = {k: row[k] for k in ("id", "item_type", "supplier_id", "stock_on_hand", "stock_recorded",
            "min_stock", "stock_low", "core_return_required", "store_inquiry_only", "store_segment",
            "ship_weight_lb", "ship_length_in", "ship_width_in", "ship_height_in")}
    for k in ("manufacturer", "part_number", "supplier", "description", "category",
              "Item", "Description", "Preferred Vendor"):
        part[k] = scope_text(row[k])
    part["image_url"] = row["image_url"].split("?")[0].split("#")[0]
    return part


@router.get("/parts")
def list_parts(
    request: Request,
    x_api_key: Optional[str] = Header(default=None),
    q: str = "",
    limit: int = 500,
    offset: int = 0,
):
    priced = can_view_prices(request, _require_key(request, x_api_key))
    data = _read_parts_catalog(_parts_path(request))
    items = data.get("items", []) if isinstance(data, dict) else []
    qn = _norm(q).lower()
    balances = _pds_stock_balances(request)
    aliases = pds_desktop_references.catalog_aliases(request,items) if priced else {}
    skip = max(0, offset)
    out = []
    for item in items:
        if not isinstance(item, dict):
            continue
        if item.get("catalog_archived") is True:
            continue
        row = {
            "id": _norm(item.get("id")),
            "item_type": "service" if item.get("item_type") == "service" else "part",
            "manufacturer": _norm(item.get("manufacturer")),
            "part_number": _norm(item.get("part_number")),
            "supplier": _norm(item.get("supplier")),
            "supplier_id": _norm(item.get("supplier_id")),
            "image_url": _norm(item.get("image_url")),
            "product_url": _norm(item.get("product_url")),
            "description": _norm(item.get("description")),
            "price": item.get("price", ""),
            "supplier_rate": item.get("supplier_rate", ""),
            "supplier_quote_number": _norm(item.get("supplier_quote_number")),
            "supplier_quote_id": _norm(item.get("supplier_quote_id")),
            "stock_on_hand": balances.get(_norm(item.get("id")), 0 if item.get("opening_quantity") == 0 else None),
            "stock_recorded": _norm(item.get("id")) in balances,
            "min_stock": item.get("min_stock") if item.get("item_type") != "service" else None,
            "stock_low": item.get("item_type") != "service" and item.get("min_stock") is not None and _norm(item.get("id")) in balances and balances[_norm(item.get("id"))] < item["min_stock"],
            # compatibility with existing estimate lookup
            "Item": _norm(item.get("part_number")),
            "Description": _norm(item.get("description")),
            "Price": item.get("price", ""),
            "Preferred Vendor": _norm(item.get("supplier") or item.get("manufacturer")),
        }
        row["store_segment"] = item.get("store_segment", "commercial")
        row["category"] = item.get("category", "")
        row["core_return_required"] = item.get("core_return_required") is True
        row["core_charge"] = item.get("core_charge", "")
        row["store_inquiry_only"] = item.get("store_inquiry_only") is True
        for key in ("ship_weight_lb", "ship_length_in", "ship_width_in", "ship_height_in"):
            row[key] = item.get(key, "")
        for key in _PART_REFERENCE_FIELDS + ("list_price_reference", "price_basis", "review_status", "notes"):
            row[key] = item.get(key, "")
        if not priced:
            row = _field_part(row)
        hay = " ".join([row["manufacturer"], row["part_number"], row["description"], row["supplier"], row.get("supplier_quote_number", ""), row["item_type"]]).lower()
        refs = aliases.get(row["id"])
        if refs:
            row["qb_items"] = refs
            hay += " " + " ".join(str(r.get(k) or "") for r in refs for k in ("name","posted_name","part_number","list_id")).lower()
        if qn and qn not in hay:
            continue
        if skip:
            skip -= 1
            continue
        out.append(row)
        if len(out) >= max(1, min(int(limit), 5000)):
            break
    return {"ok": True, "items": out}


@router.post("/parts")
def create_catalog_intake(request: Request, payload: PartPayload, x_api_key: Optional[str] = Header(default=None)):
    _catalog_editor(request, x_api_key)
    catalog_prices(payload, required=True)
    return create_part(request, payload, x_api_key)


def create_part(request: Request, payload: PartPayload, x_api_key: Optional[str] = Header(default=None)):
    with catalog_lock(_parts_path(request)):
        _catalog_editor(request, x_api_key)
        if payload.item_type not in ("part", "service"):
            raise HTTPException(400, "Catalog item must be a part or service")
        if payload.item_type == "service" and payload.min_stock is not None:
            raise HTTPException(400, "Services cannot have stock thresholds")
        path = _parts_path(request)
        data = _read_parts_catalog(path)
        items = data.get("items", []) if isinstance(data, dict) else []
        if payload.moses_catalog_draft:
            from app.services.pds_part_chat import same_part
            if request.session.get("active_platform") != "pds" or getattr(request.state, "auth_role", None) not in ("office", "office_admin"):
                raise HTTPException(403, "Sign in to the PDS office to save this catalog draft")
            if not payload.part_number.strip() or not payload.description.strip():
                raise HTTPException(422, "Enter the full part number and a description")
            if any(same_part(row, payload.part_number, payload.manufacturer) for row in items):
                raise HTTPException(409, "This part already exists in the catalog. Open the existing record to edit it.")
        item = {
            "id": uuid.uuid4().hex,
            "item_type": payload.item_type,
            "manufacturer": _norm(payload.manufacturer),
            "part_number": _norm(payload.part_number),
            **catalog_supplier(request, payload),
            **catalog_prices(payload),
            "description": _norm(payload.description),
            "supplier_quote_number": _norm(payload.supplier_quote_number),
            "supplier_quote_id": _norm(payload.supplier_quote_id),
            "min_stock": payload.min_stock,
            "image_url": _part_https_url(payload.image_url) if not payload.image_url.startswith("/moses/part-image/pds/") else payload.image_url,
            "product_url": _part_https_url(payload.product_url),
        }
        if payload.store_segment not in ("commercial", "residential", "both"):
            raise HTTPException(422, "Invalid storefront section")
        item["store_segment"] = payload.store_segment
        item["category"] = payload.category
        item["core_return_required"] = payload.core_return_required
        item["core_charge"] = _core_amount(payload.core_charge)
        item["store_inquiry_only"] = payload.store_inquiry_only
        for key in ("ship_weight_lb", "ship_length_in", "ship_width_in", "ship_height_in"):
            item[key] = _shipping_measurement(getattr(payload, key))
        for key in _PART_REFERENCE_FIELDS:
            item[key] = _part_reference_value(key, getattr(payload, key))
        items.append(item)
        data = {**data, "items": items}
        atomic_json(path, data)
        return {"ok": True, "item": item}


@router.put("/parts/{part_id}")
def update_part(request: Request, part_id: str, payload: PartPayload, x_api_key: Optional[str] = Header(default=None)):
    with catalog_lock(_parts_path(request)):
        _catalog_editor(request, x_api_key)
        if payload.item_type not in ("part", "service"):
            raise HTTPException(400, "Catalog item must be a part or service")
        if payload.item_type == "service" and payload.min_stock is not None:
            raise HTTPException(400, "Services cannot have stock thresholds")
        path = _parts_path(request)
        data = _read_parts_catalog(path)
        items = data.get("items", []) if isinstance(data, dict) else []
        for i, item in enumerate(items):
            if _norm(item.get("id")) == _norm(part_id):
                if item.get("catalog_archived") is True:
                    raise HTTPException(409, "Restore the import batch before editing this archived part")
                if payload.item_type != item.get("item_type", "part"):
                    raise HTTPException(409, "Catalog item type is fixed after creation; create a new part or service instead")
                item["item_type"] = payload.item_type
                item["manufacturer"] = _norm(payload.manufacturer)
                item["part_number"] = _norm(payload.part_number)
                item.update(catalog_supplier(request, payload, item))
                item["description"] = _norm(payload.description)
                item.update(catalog_prices(payload, item))
                item["supplier_quote_number"] = _norm(payload.supplier_quote_number)
                item["supplier_quote_id"] = _norm(payload.supplier_quote_id)
                item["min_stock"] = payload.min_stock
                item["image_url"] = _part_https_url(payload.image_url) if not payload.image_url.startswith("/moses/part-image/pds/") else payload.image_url
                item["product_url"] = _part_https_url(payload.product_url)
                # Preserve core settings when an older integration omits these optional fields.
                fields_set = getattr(payload, "model_fields_set", getattr(payload, "__fields_set__", set()))
                if "store_segment" in fields_set:
                    if payload.store_segment not in ("commercial", "residential", "both"):
                        raise HTTPException(422, "Invalid storefront section")
                    item["store_segment"] = payload.store_segment
                if "category" in fields_set:
                    item["category"] = payload.category
                if "core_return_required" in fields_set:
                    item["core_return_required"] = payload.core_return_required
                if "core_charge" in fields_set:
                    item["core_charge"] = _core_amount(payload.core_charge)
                if "store_inquiry_only" in fields_set:
                    item["store_inquiry_only"] = payload.store_inquiry_only
                # Older code that omits shipping fields must not erase saved measurements.
                given = getattr(payload, "model_fields_set", getattr(payload, "__fields_set__", set()))
                for key in ("ship_weight_lb", "ship_length_in", "ship_width_in", "ship_height_in"):
                    if key in given:
                        item[key] = _shipping_measurement(getattr(payload, key))
                for key in _PART_REFERENCE_FIELDS:
                    if key in given:
                        item[key] = _part_reference_value(key, getattr(payload, key))
                items[i] = item
                atomic_json(path, {**data, "items": items})
                return {"ok": True, "item": item}
        raise HTTPException(status_code=404, detail="Part not found")


@router.delete("/parts/{part_id}")
def delete_part(request: Request, part_id: str, x_api_key: Optional[str] = Header(default=None)):
    with catalog_lock(_parts_path(request)):
        _catalog_editor(request, x_api_key)
        path = _parts_path(request)
        data = _read_parts_catalog(path)
        items = data.get("items", []) if isinstance(data, dict) else []
        from app.routers.pds_van_stock import _read as _read_van_stock, _path as _van_stock_path
        van_data = _read_van_stock(_van_stock_path(request))
        if any(part_id in v.get('items', {}) for v in van_data['vans'].values()) or any(ev.get('part_id') == part_id for ev in van_data['events']):
            raise HTTPException(409, 'Cannot delete a part linked to van stock')
        if _norm(part_id) in _pds_stock_balances(request):
            raise HTTPException(409, "Cannot delete a part with inventory history; retain the master record")
        items = [x for x in items if _norm(x.get("id")) != _norm(part_id)]
        atomic_json(path, {**data, "items": items})
        return {"ok": True}


class TimeCardRow(BaseModel):
    id: Optional[str] = None
    user: str = ""
    date: str = ""
    start_time: str = ""
    end_time: str = ""
    lunch_taken: bool = False
    lunch_start: str = ""
    lunch_end: str = ""
    notes: str = ""


@router.get("/timecards")
def list_timecards(
    month: Optional[str] = None,
    request: Request = None,
    x_api_key: Optional[str] = Header(default=None),
):
    _require_key(request, x_api_key)
    tc = _timecards(request)

    rows = tc.by_month(month or "")
    totals = defaultdict(float)
    for r in rows:
        user = (r.get("user") or "").strip() or "Unassigned"
        totals[user] += float(r.get("billed_hours") or 0.0)

    totals_list = [{"user": k, "billed_hours": round(v, 2)} for k, v in sorted(totals.items(), key=lambda x: (-x[1], x[0]))]
    return {"ok": True, "timecards": rows, "totals": totals_list}


@router.post("/timecards")
def create_timecard(
    payload: TimeCardRow,
    request: Request = None,
    x_api_key: Optional[str] = Header(default=None),
):
    _require_key(request, x_api_key)
    tc = _timecards(request)
    saved = tc.upsert(payload.model_dump())
    return {"ok": True, "timecard": saved}


@router.put("/timecards/{row_id}")
def update_timecard(
    row_id: str,
    payload: TimeCardRow,
    request: Request = None,
    x_api_key: Optional[str] = Header(default=None),
):
    _require_key(request, x_api_key)
    tc = _timecards(request)
    row = payload.model_dump()
    row["id"] = row_id
    saved = tc.upsert(row)
    return {"ok": True, "timecard": saved}


@router.delete("/timecards/{row_id}")
def delete_timecard(
    row_id: str,
    request: Request = None,
    x_api_key: Optional[str] = Header(default=None),
):
    _require_key(request, x_api_key)
    tc = _timecards(request)
    ok = tc.delete(row_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Timecard not found")
    return {"ok": True}
