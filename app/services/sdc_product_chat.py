"""Review one local SDC product at a time using the existing workspace catalog."""
from hashlib import sha256
from hmac import compare_digest
import json
import re

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from app.services import catalog_requests as commands, moses_actions
from app.services.file_transaction import file_transaction

router = APIRouter(prefix='/parts-action/sdc')


class Decision(BaseModel):
    model_config=ConfigDict(extra='forbid')
    command:str=Field(min_length=1,max_length=1200)
    token:str=Field(pattern=r'^[0-9a-f]{64}$')


def _proposal(command):
    if re.search(r'\b(?:pds|moses|doorks|storefront|online|web|public|listing|order|sdc to)\b',command,re.I):
        return
    if change:=commands.replacement(command):
        code=commands.exact_sku(change['target'])
        if re.fullmatch(commands.SKU,code) and any(c.isdigit() for c in code):
            return False,code,change['words']
    fields=commands.create(command)
    if fields and set(fields)<={'part_number','description'}:
        return True,fields['part_number'],fields.get('description','')


def _review(req,command,token=None,apply=False):
    from app.routers import workspaces
    moses_actions._guard(req,'sdc')
    actor=req.state.auth_user
    if not isinstance(actor,dict) or not actor.get('id') or actor.get('role','office_admin')!='office_admin':
        raise HTTPException(403,'SDC office admin required.')
    workspaces.guard(req,'sdc','products')
    target=_proposal(command)
    if not target:
        raise HTTPException(422,'Use a single exact SDC SKU and description.')
    new,code,value=target
    key=code.casefold()
    with workspaces._lock:
        path=workspaces.location(req,'sdc','products')
        with file_transaction(path):
            rows=workspaces.load(path)
            matches=[r for r in rows if key in {str(r.get(k) or '').strip().casefold() for k in ('part_number','sku')}]
            pending=workspaces.load(moses_actions._paths(req,'sdc')[1])
            if any(r.get('kind')=='create_catalog_part' and r.get('state') in ('pending','executing','needs_review')
                   and str(r.get('details',{}).get('part_number','')).strip().casefold()==key for r in pending):
                raise HTTPException(409,'Another product request for this SKU already needs review.')
            if new and matches:
                raise HTTPException(409,'This SKU already exists in SDC. Open Products to review it.')
            if not new and len(matches)!=1:
                raise HTTPException(409,'Check Products for a single matching SDC SKU.')
            row=matches[0] if matches else {}
            if not new:
                if (not row.get('id') or row.get('active') is False or row.get('archived') or row.get('inactive')
                    or row.get('deleted') or row.get('deleted_at') or row.get('archived_at')
                    or str(row.get('status','')).lower() in {'inactive','deleted','archived'}
                    or sum(r.get('id')==row['id'] for r in rows)!=1
                    or str(row.get('sku') or row.get('part_number')).strip().casefold()!=key):
                    raise HTTPException(409,'Check this product and its status with the office before editing.')
            if not value:
                raise HTTPException(422,'Include the product description.')
            before=str(row.get('description') or '')
            if before.strip()==value:
                raise HTTPException(409,'This SDC product already has that description.')
            digest=sha256(json.dumps(['sdc','products',str(actor['id']),new,code,value,row],sort_keys=True).encode()).hexdigest()
            if token is not None and not compare_digest(digest,token):
                raise HTTPException(409,'Product changed. Start a fresh review.')
            out=dict(customer=' · '.join(filter(None,[code,row.get('name')])),current=before,value=value,applied=apply,
                     label='New SDC product' if new else 'Product description',
                     note='The description will also be the product name. Review pricing in Products before quoting.' if new
                     else 'Only this SDC product description changes. Pricing and stock stay the same.')
            if apply:
                if not token:
                    raise HTTPException(409,'Review this product first.')
                if new:
                    workspaces.create('sdc','products',workspaces.Record(data=dict(sku=code,name=value,description=value)),req)
                else:
                    workspaces.update('sdc','products',row['id'],workspaces.Record(data={'description':value}),req)
            if token is None:
                out['token']=digest
            return out


@router.post('/preview')
def preview(request:Request, response:Response, payload:Decision):
    response.headers['Cache-Control']='private, no-store'
    return _review(request,payload.command,payload.token)


@router.post('/apply')
def save(request:Request, response:Response, payload:Decision):
    response.headers['Cache-Control']='private, no-store'
    return _review(request,payload.command,payload.token,True)


def chat(req,payload):
    if (req.session.get('active_platform')!='sdc' or getattr(req.state,'auth_role',None)!='office_admin'
        or getattr(getattr(payload,'task_context',None),'attachment_id',None) or not getattr(req.app.state,'data_dir',None)):
        return
    command=payload.message.strip()
    if len(command)>1200:
        return
    last=(getattr(payload,'history',[]) or [{}])[-1]
    prev=re.match(r'^(?:Describe|Review) (new|existing) SDC product ('+commands.SKU+r')\.',last.get('content',''))
    correction=re.fullmatch(r'(?:actually[, ]+)?(?:description(?: is|:)?|use|make (?:it|that)|say) (.+?)(?: instead)?[.!]?',command,re.I)
    if last.get('role')=='assistant' and prev and correction and commands.safe_words(correction[1]):
        command=('Create product '+prev[2]+': ' if prev[1]=='new' else 'Set product '+prev[2]+' description to ')+correction[1]
    if not (target:=_proposal(command)):
        return
    new,code,value=target
    reply=dict(workspace='sdc',read_only=True,matches=[],navigation=[])
    if not value:
        return dict(reply,answer='Describe new SDC product '+code+'. Start with “Description is” and the product name.')
    try:
        out=_review(req,command)
    except HTTPException as e:
        return dict(reply,answer=str(e.detail) if e.status_code!=503 else 'Open SDC Products for this change. Chat actions are disabled.')
    action=dict(target='directory_change',collection='parts',label='Review product change',command=command,token=out['token'])
    reply.update(navigation=[action],editor_preview=[out['label'],out['current'] or 'Not set',value],
                 answer='Review '+('new' if new else 'existing')+' SDC product '+code+'. Nothing has been saved.')
    return reply
