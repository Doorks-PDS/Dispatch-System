"""Pickup paperwork, scoped to the assigned PDS task and its occurrence."""
import hashlib
import json
import os
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse

from app.routers import pds_calendar_tasks as tasks
from app.routers.pds_scheduling import _identity, _current_employee_id
from app.services.file_transaction import atomic_write_text, file_transaction
from app.services.pds_job_visibility import visible_job
from app.services.pds_roles import can_view_prices

router = APIRouter(prefix="/tasks")
MAX_BYTES = 12 * 1024 * 1024


def authorized(request, key, rows):
    user, role = _identity(request)
    row = rows.get(str(key))
    if not row or row.get("deleted") or (not can_view_prices(request, role) and row["employee_id"] != _current_employee_id(request,user)):
        raise HTTPException(404,"Pickup task unavailable.")
    return row, user


def slip_type(raw):
    if raw.startswith(b"%PDF-"): return "application/pdf", ".pdf"
    if raw.startswith(b"\xff\xd8\xff"): return "image/jpeg", ".jpg"
    if raw.startswith(b"\x89PNG\r\n\x1a\n"): return "image/png", ".png"
    if raw.startswith(b"RIFF") and raw[8:12] == b"WEBP": return "image/webp", ".webp"
    if raw[4:8] == b"ftyp" and raw[8:12] in {b"heic",b"heix",b"mif1"}: return "image/heic", ".heic"
    raise HTTPException(422,"Choose a PDF, JPEG, PNG, WebP or HEIC packing slip.")


def location(request, key, filename):
    return Path(request.app.state.data_dir)/"pds_pickup_slips"/str(key)/filename


@router.post("/{key}/slips")
async def attach(key: UUID, request: Request, file: UploadFile, on: date | None = None):
    path = tasks.path_for(request)
    authorized(request,key,tasks.read(path))
    raw = await file.read(MAX_BYTES+1)
    if len(raw)>MAX_BYTES:
        raise HTTPException(413,"The packing slip must be 12 MB or smaller.")
    mime, ext = slip_type(raw)
    digest = hashlib.sha256(raw).hexdigest()
    dest = location(request,key,digest+ext)
    with file_transaction(path):
        rows = tasks.read(path)
        row,user = authorized(request,key,rows)
        if not row.get("po_id"):
            raise HTTPException(409,"Link a purchase order before adding pickup paperwork.")
        recurring = row.get("repeat_months") or row.get("repeat_days")
        day = on.isoformat() if on else row.get("date") or ""
        if recurring and (not on or (day not in row.get("completed_dates",{}) and day not in tasks.open_dates(row,on,on))):
            raise HTTPException(422,"Choose a scheduled pickup date.")
        if not recurring and day != (row.get("date") or ""):
            raise HTTPException(409,"The pickup date changed.")
        slips = row.setdefault("slips",[])
        if not any(s["id"]==digest and s["date"]==day for s in slips):
            dest.parent.mkdir(parents=True,exist_ok=True)
            if not dest.exists():
                with tempfile.NamedTemporaryFile(dir=dest.parent,delete=False) as tmp:
                    tmp.write(raw)
                    tmp.flush()
                    os.fsync(tmp.fileno())
                os.replace(tmp.name,dest)
            slips.append(dict(id=digest,date=day,name=Path(file.filename or "Packing slip").name[:180],
                              stored=digest+ext,mime=mime,by=str(user["id"]),at=datetime.now(timezone.utc).isoformat()))
            row["revision"] += 1
            atomic_write_text(path,json.dumps(rows))
        return visible_job(request, tasks.view(row,day))


@router.get("/{key}/slips/{digest}")
def download(key: UUID, digest: str, request: Request):
    row,_ = authorized(request,key,tasks.read(tasks.path_for(request)))
    if not can_view_prices(request):
        raise HTTPException(403,"Only Office or Office Admin may open original packing slips.")
    item = next((s for s in row.get("slips",[]) if s["id"]==digest),None)
    if not item:
        raise HTTPException(404,"Packing slip unavailable.")
    return FileResponse(location(request,key,item["stored"]),filename=item["name"],media_type=item["mime"],
                        headers={"Cache-Control":"private, no-store","X-Content-Type-Options":"nosniff"})


@router.get("/{key}/purchase-order")
def pickup_order(key: UUID, request: Request):
    from app.routers.pds_purchase_orders import _paths, _read, _visible_order
    row,_ = authorized(request,key,tasks.read(tasks.path_for(request)))
    order = next((p for p in _read(_paths(request,create=False)[0],[]) if p.get("id") == row.get("po_id") and row.get("po_id")),None)
    if not order:
        raise HTTPException(404,"Linked purchase order unavailable.")
    order = _visible_order(request, order)
    lines = order.get("line_items") or []
    if isinstance(lines,str):
        try:
            lines = json.loads(lines)
        except ValueError:
            lines = []
    items = [{"part":line.get("part_number") or line.get("item") or "",
              "description":line.get("description") or "", "quantity":line.get("quantity") or line.get("qty") or ""}
             for line in lines if isinstance(line,dict)] if isinstance(lines,list) else []
    return {"number":order["po_number"],"supplier":order.get("vendor",""),"job_number":row.get("job_number",""),
            "status":order.get("status",""),"items":items,"description":order.get("description","") if not items else ""}
