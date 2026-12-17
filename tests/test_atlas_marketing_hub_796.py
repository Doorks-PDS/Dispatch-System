"""Private Atlas targeting, existing reports and exact subscriber review."""
import sqlite3
from types import SimpleNamespace as NS

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from app.routers import atlas_campaigns as routes
from app.services import atlas_campaign_research as research, atlas_campaigns as campaigns


def client_for(root, workspace='sdc', role='office_admin'):
    app = FastAPI()
    app.state.data_dir = root
    app.include_router(routes.router)

    @app.middleware('http')
    async def auth(request, call_next):
        request.scope['session'] = {'active_platform': workspace}
        request.state.auth_user = {'id':'test'}
        request.state.auth_role = role
        return await call_next(request)

    return TestClient(app)


def test_targeting_old_database_daily_and_copied_search(tmp_path, monkeypatch):
    path = research.path(tmp_path)
    path.parent.mkdir(parents=True)
    with sqlite3.connect(path) as db:
        db.execute("""CREATE TABLE briefs(id TEXT PRIMARY KEY, query TEXT NOT NULL, cadence TEXT NOT NULL,
            next_run INTEGER NOT NULL, lease_until INTEGER DEFAULT 0, token TEXT DEFAULT '')""")
        db.execute("INSERT INTO briefs VALUES ('old','Orange County trades','Manual',0,0,'')")
    observed = []
    monkeypatch.setattr(campaigns, 'provider', lambda *a,**k:pytest.fail('research cannot access subscribers'))
    def search(query, previous):
        observed.append((query,previous))
        return [dict(company='Sample Mechanical',fit='Repairs HVAC in Temecula',
                     source='https://example.test/services',email='office@example.test')]
    monkeypatch.setattr(research,'search',search)
    api = '/sdc/advertising'
    with client_for(tmp_path) as client:
        target = dict(area='  Temecula,   CA ', industry='HVAC',companies='Sample Mechanical',
                      query='Has a field team',cadence='Daily')
        ident = client.post(api+'/briefs',json=target).json()['id']
        result = client.post(api+'/briefs/'+ident+'/run').json()
        assert result['state']=='Ready'
        with research.database(tmp_path) as db:
            db.execute('UPDATE briefs SET next_run=1 WHERE id=?',(ident,))
        research.process_due(tmp_path)
        saved = client.get(api).json()
        new, old = saved['briefs']
        assert old['id']=='old' and old['query']=='Orange County trades' and old['industry'] is None
        assert new['companies']=='Sample Mechanical' and new['area']=='Temecula, CA'
        assert new['notes']==target['query'] and new['industry']=='HVAC'
        expected = 'Industry: HVAC · Service area: Temecula, CA · Only these companies: Sample Mechanical · Has a field team'
        assert observed==[(expected,[]),(expected,['example.test'])]
        assert len(saved['reports'])==2 and all(r['query']==expected for r in saved['reports'])
        assert saved['drafts']==[] and new['next_run']>1
        assert client.post(api+'/briefs',json={'industry':'Electrical','area':'92591'}).status_code==200
        assert client.post(api+'/briefs',json={'companies':'Sample Electric'}).status_code==200


@pytest.mark.parametrize('payload', [{},{'area':'CA','industry':'  '},{'query':'    '},{'companies':'a'*241},
                                     {'industry':'HVAC','cadence':'Hourly'}])
def test_invalid_target_never_saves(tmp_path,payload):
    with client_for(tmp_path) as client:
        assert client.post('/sdc/advertising/briefs', json=payload).status_code==422
        assert not research.path(tmp_path).exists()


@pytest.mark.parametrize('platform,role', [('pds','office_admin'),('sdc','tech')])
def test_target_does_not_cross_workspaces(tmp_path,platform,role):
    with client_for(tmp_path,platform,role) as client:
        assert client.post('/sdc/advertising/briefs',json={'industry':'Doors','area':'CA'}).status_code==403
        assert not research.path(tmp_path).exists()


def test_chat_targets_other_trades_and_opens_hub(tmp_path,monkeypatch):
    from app.routers import doorks_assistant
    req=NS(app=NS(state=NS(data_dir=tmp_path)),session={'active_platform':'sdc'},
           state=NS(auth_user={'id':'tester'},auth_role='office_admin'))
    queries=[]
    monkeypatch.setattr(research,'search',lambda q,prior:queries.append(q) or [])
    opened=doorks_assistant.saved_chat(doorks_assistant.Message(message='Atlas, open the marketing hub'),req)
    assert opened['read_only'] and opened['navigation'][0]['kind']=='campaigns'
    assert routes.chat(req,'Find HVAC contractors serving Anaheim')['navigation'][0]['kind']=='research'
    assert routes.chat(req,'Find plumbing companies in San Diego')['navigation'][0]['kind']=='research'
    assert queries==['HVAC contractors serving Anaheim','plumbing companies in San Diego']
    assert routes.chat(req,'Find my pending invoices') is None
    assert routes.chat(req,'Find our HVAC contractors in Anaheim') is None
    assert not campaigns.summary(tmp_path)['drafts']


def test_review_only_reads_selected_segment_and_pages(tmp_path, monkeypatch):
    ident='12345678-1234-4123-8123-123456789012'
    other='22345678-1234-4123-8123-123456789012'
    calls=[]
    def provider(method, route, *, params):
        assert method=='GET'
        if route=='/domains':
            return {'data':[{'name':'saddlebackdesignco.com','status':'verified'}]}
        if route=='/segments':
            return {'data':[dict(id=other,name='Atlas - Other subscribers'),dict(id=ident,name='Atlas - HVAC Anaheim')]}
        assert route=='/segments/'+ident+'/contacts'
        calls.append(params)
        if params.get('after')=='second':
            return {'data':[dict(email='First@example.test',unsubscribed=False),
                            dict(email='next@example.test',unsubscribed=False)]}
        return {'data':[dict(id='first',email='first@example.test',unsubscribed=False),
                        dict(id='second',email='former@example.test',unsubscribed=True)],'has_more':True}
    monkeypatch.setattr(campaigns,'provider',provider)
    monkeypatch.delenv('SDC_CAMPAIGN_FROM',raising=False)
    row=campaigns.save_draft(tmp_path,routes.Draft(subject='Service',body='Example',address='Test address',segment=ident),'test')
    review=campaigns.preview(tmp_path,row['id'])
    assert review['segment']=='Atlas - HVAC Anaheim'
    assert review['sample']==['first@example.test','next@example.test'] and review['count']==2
    assert calls==[{'limit':100},{'limit':100,'after':'second'}]
