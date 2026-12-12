"""Exercise authenticated, multi-turn office conversations on a disposable localhost server.

Use OFFICE_QA_SCENARIOS for a short smoke or a larger data sweep. OFFICE_QA_ROUND=challenge
runs independent interruption, isolation, and concurrent-edit cases.
"""
from concurrent.futures import ThreadPoolExecutor
from collections import Counter
import os
from uuid import uuid4

import requests
from browser_moses_office_662 import run_fixture
from browser_office_review_765 import CENTER_PIN, SERVER, TEST_PASSWORD, TEST_PIN

COUNT = int(os.getenv('OFFICE_QA_SCENARIOS','80'))
CHALLENGE = os.getenv('OFFICE_QA_ROUND') == 'challenge'
SEED = r"""
from app.routers import pds_moses_center as center
from app.services import sdc_mail_intake as inbox
from types import SimpleNamespace
from pathlib import Path
import json
os.environ.update(PDS_INBOUND_MOSES='moses@demo.resend.app',SDC_ATLAS_FROM='atlas@example.test')
req=SimpleNamespace(app=app)
root=Path(s.data_dir)/'business_workspaces'/'sdc'
root.mkdir(parents=True,exist_ok=True)
customers=[]; orders=[]
for i in range(12):
    key=f'Shop{i:02}'
    for j in range(2):
        n=1000+i*2+j
        addr=f'buyer{n}@example.test'
        customers.append(dict(id=f'c{n}',name=f'Client {n}',email=addr))
        orders.append(dict(id=f'ord{n}',customer_id=f'c{n}',ref=f'SD-{n}',status=['Shipped','In production'][j],
            total='100.00',order_date='2026-12-01' if j else '2025-11-01',tracking_number=f'QA{n}XYZ',notes='Private purchase cost 8844'))
        subject=f'{key} order SD-{n} update'
        body=f'From: Buyer <{addr}>\nTo: studio@example.test\nSubject: Order status\n\nCould you check the status of order SD-{n}?'
        inbox.ingest(req,f'sdc-{n}',center.Input(subject='FW: '+subject,sender='Office <office@example.test>',body=body),[],[])
        center.store(req,center.Input(subject=f'{key} service {n}',sender=addr,body=f'Please dispatch a technician to {n} Example Street to repair the entry door.'),f'pds-{n}',auto_route=True)
(root/'customers.json').write_text(json.dumps(customers))
(root/'orders.json').write_text(json.dumps(orders))
(root/'expenses.json').write_text(json.dumps([dict(id='paint',vendor='Fixture Paint',category='Materials',date='2026-12-01',amount=38.40,expense_scope='business')]))
"""
server = SERVER.replace('uvicorn.run(',SEED+'\nuvicorn.run(')


def session(base, workspace):
    client=requests.Session()
    client.trust_env=False
    for path,values in [('/auth/login',dict(username='documentqa',password=TEST_PASSWORD)),('/auth/login-pin',dict(pin=TEST_PIN)),
                        ('/platforms/switch',dict(platform=workspace))]:
        resp=client.post(base+path,json=values,timeout=15)
        assert resp.ok,(path,resp.text)
    if workspace=='pds':
        assert client.post(base+'/pds-moses-center/unlock',json=dict(pin=CENTER_PIN),timeout=15).ok
    return client


class Conversation:
    def __init__(self,base,workspace,client):
        self.base,self.workspace,self.client=base,workspace,client
        self.thread=uuid4().hex
        self.turns=0

    def ask(self,question,expected,excluded=(),**kwargs):
        turn=kwargs.get('turn') or uuid4().hex
        context=dict(saved_thread=self.thread,saved_turn=turn) if self.workspace=='sdc' else dict(task_context=dict(thread=self.thread,turn=turn))
        reply=self.client.post(self.base+'/doorks-assistant/chat',json=dict(message=question,**context),timeout=45)
        assert reply.ok,(self.workspace,question,reply.status_code,reply.text[:400])
        result=reply.json()
        assert result['workspace']==self.workspace,(question,result)
        answer=result['answer']
        for item in expected:
            assert item.casefold() in answer.casefold(),(self.workspace,question,item,answer)
        for item in excluded:
            assert item.casefold() not in answer.casefold(),(self.workspace,question,item,answer)
        self.turns+=1
        return result


def atlas(base,client,i):
    c=Conversation(base,'sdc',client)
    idx=i%12; key=f'Shop{idx:02}'; n=1000+idx*2
    term=['Find inbox for ','Search the inbox for ','Show my forwarded inquiries from '][i%3]
    results=c.ask(term+key,[key,str(n),str(n+1)])
    assert len(results['atlas_mail_links'])==2
    for first,number in [(True,n+1),(False,n)]:
        q=['Open the first one','Review the first ticket','Use the first email'][i%3] if first else ['Actually, I meant the second one','Wait, switch to the second ticket','Make that the second one instead'][i%3]
        c.ask(q,[key,str(number)])
        for question in ['Which order is this about?','Show its source']:
            c.ask(question,[f'SD-{number}'],['8844'])
        reply=c.ask(['Draft a reply','Prepare a quick response','Write a reply for this ticket'][i%3],[f'SD-{number}',('in production' if first else 'shipped')],['8844','office@example.test'])
        assert reply['navigation'][0]['review_reply']
    c.ask('Actually, leave out the tracking number',[f'SD-{n}','shipped'],[f'QA{n}XYZ'])
    c.ask('Draft the reply',['shipped'],[f'QA{n}XYZ'])
    c.ask('Put back the tracking number',[f'QA{n}XYZ'])
    c.ask('Go back to the first one',[f'SD-{n+1}'])
    c.ask('Draft a quick reply',['in production'],[f'QA{n}XYZ'])
    c.ask('How much did we sell and spend in 2026-12?',['1200.00','38.40'])
    c.ask('Return to the last ticket',[f'SD-{n+1}'])
    c.ask('Open the next ticket',[f'SD-{n}'])
    if CHALLENGE:
        c.ask('Actually, the other one and preview a reply',['in production',f'SD-{n+1}'],[f'QA{n}XYZ'])
        c.ask('Go back to the second one and draft a response',['shipped',f'QA{n}XYZ'])
        c.ask('How much have we made this year?',['Net order sales','Recorded expenses'])
        correction=c.ask('Actually, 2025 instead',['1200.00','0.00'])
        assert correction['navigation'][0]['filters']==dict(period='year',year='2025')
        c.ask('Return to my last ticket',[f'SD-{n}'])
        c.ask('Open the fifth ticket',['outside'])
        c.ask('Draft a reply',[f'SD-{n}',f'QA{n}XYZ'])
        c.ask('Search the inbox for no-such-buyer',['0 ticket'])
        assert c.ask('Show my forwarded inquiries from '+key,[key])['navigation'][0]['case_id']==results['navigation'][0]['case_id']
        c.ask('Review the second one',[str(n)])
        t=uuid4().hex
        first=c.ask('Leave out the tracking number',['shipped'],[f'QA{n}XYZ'],turn=t)
        replay=c.ask('Leave out the tracking number',['shipped'],[f'QA{n}XYZ'],turn=t)
        assert first['navigation']==replay['navigation']
    return c.turns


def moses(base,client,i):
    c=Conversation(base,'pds',client)
    idx=i%12;key=f'Shop{idx:02}';n=1000+idx*2
    result=c.ask(['Find inbox for ','Search Moses Center for ','Look up inquiries for '][i%3]+key,[key,str(n),str(n+1)])
    assert len(result['navigation'])==2
    for question,number in [('Open the first inquiry',n+1),('Actually, I meant the second one',n),('Go back to the first one',n+1)]:
        detail=c.ask(question,[f'{key} service {number}'])
        assert detail['navigation'][0]['case_id']==result['navigation'][0 if number==n+1 else 1]['case_id']
        c.ask('Give me a quick rundown',[str(number)])
        c.ask('Show its source',[str(number)])
    c.ask('Open the next ticket',[str(n)])
    for question in ['What is missing?','Where did this come from?','Show me its source']:
        c.ask(question,[str(n)])
    c.ask('Review the previous one',[str(n+1)])
    c.ask('What is this one about?',[str(n+1)])
    if CHALLENGE:
        c.ask('Open the fifth ticket',['Choose an inquiry'])
        c.ask('Go back to the second one',[str(n)])
        original_turn=uuid4().hex
        c.ask('Update the site contact to Contact '+str(i),['Inquiry updated','Contact '+str(i)],turn=original_turn)
        c.ask('Actually, change the site contact to Revised '+str(i),['Inquiry updated','Revised '+str(i)],['Contact '+str(i)])
        c.ask('Update the site contact to Contact '+str(i),['Inquiry updated','Contact '+str(i)],turn=original_turn)
        c.ask('Show its source',['Revised '+str(i)])
        c.ask('No, the other one and preview a reply',['Priority Door Systems'],['Revised '+str(i)])
        c.ask('Go back to the first one',[str(n+1)],['Revised '+str(i)])
        c.ask('Go back to the second one',['Revised '+str(i)])
    return c.turns


def check(base,chrome,screens):
    counts=Counter()
    def worker(k):
        # Keep each account's edits on separate cases during concurrent runs.
        with session(base,'sdc') as sdc, session(base,'pds') as pds:
            result=Counter()
            for i in range(k,COUNT,3):
                result['Atlas']+=atlas(base,sdc,i)
                result['Moses']+=moses(base,pds,i)
            return result
    with ThreadPoolExecutor(max_workers=3) as workers:
        for result in workers.map(worker,range(min(COUNT,3))):counts.update(result)
    print('Verified authenticated localhost chat turns:',dict(counts),'across',COUNT*2,'conversations.',flush=True)


if __name__=='__main__':
    run_fixture(server,check)
