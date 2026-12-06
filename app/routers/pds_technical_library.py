"""Authenticated staff references; no public storefront or catalog writes."""
from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import APIRouter, Request, UploadFile, File, Form, Query
from fastapi.responses import Response, RedirectResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from app.services import pds_technical_library as library

@asynccontextmanager
async def lifespan(app):
    from app.services.pds_reference_watch import WeeklyWorker
    worker = WeeklyWorker(app.state.data_dir)
    worker.start()
    try:
        yield
    finally:
        worker.stop()


router = APIRouter(prefix=library.API, tags=["PDS technical documents"], lifespan=lifespan)


class LinkRequest(BaseModel):
    document_id: str = Field(min_length=64, max_length=64)
    part_id: str = Field(min_length=1, max_length=200)
    relation: str = "exact_part"
    applicability: str = Field(min_length=1, max_length=2500)


class ReviewRequest(BaseModel):
    pages: list[int] = Field(min_length=1, max_length=30)
    applicability: str = Field(min_length=1, max_length=2500)
    evidence: str = Field(min_length=1, max_length=2500)
    confirmation: bool = False


@router.get("/documents")
def listing(request: Request, q: str = "", manufacturer: str = "", part_number: str = "",
            document_type: str = "", offset: int = Query(0, ge=0), limit: int = Query(30, ge=1, le=100)):
    return library.listing(request, q, manufacturer, part_number, document_type, offset, limit)


@router.get("/parts/{part_id}")
def part_documents(part_id: str, request: Request):
    return library.part_documents(request, part_id)


@router.get("/documents/{document_id}")
def document(document_id: str, request: Request):
    doc, links = library.document(request, document_id)
    return {"document": library._public_document(doc, links),
            "can_manage": getattr(request.state, "auth_role", None) in library.WRITE_ROLES}


@router.get("/documents/{document_id}/file")
def file(document_id: str, request: Request):
    source = next((d for d in library.manufacturer_references() if d["id"] == document_id), None)
    if source and not getattr(request.app.state, "pds_technical_seed", None):
        library.guard(request)
        return RedirectResponse(source["source_url"], status_code=307)
    raw = library.pdf_bytes(request, document_id)
    return Response(raw, media_type="application/pdf", headers={
        "Content-Disposition": 'inline; filename="pds-reference-' + document_id[:12] + '.pdf"',
        "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "sandbox; default-src 'none'"})


@router.get("/documents/{document_id}/pages")
def pages(document_id: str, request: Request, page: int = Query(1, ge=1)):
    return library.page_text(request, document_id, [page])


@router.post("/uploads")
async def upload(request: Request, file: UploadFile = File(...), part_id: str = Form(...),
                 title: str = Form(...), document_type: str = Form(...),
                 manufacturer: str = Form(""), document_number: str = Form(""), revision: str = Form(""),
                 models: str = Form(""), source_url: str = Form(""),
                 applicability: str = Form(...), relation: str = Form("exact_part")):
    library.guard(request, True)
    raw = await file.read(library.MAX_UPLOAD + 1)
    try:
        return await run_in_threadpool(library.upload, request, raw, part_id=part_id, title=title,
                                      document_type=document_type, manufacturer=manufacturer,
                                      document_number=document_number, revision=revision, models=models,
                                      source_url=source_url, applicability=applicability,
                                      relation=relation, filename=file.filename or "")
    finally:
        await file.close()


@router.post("/links")
def attach(payload: LinkRequest, request: Request):
    return library.attach(request, **payload.model_dump())


@router.post("/links/{link_id}/verify")
def verify(link_id: str, payload: ReviewRequest, request: Request):
    return library.verify(request, link_id, **payload.model_dump())


@router.delete("/links/{link_id}")
def unlink(link_id: str, request: Request):
    return library.unlink(request, link_id)


class PartsNotes(BaseModel):
    notes: str = Field(max_length=16000)
    intent: str = Field(pattern="^(used|required|estimate|invoice)$")
    refine: bool = False


@router.post("/field-parts")
def field_parts(payload: PartsNotes, request: Request):
    from app.services.pds_field_parts import suggestions
    return suggestions(request, payload.notes, payload.intent, payload.refine)


@router.get("/weekly-index")
def weekly_index(request: Request, q: str = Query("", max_length=200), offset: int = Query(0, ge=0)):
    from app.services.pds_reference_watch import search
    library.guard(request)
    return search(request.app.state.data_dir, q, offset)


@router.get("/staff-manuals/{role}")
def staff_manual(role: str, request: Request):
    from pathlib import Path
    from fastapi import HTTPException
    from fastapi.responses import FileResponse
    library.guard(request)
    if role not in {"tech", "lead", "hybrid", "office"}:
        raise HTTPException(404, "Unknown manual")
    path = Path(__file__).resolve().parents[1] / "resources" / "staff_manuals" / f"pds-{role}-guide.pdf"
    return FileResponse(path, media_type="application/pdf", headers={"Cache-Control": "private"})
