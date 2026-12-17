"""Private Atlas advertising workspace. Only an explicit reviewed send can deliver mail."""
import re
from typing import Literal
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.routers.doorks_storefront import _atlas_marketing_audit, _atlas_marketing_guard
from app.services import atlas_campaign_research as research, atlas_campaigns as campaigns
from app.services.sdc_mail_intake import receiving_address

router = APIRouter(prefix='/sdc/advertising', dependencies=[Depends(_atlas_marketing_guard)])
Cadence = Literal['Manual','Daily','Weekly']


class Schedule(BaseModel):
    cadence: Cadence = 'Manual'


class Brief(Schedule):
    query: str = Field('',max_length=450)
    industry: str = Field('',max_length=100)
    area: str = Field('',max_length=140)
    companies: str = Field('',max_length=240)


class Draft(BaseModel):
    subject: str = Field(min_length=1,max_length=240)
    body: str = Field(min_length=1,max_length=12000)
    address: str = Field('',max_length=400)
    segment: str = Field('',max_length=100)
    version: int = Field(0,ge=0)
    offer: str | None = Field(None,max_length=80)
    direction: str = Field('',max_length=600)
    report_id: str = Field('',max_length=80)


class WritingBrief(BaseModel):
    offer: str = Field(max_length=80)
    direction: str = Field('', max_length=600)
    report_id: str = Field('', max_length=64)


WRITING_DEFAULTS = dict(offer='Door service software', voice='Use plain language. Show one real workflow and invite a reply or a short demo.',
                        invitation='Invite the reader to a short demo using an example from their shop.')


class WritingSettings(BaseModel):
    revision: int = Field(ge=0)
    offer: str = Field(max_length=80)
    voice: str = Field(max_length=450)
    invitation: str | None = Field(None,max_length=220)


class RestoreSettings(BaseModel):
    revision: int = Field(ge=0)
    restore: int = Field(ge=0)


@router.get('/writing-settings')
def writing_settings(request: Request):
    from app.services import workspace_revisions as revisions
    version, settings = revisions.current(request,'campaign-writing',WRITING_DEFAULTS)
    return dict(revision=version,settings={**WRITING_DEFAULTS,**settings},history=revisions.history(request,'campaign-writing'))


@router.put('/writing-settings')
def update_writing(request: Request, data: WritingSettings):
    from app.services import workspace_revisions as revisions
    if data.offer not in campaigns.TEMPLATES:
        raise HTTPException(422,'Choose a campaign offer.')
    revisions.store(request,'campaign-writing',data.revision,dict(offer=data.offer,voice=data.voice.strip(),
                    invitation=data.invitation.strip() if data.invitation is not None else writing_settings(request)['settings']['invitation']),WRITING_DEFAULTS)
    return writing_settings(request)


@router.post('/writing-settings/restore')
def restore_writing(request: Request, data: RestoreSettings):
    from app.services import workspace_revisions as revisions
    revisions.store(request,'campaign-writing',data.revision,None,WRITING_DEFAULTS,data.restore)
    return writing_settings(request)


@router.post('/compose')
def compose(request: Request, data: WritingBrief):
    settings=writing_settings(request)['settings']
    return campaigns.compose(request.app.state.data_dir, data.offer, data.direction, data.report_id, voice=settings['voice'],invitation=settings['invitation'])


class Approval(BaseModel):
    token: str = Field(pattern='^[a-f0-9]{64}$')


class Audience(BaseModel):
    name: str = Field(min_length=1,max_length=75)


class Subscriber(BaseModel):
    email: str = Field(min_length=3,max_length=254)
    permission: str = Field(min_length=5,max_length=300)


@router.get('')
def dashboard(request:Request):
    return {**campaigns.summary(request.app.state.data_dir),'forward_to':receiving_address(),'proof_recipient':campaigns.proof_recipient(request)}


class Proof(BaseModel):
    version: int = Field(ge=0)


@router.post('/drafts/{ident}/test')
def test_send(request:Request, ident:str, data:Proof):
    return campaigns.proof(request,ident,data.version)


@router.get('/connection')
def connection():
    return campaigns.connection()


@router.post('/sender/dns')
def sender_dns(verify:bool=False):
    return campaigns.domain_details(verify)


@router.post('/audiences')
def create_audience(data:Audience):
    name = campaigns.PREFIX+' '.join(data.name.split())
    if name == campaigns.PREFIX:
        raise HTTPException(422,'Enter an audience name.')
    current = campaigns.connection()['segments']
    existing = next((s for s in current if s['name'].casefold()==name.casefold()),None)
    if existing:
        return existing
    new = campaigns.provider('POST','/segments',data={'name':name})
    return dict(name=name,id=new['id'])


@router.post('/audiences/{segment}/subscribers')
def add_subscriber(segment:UUID, data:Subscriber, request:Request):
    segment = str(segment)
    email = data.email.strip().lower()
    if not research.EMAIL.fullmatch(email) or not data.permission.strip() or len(data.permission.strip())<5:
        raise HTTPException(422,'Enter the email and where this person opted in to Atlas marketing.')
    if segment not in {s['id'] for s in campaigns.connection()['segments']}:
        raise HTTPException(404,'Atlas audience unavailable.')
    # Global unsubscribes stay with Resend. Never set unsubscribed=false on an existing contact.
    found = campaigns.provider('GET','/contacts/'+quote(email,safe=''),allow_missing=True)
    if found and found.get('unsubscribed') is not False:
        raise HTTPException(409,'This contact is unsubscribed in Resend.')
    actor = _atlas_marketing_audit(request)
    with research.database(request.app.state.data_dir) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS permissions(email TEXT,segment TEXT,evidence TEXT,actor TEXT,
                   recorded INTEGER DEFAULT (unixepoch()),PRIMARY KEY(email,segment))""")
        db.execute("INSERT OR REPLACE INTO permissions(email,segment,evidence,actor) VALUES (?,?,?,?)",
                   (email,segment,data.permission.strip(),actor))
    if found:
        campaigns.provider('POST','/contacts/'+str(UUID(found['id']))+'/segments/'+segment,data={})
    else:
        campaigns.provider('POST','/contacts',data={'email':email,'segments':[{'id':segment}]})
    return {'email':email}


@router.post('/briefs')
def create_brief(request:Request, data:Brief):
    return dict(id=research.save_brief(request.app.state.data_dir,data.query,data.cadence,
                industry=data.industry,area=data.area,companies=data.companies))


@router.put('/briefs/{ident}/schedule')
def change_schedule(ident:str,request:Request,data:Schedule):
    research.schedule(request.app.state.data_dir,ident,data.cadence)
    return dict(cadence=data.cadence)


@router.post('/briefs/{ident}/run')
def run_brief(ident:str,request:Request):
    return research.run(request.app.state.data_dir,ident)


@router.post('/reports/{report_id}/companies/{index}/demo')
def prepare_demo(request:Request,report_id:str,index:int):
    return campaigns.company_demo(request.app.state.data_dir, report_id, index, writing_settings(request)['settings']['voice'])


@router.post('/drafts')
def new_draft(request:Request,data:Draft):
    return campaigns.save_draft(request.app.state.data_dir,data,_atlas_marketing_audit(request))


@router.put('/drafts/{ident}')
def edit_draft(ident:str,request:Request,data:Draft):
    return campaigns.save_draft(request.app.state.data_dir,data,_atlas_marketing_audit(request),ident)


@router.post('/drafts/{ident}/preview')
def preview(ident:str,request:Request):
    return campaigns.preview(request.app.state.data_dir,ident)


@router.post('/drafts/{ident}/send')
def approve(ident:str,request:Request,data:Approval):
    return campaigns.send(request.app.state.data_dir,ident,data.token,_atlas_marketing_audit(request))


@router.post('/drafts/{ident}/status')
def delivery(ident:str,request:Request):
    return campaigns.reconcile(request.app.state.data_dir,ident)


def campaign_offer(topic):
    if re.search(r'chat[ -]?bots?|ai assistants?|virtual assistants?',topic,re.I):
        return 'AI assistants'
    topic = topic.lower()
    return next((k for k,pattern in [('Door service software',r'\bdoors?\b'),('Business integrations',r'integrat|connect.*systems'),('On-site training',r'on[- ]site|in[- ]person|workshop'),('Atlas Learning',r'learning|courses?|training'),('Custom software',r'software|automation')] if re.search(pattern,topic)),None)


def chat(request,text):
    text = text.strip(' .!?')
    lead = r"(?:(?:atlas[, ]+)?(?:please |can you |could you )?)"
    combined = re.fullmatch(lead+r"(?:research|find|look for) (.{3,300}?) *(?:,? and |,? then |,? and then )(?:write|draft|prepare|build) (.{3,260})",text,re.I)
    if combined and re.search(r'\b(?:my|our|saved|existing|current|on file|invoices?|customers?|contacts?)\b|@',combined[1],re.I):
        return None
    if combined and re.search(r'\b(?:campaign|outreach|marketing email)\b',combined[2],re.I):
        _atlas_marketing_guard(request)
        directory = request.app.state.data_dir
        ident = research.save_brief(directory,combined[1],'Manual')
        result = research.run(directory,ident)
        answer = result['detail'] or f"Found {len(result['results'])} businesses."
        if result['state']=='Ready':
            settings = writing_settings(request)['settings']
            topic = combined[2]+' for '+combined[1]
            offer = campaign_offer(combined[2]) or campaign_offer(combined[1]) or settings['offer']
            copy = campaigns.compose(directory,offer,topic,result['id'],voice=settings['voice'],invitation=settings['invitation'])
            campaigns.save_draft(directory,Draft(subject=copy['subject'],body=copy['body'],offer=offer,direction=topic,
                report_id=result['id'],address=campaigns.summary(directory)['address']),_atlas_marketing_audit(request))
            answer += f" Saved a {offer} draft linked to the report." + ("" if copy['generated'] else " I used starter copy.")
        answer += " No one was subscribed or emailed."
        return dict(workspace='sdc',answer=answer,read_only=False,matches=[],
                    navigation=[dict(target='atlas_inbox',kind='campaigns',label='Open Marketing Hub')])
    match = re.fullmatch(lead+r"(?:research|find|look for) (?:prospects|businesses|leads) for (?:an? |my |the )?(?:atlas |email )?campaign[: ,]+(.{4,450})",text,re.I)
    report = re.fullmatch(lead+r"(?:run|create|set up|schedule|start) (?:me )?(?:an? )?(?:(daily|weekly) )?(?:prospect|campaign research|business prospecting) report (?:for|on) (.{4,450})",text,re.I)
    write = re.fullmatch(lead+r"(?:start|draft|write|create|prepare) (?:an? |my |new )*(?:email )?campaign (?:for|about|on) (.{3,160})",text,re.I)
    named = re.fullmatch(lead+r"(?:research|find|look up|look for) (.{0,350}?(?:door (?:service )?(?:companies|contractors|installers|businesses)|door shops?)\b.{0,120})", text, re.I)
    if not named:
        named = re.fullmatch(lead+r"(?:research|look up|find info(?:rmation)? (?:on|about)) (.{3,300}?) for (?:our |an? |the )?(?:door service |software |integration |email )?(?:campaign|outreach|demo)",text,re.I)
    if not write:
        write = re.fullmatch(lead+r"(?:help me |let[’']s )?(?:put together|draft|write|build|create) (?:an? |our |my )?(?:marketing |advertising )?(?:email|campaign) (?:to|targeting|promoting|for|about) (.{3,350})",text,re.I)
    if not named and not re.search(r'\b(?:my|our|saved|existing|current|on file)\b',text,re.I):
        named = re.fullmatch(lead+r"(?:research|find|look for|look up) (.{2,160}?(?:companies|contractors|installers|businesses|shops|firms|providers|agencies|offices) (?:in|near|around|serving|across) .{2,140})",text,re.I)
    if not (match or report or named or write or re.search(r'\b(?:advertising center|marketing (?:hub|center)|email campaigns?|campaign research reports?)\b',text,re.I)):
        return None
    _atlas_marketing_guard(request)
    directory = request.app.state.data_dir
    target = 'campaigns'
    if match or report or named:
        cadence = report[1].title() if report and report[1] else 'Manual'
        query = report[2] if report else (match or named)[1]
        ident = research.save_brief(directory,query,cadence)
        result = research.run(directory,ident)
        answer = result['detail'] or f"Found {len(result['results'])} businesses. Open the report for sources and published contact details."
        if cadence != 'Manual':
            answer += ' Future reports run '+('daily' if cadence=='Daily' else 'on Mondays')+' at 7 AM Pacific.'
        target = 'research'
    elif write:
        topic = write[1].lower()
        key = campaign_offer(topic)
        if key:
            settings = writing_settings(request)['settings']
            copy = campaigns.compose(directory,key,write[1],voice=settings['voice'],invitation=settings['invitation'])
            subject,body = copy['subject'],copy['body']
            campaigns.save_draft(directory,Draft(subject=subject,body=body,offer=key,direction=write[1],address=campaigns.summary(directory)['address']),_atlas_marketing_audit(request))
            answer = f'I saved a {key} campaign draft. Open it to edit the message and choose the audience.'
            if not copy['generated']:
                answer += ' I used the starter copy.'
        else:
            answer = 'Which offer should I feature — door service software, business integrations, custom software, courses, or on-site training?'
    else:
        board = campaigns.summary(directory)
        answer = f"{sum(r['state']=='Draft' for r in board['drafts'])} campaign drafts and {len(board['reports'])} recent research reports. Open the Marketing Hub to review them."
    return dict(workspace='sdc',answer=answer,read_only=not bool(match or report or named or write),matches=[],
                navigation=[dict(target='atlas_inbox',kind=target,label='Open Marketing Hub')])
