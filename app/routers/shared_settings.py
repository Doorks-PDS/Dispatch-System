from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Header, HTTPException, Request, Response
from pydantic import BaseModel
from app.routers.pds_office_reports import require_rollup_pin
from app.services.pds_payroll import revision

router = APIRouter(prefix="/shared-settings", tags=["shared-settings"])


def _store(request: Request):
    return request.app.state.shared_settings_store


def _require(request: Request, x_api_key: Optional[str]):
    return request.app.state.require_key(x_api_key, request)


class SharedSettingsUpdate(BaseModel):
    rollup_profiles: Optional[Dict[str, Any]] = None
    pto_bank: Optional[Dict[str, Any]] = None
    ot_bank: Optional[Dict[str, Any]] = None


@router.get("")
def get_shared_settings(request: Request, response: Response, x_api_key: Optional[str] = Header(default=None)):
    _require(request, x_api_key)
    response.headers["Cache-Control"] = "private, no-store"
    try:
        require_rollup_pin(request)
    except HTTPException:
        return {"ok": True, "settings": {}}
    data = _store(request).get_all()
    names = set().union(*(data[k] for k in (*_store(request).sections, "payroll_history")))
    return {"ok": True, "settings": {**data, "revisions": {n: revision(data, n) for n in names},
                                     "empty_revision": revision({}, "")}}


@router.put("")
def update_shared_settings(request: Request, payload: SharedSettingsUpdate, x_api_key: Optional[str] = Header(default=None)):
    _require(request, x_api_key)
    require_rollup_pin(request)
    if "rollup_profiles" in payload.model_fields_set:
        raise HTTPException(409, "Open Edit Wage in Payroll or Roll Up to record a wage change.")
    return {"ok": True, "settings": _store(request).update_all(payload.model_dump(exclude_unset=True))}


@router.put("/{section}")
def update_shared_settings_section(request: Request, section: str, payload: Dict[str, Any], x_api_key: Optional[str] = Header(default=None)):
    _require(request, x_api_key)
    require_rollup_pin(request)
    if section == "rollup_profiles":
        raise HTTPException(409, "Open Edit Wage in Payroll or Roll Up to record a wage change.")
    try:
        return {"ok": True, "settings": _store(request).update_section(section, payload)}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
