"""Atlas Learning. Training sessions and Stripe ledgers are independent of staff access."""
import hmac
import os
import secrets
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from fastapi import APIRouter, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from app.routers.workspaces import guard
from app.services.atlas_training_host import REG, WORKBOOK, actor_from_session, checkout_links, create_member, host, import_payload, install, installed_edition, issue_session, token_hash
from app.services.atlas_training_policy import LearningError, learner_payload, need
from app.services.atlas_training_i18n import allowed_locale, localized_catalog, localized_course

router = APIRouter()
API = '/api/atlas-learning'
STATIC = Path(__file__).resolve().parents[2] / 'static/atlas_courses'


def mode():
    return 'live' if os.getenv('ATLAS_TRAINING_MODE') == 'live' else 'test'


class Data(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)


class Signup(Data):
    name: str = Field(min_length=1,max_length=100)
    invite: str = Field(default='',max_length=128)
    testPass: str = Field(default='',max_length=128)


class Login(Data):
    key: str = Field(min_length=16,max_length=128)


class Checkout(Data):
    productId: str = Field(min_length=1,max_length=48)
    requestId: str = Field(min_length=10,max_length=100)


class Review(Data):
    answer: int = Field(ge=0,le=12)
    practiceReviewed: bool
    version: str = Field(max_length=64)


class Assessment(Data):
    responses: dict[str,int] = Field(max_length=100)
    requestId: str = Field(min_length=10,max_length=100)
    version: str = Field(max_length=64)


def local_write(r):
    origin = r.headers.get('origin','')
    need(r.headers.get('x-atlas-learning') == '1' and
         (not origin or urlsplit(origin).netloc == r.url.netloc), 'authorization','Reload My learning and try again')


def ctx(r):
    if r.method=='POST':
        local_write(r)
    return host(r.app.state.data_dir,mode())


def ident(r,service):
    return service.store.run(lambda st: actor_from_session(st,r.cookies.get('atlas_learner_'+mode(),'')))


def private(body):
    return JSONResponse(body,headers={'Cache-Control':'private, no-store','Referrer-Policy':'no-referrer'})


def cookie(r,token,result):
    response = private(result)
    response.set_cookie('atlas_learner_'+mode(),token,httponly=True,samesite='lax',max_age=30*86400,
                        secure=r.url.scheme=='https' or os.getenv('RENDER')=='true',path=API)
    return response


def allow_attempt(service,r,kind,limit):
    key = token_hash((r.client.host if r.client else '')+kind)
    now = int(time.time())
    def apply(st):
        rates = st.setdefault('rate',{})
        for k in [k for k,v in rates.items() if v[0]<now-600]:
            del rates[k]
        slot = rates.setdefault(key,[now,0])
        need(slot[1]<limit,'rate_limit','Too many attempts. Try again in ten minutes.')
        slot[1] += 1
    service.store.run(apply)


def training_error(request,exc):
    status = {'authentication':401,'authorization':403,'access':403,'not_found':404,'rate_limit':429,
              'configuration':503,'checkout_disabled':503,'conflict':409,'seat_limit':409}.get(exc.code,400)
    return JSONResponse({'detail':str(exc)},status_code=status,headers={'Cache-Control':'no-store'})


@router.get('/learning')
def learning():
    return FileResponse(STATIC/'index.html',headers={'Cache-Control':'no-cache','Referrer-Policy':'no-referrer'})


@router.get('/learning/business')
def business_workshop():
    """Public practice cases, independent of course purchases and learner records."""
    return FileResponse(STATIC/'business.html',headers={'Cache-Control':'no-cache','Referrer-Policy':'no-referrer'})


@router.get('/learning/course/{course_id}')
def localized_player(course_id:str):
    need(any(c['id']==course_id for c in REG['courses']),'not_found','Unknown course')
    return FileResponse(STATIC/'course.i18n.html',headers={'Cache-Control':'no-cache','Referrer-Policy':'no-referrer'})


@router.get(API+'/catalog')
def catalog(r:Request,locale:str='en'):
    edition = installed_edition(getattr(r.app.state,'data_dir',None))
    return {'mode':mode(),'availableProducts':list(checkout_links(mode())) if edition else [],
            'contentEdition':edition,'translatedCourses':edition == REG['version'],
            'locale':allowed_locale(REG,locale),'locales':REG['locales'],'courses':localized_catalog(REG,locale),
            'products':[{k:p[k] for k in ('id','name','courseIds','priceCents')} for p in REG['products']
                        if p.get('salesChannel')!='inquiry']}


@router.post(API+'/register')
def register(r:Request,data:Signup):
    svc,*_ = ctx(r)
    allow_attempt(svc,r,'register',30)
    if mode()=='test' and not data.invite:
        test_key=os.getenv('ATLAS_TRAINING_TEST_PASS','')
        if not (test_key and hmac.compare_digest(test_key,data.testPass)):
            guard(r,'sdc','software_leads')
    need(data.name.strip(),'input','Enter a learner name')
    token,key=svc.store.run(lambda st:create_member(st,data.name.strip(),data.invite))
    return cookie(r,token,{'accessKey':key})


@router.post(API+'/login')
def login(r:Request,data:Login):
    svc,*_=ctx(r)
    allow_attempt(svc,r,'login',60)
    def apply(st):
        uid=st.get('credentials',{}).get(token_hash(data.key))
        need(uid,'authentication','Check your learning access key')
        return issue_session(st,uid)
    return cookie(r,svc.store.run(apply),{'ok':True})


@router.post(API+'/logout')
def logout(r:Request):
    svc,*_=ctx(r)
    svc.store.run(lambda st: st.get('sessions',{}).pop(token_hash(r.cookies.get('atlas_learner_'+mode(),'')),None))
    response=private({'ok':True})
    response.delete_cookie('atlas_learner_'+mode(),path=API)
    return response


@router.get(API+'/me')
def me(r:Request):
    need(r.cookies.get("atlas_learner_"+mode()),"authentication","Sign in to My learning")
    svc,_,links,_=ctx(r)
    actor=ident(r,svc)
    def view(st):
        courses=set()
        orders=[]
        now = svc.clock()
        invites = {}
        for invitation in st.get('invites', {}).values():
            if invitation['until'] > time.time():
                key = invitation['order']
                invites[key] = invites.get(key, 0) + 1
        for o in st['orders'].values():
            if o['organizationId']!=actor.organization_id:
                continue
            if actor.user_id in o['assignments'] and o['state']=='paid':
                if datetime.fromisoformat(o['expiresAt'])>now:
                    courses.update(o['courseIds'])
            if o['purchaserId']==actor.user_id:
                summary = {k:o.get(k) for k in ('id','state','seats','productId','taxCents','paidTotalCents','expiresAt')}
                summary.update(assigned=len(o['assignments']), invited=invites.get(o['id'], 0))
                if o['state']=='paid' and datetime.fromisoformat(o['expiresAt'])<=now:
                    summary['expired']=True
                # Only a purchaser can resume their original, still-unpaid request.
                # A changed payment link or price must be reviewed before retrying.
                if o['state'] in ('prepared','checkout_ready'):
                    current=links.get(o['productId'])
                    if current and o.get('paymentLinkId',current['id'])==current['id'] and (
                            o['unitPriceCents']==svc.products[o['productId']]['priceCents'] and
                            o['catalogVersion']==svc.catalog['version'] and not o.get('sessionId')):
                        summary['resumeRequestId']=o['requestId']
                orders.append(summary)
        return {'name':st['members'][actor.user_id]['name'],'courses':sorted(courses),'orders':orders[::-1],
                'availableProducts':list(links) if svc.enabled else [],'mode':mode()}
    return private(svc.store.run(view))


@router.post(API+'/checkout')
def checkout(r:Request,data:Checkout):
    svc,_,links,_=ctx(r)
    actor=ident(r,svc)
    allow_attempt(svc,r,'checkout',100)
    link=links.get(data.productId,{})
    url=urlsplit(link.get('url',''))
    need(url.scheme=='https' and url.netloc=='buy.stripe.com' and not url.query and not url.fragment
         and url.path.startswith('/test_')==(mode()=='test') and link.get('id','').startswith('plink_'),
         'checkout_disabled','Checkout is unavailable for this product')
    order=svc.prepare_order(actor,data.productId,1,data.requestId)
    def bind(st):
        o=svc._owned_order(st,actor,order['id'])
        need(o['state'] in ('prepared','checkout_ready'),'conflict','Check My learning for this order')
        need(o.get('paymentLinkId',link['id'])==link['id'],'conflict','This checkout link changed')
        o.update(state='checkout_ready',paymentLinkId=link['id'])
    svc.store.run(bind)
    return private({'url':url.geturl()+'?'+urlencode({'client_reference_id':order['id']})})


@router.post(API+'/webhooks/stripe')
@router.post(API+'/webhooks/stripe-live')
async def webhook(r:Request):
    target='live' if r.url.path.endswith('-live') else 'test'
    svc,*_=host(r.app.state.data_dir,target)
    raw=await r.body()
    need(len(raw)<=1_000_000,'input','Event too large')
    return svc.handle_webhook(raw,r.headers.get('stripe-signature',''))


@router.post(API+'/orders/{order_id}/invite')
def invite(r:Request,order_id:str):
    svc,*_=ctx(r)
    actor=ident(r,svc)
    token=secrets.token_urlsafe(32)
    def apply(st):
        o=svc._owned_order(st,actor,order_id)
        svc._active(o)
        invitations=st.setdefault('invites',{})
        now=int(time.time())
        pending=sum(v['order']==order_id and v['until']>now for v in invitations.values())
        need(len(o['assignments'])+pending<o['seats'],'seat_limit','All seats are assigned or invited')
        invitations[token_hash(token)]={'order':order_id,'until':now+7*86400}
    svc.store.run(apply)
    return private({'invite':token})


@router.get(API+'/courses/{course_id}')
def course(r:Request,course_id:str,locale:str='en'):
    svc,courses,_,edition=ctx(r)
    actor=ident(r,svc)
    svc.access(actor,course_id)
    selected=allowed_locale(REG,locale)
    c=localized_course(REG,edition,courses[course_id],selected)
    return private({'locale':selected,'course':learner_payload(c),'progress':svc.progress(actor,course_id,c['version'])})


@router.post(API+'/courses/{course_id}/modules/{module_id}')
def module(r:Request,course_id:str,module_id:str,data:Review):
    svc,*_=ctx(r)
    return private(svc.record_module(ident(r,svc),course_id,data.version,module_id,data.answer,data.practiceReviewed))


@router.post(API+'/courses/{course_id}/assessment')
def assessment(r:Request,course_id:str,data:Assessment):
    svc,*_=ctx(r)
    actor=ident(r,svc)
    allow_attempt(svc,r,'assessment',60)
    return private(svc.submit_final(actor,course_id,data.version,data.responses,data.requestId))


@router.get(API+'/courses/{course_id}/completion')
def completion(r:Request,course_id:str,version:str):
    svc,*_=ctx(r)
    return private(svc.completion_record(ident(r,svc),course_id,version))


@router.get(API+'/courses/{course_id}/workbook')
def workbook(r:Request,course_id:str):
    svc,_,_,edition=ctx(r)
    svc.access(ident(r,svc),course_id)
    return FileResponse(edition/WORKBOOK,filename='Atlas-Learning-Workbook.pdf',headers={'Cache-Control':'private, no-store'})


@router.post(API+'/admin/import')
async def admin_import(r:Request, archive:UploadFile):
    guard(r,'sdc','software_leads')
    local_write(r)
    data=await archive.read(16_000_001)
    need(len(data)<=16_000_000,'input','Choose the smaller private import ZIP inside the course handoff')
    install(Path(r.app.state.data_dir)/'atlas_training',import_payload(data))
    host.cache_clear()
    service,courses,_,_=ctx(r)
    return private({'installed':len(courses),'version':service.catalog['version']})
