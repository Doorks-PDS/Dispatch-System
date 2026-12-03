from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from pydantic import BaseModel, Field, StrictBool
from app.services import pds_business_mail as mail

router = APIRouter(prefix='/pds-business-mail', tags=['pds-business-mail'])


class Approval(BaseModel):
    version: int = Field(ge=1)
    approve: StrictBool


@router.get('')
def index(request: Request):
    return dict(settings=mail.settings(request), items=mail.history(request))


@router.get('/directory')
def directory(request: Request):
    return {'items': mail.directory(request)}


from datetime import date
from app.services import pds_mail_workspace as workspace


@router.get('/customers')
def customer_directory(request: Request):
    return {'items':workspace.customers(request)}


@router.get('/activity')
def sent_activity(request: Request,start: date,end: date):
    return {'items':workspace.activity(request,start,end)}


class ComposeHelp(BaseModel):
    instruction: str=Field(min_length=1,max_length=3500)
    customer_id: str=Field(default='',max_length=160)


@router.post('/compose-assist')
def compose_help(request: Request,payload: ComposeHelp):
    return workspace.assist(request,payload.instruction,payload.customer_id)


@router.get('/{ident}')
def load(ident: str, request: Request):
    return mail.load(request, ident)


@router.put('/{ident}')
def save(ident: str, payload: mail.Draft, request: Request):
    return mail.save(request, ident, payload)


@router.post('/{ident}/file')
async def attach(ident: str, request: Request, file: UploadFile = File(...)):
    mail.path_for(request, ident)
    try:
        raw = await file.read(mail.MAX_FILE_BYTES + 1)
        if len(raw) > mail.MAX_FILE_BYTES:
            raise HTTPException(413, 'Choose a file up to 4 MB.')
        item = mail.files.save(request, ident, file.filename, raw)
        return {'id': item['id'], 'filename': item['name']}
    finally:
        await file.close()


@router.post('/{ident}/send')
def send(ident: str, payload: Approval, request: Request):
    if not payload.approve:
        raise HTTPException(422, 'Confirm this email before sending.')
    return mail.submit(request, ident, payload.version)
