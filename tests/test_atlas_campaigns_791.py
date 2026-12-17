import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from types import SimpleNamespace as NS
from uuid import UUID

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from app.routers import atlas_campaigns as routes
from app.services import atlas_campaigns as svc, atlas_campaign_research as research

SEG='11111111-1111-4111-8111-111111111111'
REMOTE='22222222-2222-4222-8222-222222222222'


@pytest.fixture
def fake(monkeypatch):
    state=NS(verified=True, contacts=[dict(id='c1',email='office@example.test',unsubscribed=False),
                 dict(id='c2',email='former@example.test',unsubscribed=True)],sent=0,status='draft',calls=[])
    def call(method,path,params=None,data=None,allow_missing=False):
        state.calls.append((method,path,params,data))
        if path=='/domains':return {'data':[dict(name='saddlebackdesignco.com',status='verified' if state.verified else 'pending')]}
        if path=='/segments' and method=='GET':return {'data':[dict(id=SEG,name='Atlas - Workshops'),dict(id='foreign',name='PDS staff')]}
        if path=='/segments/'+SEG+'/contacts' and method=='GET':
            assert params=={'limit':100}
            return {'data':state.contacts}
        if path=='/broadcasts':
            assert method=='POST' and data['send'] is False and data['segment_id']==SEG
            return {'id':REMOTE}
        if path.endswith('/send'):
            state.sent+=1
            if state.status=='uncertain':raise HTTPException(502,'Unconfirmed')
            state.status='queued'
            return {'id':REMOTE}
        if path=='/broadcasts/'+REMOTE:return dict(status=state.status)
        if allow_missing:return next((dict(r,id=REMOTE) for r in state.contacts if r['email']==path[10:].replace('%40','@')),None)
        if method=='POST' and path in ('/contacts','/contacts/'+REMOTE+'/segments/'+SEG):return dict(id=REMOTE)
        raise AssertionError(path)
    monkeypatch.setattr(svc,'provider',call)
    monkeypatch.delenv('SDC_CAMPAIGN_FROM',raising=False)
    return state


def draft(directory,**extra):
    payload=dict(subject='AI workshop',body='Learn together. https://example.test\n<script> {{{RESEND_UNSUBSCRIBE_URL}}}',address='PO Box 100, Example, CA',segment=SEG)
    return svc.save_draft(directory,routes.Draft(**{**payload,**extra}),'admin')


def test_send_snapshot_and_one_delivery(tmp_path,fake):
    row=draft(tmp_path)
    p=svc.preview(tmp_path,row['id'])
    assert p['count']==1 and p['sample']==['office@example.test']
    def approve():
        try: return svc.send(tmp_path,row['id'],p['token'],'admin')['state']
        except HTTPException as e:return e.status_code
    with ThreadPoolExecutor(2) as pool: assert sorted(pool.map(lambda _:str(approve()),range(2)))==['409','Submitted']
    assert fake.sent==1
    message=next(c[3]['html'] for c in fake.calls if c[1]=='/broadcasts')
    assert message.count('{{{RESEND_UNSUBSCRIBE_URL}}}')==1 and '<script>' not in message
    fake.status='sent'
    assert svc.reconcile(tmp_path,row['id'])['state']=='Sent'


@pytest.mark.parametrize('changed',['content','address','members','foreign','domain','empty','sender'])
def test_review_invalidated(tmp_path,fake,changed,monkeypatch):
    row=draft(tmp_path); p=svc.preview(tmp_path,row['id'])
    if changed=='members':fake.contacts[0]['email']='replacement@example.test'
    if changed=='empty':fake.contacts=[]
    if changed=='domain':fake.verified=False
    if changed=='sender':monkeypatch.setenv('SDC_CAMPAIGN_FROM','other@saddlebackdesignco.com')
    if changed in ('foreign','address','content'):
        changes={'foreign':{'segment':'foreign'},'address':{'address':'Another postal address'},'content':{'subject':'Updated'}}[changed]
        svc.save_draft(tmp_path,routes.Draft(**{**row,**changes}),'admin',row['id'])
    with pytest.raises(HTTPException):svc.send(tmp_path,row['id'],p['token'],'admin')
    assert fake.sent==0


def test_uncertain_delivery_keeps_provider_id(tmp_path,fake):
    row=draft(tmp_path);p=svc.preview(tmp_path,row['id']);fake.status='uncertain'
    with pytest.raises(HTTPException):svc.send(tmp_path,row['id'],p['token'],'admin')
    assert svc.get(tmp_path,row['id'])['state']=='Check delivery'
    with pytest.raises(HTTPException):svc.send(tmp_path,row['id'],p['token'],'admin')
    fake.status='sent'
    assert svc.reconcile(tmp_path,row['id'])['state']=='Sent' and fake.sent==1


def test_opt_in_and_global_unsubscribe(tmp_path,fake):
    req=NS(app=NS(state=NS(data_dir=tmp_path)),state=NS(auth_user={'id':'admin'}))
    def add(email):return routes.add_subscriber(UUID(SEG),routes.Subscriber(email=email,permission='Workshop signup, Dec 1'),req)
    with pytest.raises(HTTPException):add('former@example.test')
    assert add('hello@example.test')['email']=='hello@example.test'
    assert all('unsubscribed' not in (c[3] or {}) for c in fake.calls if c[0]=='POST')
    assert fake.sent==0


def test_reports_require_sources_and_separate_prospects(monkeypatch,tmp_path,fake):
    source='https://example.test/contact'
    result=NS(output=[NS(type='web_search_call',status='completed',action=NS(sources=[NS(url=source)]))],
              output_text='Sample | office@example.test | Local | '+source+'\nFake | fake@foo.test | nearby | https://foo.test\nAgain | x@example.test | Other | '+source)
    found=research.read_sources(result)
    assert len(found)==1 and found[0]['email']=='office@example.test'
    result.output_text='Sample | jon@unknown.test | ok | '+source
    assert research.read_sources(result)[0]['email']==''
    monkeypatch.setattr(research,'search',lambda q,prior:found)
    ident=research.save_brief(tmp_path,'Local field service firms','Daily')
    with research.database(tmp_path) as db:db.execute('UPDATE briefs SET next_run=1 WHERE id=?',(ident,))
    with ThreadPoolExecutor(3) as ex:list(ex.map(lambda _:research.process_due(tmp_path),range(3)))
    saved=svc.summary(tmp_path)
    assert len(saved['reports'])==1 and saved['reports'][0]['results']==found
    assert not fake.calls and not saved['drafts']
    research.schedule(tmp_path,ident,'Manual')
    assert svc.summary(tmp_path)['briefs'][0]['next_run']==0


@pytest.mark.parametrize('role,platform,status',[('tech','sdc',403),('office_admin','pds',403),('office_admin','sdc',200)])
def test_real_http_guards(tmp_path,role,platform,status):
    app=FastAPI();app.include_router(routes.router);app.state.data_dir=tmp_path
    @app.middleware('http')
    async def auth(req,call_next):
        req.scope['session']={'active_platform':platform};req.state.auth_user={'id':'tester'};req.state.auth_role=role
        return await call_next(req)
    c=TestClient(app)
    assert c.get('/sdc/advertising').status_code==status
    assert c.post('/sdc/advertising/briefs',json={'query':'Local offices','cadence':'Weekly'}).status_code==status
    assert c.post('/sdc/advertising/drafts',json={'subject':'S','body':'Test'}).status_code==status


@pytest.mark.parametrize('month,day',[ (3,7),(3,8),(10,31),(11,1),(12,31)])
def test_daily_weekly_local_time(month,day):
    current=datetime(2026,month,day,8,tzinfo=research.ZONE).timestamp()
    for cadence in ('Weekly','Daily'):
        slot=datetime.fromtimestamp(research.next_run(cadence,current),research.ZONE)
        assert slot.hour==7 and slot.timestamp()>current
        if cadence=='Weekly':assert slot.weekday()==0


def test_provider_failure_leaves_report_and_can_retry(tmp_path,monkeypatch):
    ident=research.save_brief(tmp_path,'Local firms','Weekly')
    def fail(*args):raise HTTPException(503,'Enable web search.')
    monkeypatch.setattr(research,'search',fail)
    assert research.run(tmp_path,ident)['state']=='Failed'
    monkeypatch.setattr(research,'search',lambda *args:[])
    assert research.run(tmp_path,ident)['state']=='Ready'
    assert len(svc.summary(tmp_path)['reports'])==2


def test_sender_dns_only_uses_sending_records(monkeypatch):
    calls=[]
    def call(method,path,params=None,data=None):
        calls.append((method,path,data))
        if path=='/domains' and method=='GET':return {'data':[]}
        if path=='/domains':return {'id':REMOTE}
        if path.endswith('/verify'):return {}
        return dict(status='pending',records=[dict(record='DKIM',type='TXT',name='resend._domainkey',value='public key'),
                                              dict(record='MX',name='@',value='do not replace inbox')])
    monkeypatch.setattr(svc,'provider',call)
    r=svc.domain_details(True)
    assert [record['name'] for record in r['records']]==['resend._domainkey']
    assert calls[1][2]['capabilities']==dict(sending='enabled',receiving='disabled')
    assert ('POST','/domains/'+REMOTE+'/verify',{}) in calls


def test_chat_brief_and_draft_without_mailing(tmp_path,monkeypatch,fake):
    req=NS(app=NS(state=NS(data_dir=tmp_path)),session={'active_platform':'sdc'},state=NS(auth_user={'id':'admin'},auth_role='office_admin'))
    monkeypatch.setattr(research,'search',lambda *args:[])
    for phrase in ('Run a daily prospect report for California service companies','Research leads for an email campaign: Local repair companies'):
        assert routes.chat(req,phrase)['navigation'][0]['kind']=='research'
    assert 'draft' in routes.chat(req,'Draft an email campaign about on-site training')['answer']
    assert routes.chat(req,'Show email campaigns')['read_only']
    assert len(svc.summary(tmp_path)['drafts'])==1 and fake.sent==0
