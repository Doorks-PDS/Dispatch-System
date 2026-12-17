import json
from types import SimpleNamespace
from uuid import uuid4
import pytest
from fastapi import HTTPException
from app.routers import pds_moses_center as center, pds_purchase_orders as orders, atlas_campaigns as routes
from app.services import moses_mail_actions as actions, atlas_campaigns as campaigns, assistant_playbook
from test_mail_finance_776 import req, RECEIPT, CSV, ctx
from test_atlas_campaigns_791 import draft, fake, REMOTE


def deliver(req,monkeypatch,subject,body,sender='office@example.test',auth='pass',source=None):
    req.app.state.users_store=SimpleNamespace(list_users=lambda:[dict(email='office@example.test',role='office',active=True)])
    source=source or str(uuid4())
    event=dict(type='email.received',data=dict(email_id=source,to=['moses@team.resend.app']))
    monkeypatch.setattr(center,'provider',lambda _:dict(subject=subject,text=body,authentication=dict(dmarc=auth),**{'from':sender}))
    center.receive(req,event)
    with center.database(req) as db:
        return json.loads(db.execute('SELECT data FROM cases WHERE source=?',(source,)).fetchone()[0])


def test_receipt_auth(req,monkeypatch):
    for sender,auth in [('office@example.test','fail'),('unknown@example.test','pass')]:
        assert not deliver(req,monkeypatch,'Your receipt',RECEIPT,sender,auth).get('auto_filing')
    row=deliver(req,monkeypatch,'FW: Your receipt',RECEIPT)
    assert row['auto_filing']['collection']=='expenses'
    assert not deliver(req,monkeypatch,'Estimate request','Please quote new doors').get('auto_filing')


def test_auto_tracking(req,monkeypatch):
    path,_=orders._paths(req)
    orig=dict(id='one',po_number='PO-00900',status='Ordered',arrival_date='2026-12-17')
    orders._write(path,[orig])
    title='Shipment update PO-00900'
    body='FedEx tracking #999999991234. Expected delivery December 18, 2026'
    for extra in [' PO-00901',' and 888888889012',' cancelled']:
        assert not deliver(req,monkeypatch,title,body+extra).get('auto_shipment')
    assert not deliver(req,monkeypatch,title,body,'a@fedex.com').get('auto_shipment')
    source=str(uuid4())
    row=deliver(req,monkeypatch,title,body,source=source)
    assert row['state']=='Approved',row
    assert orders._read(path,[])[0]['arrival_date']=='2026-12-18'
    newer=deliver(req,monkeypatch,'Shipment update',body.replace('18,','20,'),'a@fedex.com')
    assert newer['state']=='Approved'
    with pytest.raises(HTTPException):actions.undo(req,row['id'],row['version'],'qa')
    actions.undo(req,newer['id'],newer['version'],'qa')
    actions.undo(req,row['id'],row['version'],'qa')
    assert deliver(req,monkeypatch,title,body,source=source)['state']=='Review'
    assert orders._read(path,[])==[orig]


def test_proof(req,monkeypatch,fake):
    req.state.auth_role='office_admin'
    req.state.auth_user={'email':'me@example.test'}
    row=draft(req.app.state.data_dir,segment='')
    old=campaigns.provider
    sent=[]
    def intercept(method,path,**kw):
        if path!='/emails':return old(method,path,**kw)
        sent.append(kw)
        return dict(id=REMOTE)
    monkeypatch.setattr(campaigns,'provider',intercept)
    fake.verified=False
    with pytest.raises(HTTPException):campaigns.proof(req,row['id'],row['version'])
    fake.verified=True
    campaigns.proof(req,row['id'],row['version'])
    assert len(sent)==1 and sent[0]['data']['to']==['me@example.test']
    assert sent[0]['data']['reply_to']=='atlas@team.resend.app'
    assert '{{{' not in sent[0]['data']['html'] and sent[0]['idempotency']
    assert campaigns.get(req.app.state.data_dir,row['id'])['state']=='Draft'
    req.state.auth_role='tech'
    with pytest.raises(HTTPException):campaigns.proof(req,row['id'],row['version'])


def test_playbook():
    for platform,term,expected in [('sdc','chatbot','assistant'),('pds','door slams','Repeat'),('sdc','rattan','Saddleback'),('pds','parts storefront','storefront')]:
        assert expected in assistant_playbook.retrieve(platform,term)[0]['topic']


def test_combined_campaign(req,monkeypatch):
    from app.services import atlas_campaign_research as research, office_email_writing
    req.state.auth_role='office_admin'
    req.state.auth_user={'id':'qa'}
    monkeypatch.setattr(research,'search',lambda q,prior:[dict(company='Example Doors',fit='Service',source='https://example.test',email='test@example.test')])
    monkeypatch.setattr(office_email_writing,'generate',lambda *a:None)
    assert routes.chat(req,'Find my customers and write a campaign') is None
    result=routes.chat(req,'Atlas, find door companies in Riverside and draft a campaign about AI assistants')
    assert 'No one was subscribed' in result['answer']
    board=campaigns.summary(req.app.state.data_dir)
    item=board['drafts'][0]
    assert item['offer']=='AI assistants' and not item['segment']
    assert item['report_id']==board['reports'][0]['id'] and 'Example Doors' not in item['body']


def test_statement_and_duplicate_delivery(req,monkeypatch):
    class Download:
        status_code=200
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def iter_content(self,size):yield CSV
    monkeypatch.setattr(center.requests,'get',lambda *a,**kw:Download())
    req.app.state.users_store=SimpleNamespace(list_users=lambda:[dict(email='office@example.test',role='office_admin')])
    source=str(uuid4())
    event=dict(type='email.received',data=dict(email_id=source,to=['moses@team.resend.app']))
    monkeypatch.setattr(center,'provider',lambda path:dict(subject='Monthly card statement',text='Your monthly card statement is attached.',authentication=dict(dmarc='pass'),attachments=[{}],**{'from':'office@example.test'}) if path==source else dict(data=[dict(filename='statement.csv',download_url='https://cdn.resend.app/example',size=len(CSV))]))
    center.receive(req,event)
    center.receive(req,event)
    with center.database(req) as db:
        rows=db.execute('SELECT data FROM cases WHERE source=?',(source,)).fetchall()
        assert len(rows)==1 and json.loads(rows[0][0])['auto_filing']['collection']=='statements'
