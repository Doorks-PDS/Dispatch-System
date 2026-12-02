from xml.etree.ElementTree import ParseError

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from app.services import pds_qbwc as desktop

router = APIRouter(prefix='/desktop')
PRIVATE = {'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'}


class Pairing(BaseModel):
    company_file: str = Field(min_length=1, max_length=512)


class CompanyFileChange(Pairing):
    previous_file: str = Field(min_length=1, max_length=512)


class Confirmation(BaseModel):
    confirm: bool


@router.post('/pair')
def pair(payload: Pairing, request: Request):
    return JSONResponse(desktop.pair(request, payload.company_file), headers=PRIVATE)


@router.post('/company-file')
def update_company_file(payload: CompanyFileChange, request: Request):
    result = desktop.update_company_file(request, payload.company_file, payload.previous_file)
    return JSONResponse(result, headers=PRIVATE)


@router.post('/reset-password')
def reset_password(payload: Confirmation, request: Request):
    if not payload.confirm:
        raise HTTPException(422, 'Confirm the connector password reset.')
    return JSONResponse(desktop.reset_password(request), headers=PRIVATE)


@router.post('/disconnect')
def disconnect(payload: Confirmation, request: Request):
    if not payload.confirm:
        raise HTTPException(422, 'Confirm disconnection first')
    return JSONResponse(desktop.disconnect(request), headers=PRIVATE)


@router.get('/company.qwc')
def profile(request: Request):
    return Response(desktop.profile(request), media_type='application/octet-stream',
                    headers={**PRIVATE, 'Content-Disposition': 'attachment; filename="Doorks-PDS.qwc"'})


# Web Connector probes the profile's AppURL before it starts a SOAP session.
@router.api_route('/service', methods=['GET', 'HEAD'], response_class=PlainTextResponse, include_in_schema=False)
@router.get('/help', response_class=PlainTextResponse)
def help_page():
    return 'Open Doorks > QuickBooks Hub > Setup to view the last company verification.'


@router.post('/service')
async def service(request: Request):
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > desktop.LIMIT:
            raise HTTPException(413, 'SOAP envelope too large')
        data.extend(chunk)
    try:
        xml = await run_in_threadpool(desktop.exchange, request, bytes(data))
    except (ParseError, ValueError):
        raise HTTPException(400, 'Invalid Web Connector request') from None
    return Response(xml, media_type='text/xml', headers=PRIVATE)
