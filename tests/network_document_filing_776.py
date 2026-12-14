"""Test estimate and invoice wording and item evidence across varied saved field reports on localhost."""
from concurrent.futures import ThreadPoolExecutor
from threading import local
from uuid import uuid4
import requests
from browser_moses_office_662 import run_fixture
from browser_document_integrity_719 import SERVER, TEST_PASSWORD, TEST_PIN

PARTS = [
    ('AC-41','door closer'),('SN-62','safety sensor'),('HR-94','hinge'),('RL-32','roller'),
    ('BR-93','brush sweep'),('OP-78','operator'),('GL-35','guide'),('LK-81','lockset'),
]
OPENINGS = ['North entry','Lobby','Rear exit','South entry','West entry','East entry','Loading dock','Service entry']
state = local()


def check(base, _, __):
    def make_session():
        s=requests.Session()
        s.trust_env=False
        for url,values in [('/auth/login',dict(username='documentqa',password=TEST_PASSWORD)),('/auth/login-pin',dict(pin=TEST_PIN))]:
            result=s.post(base+url,json=values,timeout=20)
            result.raise_for_status()
        return s

    s=make_session()
    job=s.get(base+'/calendar/jobs').json()['jobs'][0]
    def scenario(i):
        if not hasattr(state,'s'):state.s=make_session()
        client=state.s
        def post(path,data):
            result=client.post(base+path,json=data,timeout=30)
            assert result.ok,(i,path,result.status_code,result.text[:300])
            return result.json()
        index=i%len(PARTS)
        code,part=PARTS[index]
        future,repair=PARTS[(index+1)%len(PARTS)]
        place=OPENINGS[(i//8)%8]
        case=i//64
        q=1+(case%3)
        count=['one','two','three'][q-1]
        notes=[
            f'Installed {count} {code} {part}. Recommend replacing the {repair} with {future}.',
            f'We fitted {count} {code} {part}; recommend installing {future} {repair}.',
            f'Tested the {part}. Tried to install {code} but it did not fit. Recommend replacing the {repair} with {future}.',
            f'Found the {part} was damaged. We need to replace the {repair} with {future}.',
            f'Inspected the {part}. Adjusted the {part}. Recommend installing {future} {repair}.',
            f'Used {count} {code} {part} and then tested the door. Recommend installing {future} {repair}.',
            f'Installed {count} {code} {part}; did not install the {future} {repair}.',
            f'Found the {part} was broken.',
            f'We replaced the failed {code} with {count} new {future} {repair}.',
            f'Checked the {part}. Recommend replacing the failed {code} with {count} new {future} {repair}.',
        ][case]
        form=dict(form_kind='completion',form_date='2026-12-05',time_in='08:00',time_out='09:30',tech_notes=notes,door_location=place,technician_name='Field QA',door_type='Man Door')
        if case<6:form['time_required']='90 minutes · two techs' if i%2 else '1 hour'
        payload=dict(completion_forms=[form],door_location=place,customer='Fixture',status='Complete')
        invoice=post('/documents/auto-description',dict(payload,type='invoice',doc_type='invoice'))['description']
        proposal=post('/documents/auto-description',dict(payload,type='estimate',doc_type='estimate',include_suggested_lines=True))
        quote=proposal['description']
        plan=proposal['proposed_lines']
        if case<6:
            assert [x['code'] for x in plan['parts']]==[future],(i,plan)
            assert plan['labor']==dict(hours=1.5 if i%2 else 1,crew=bool(i%2)),(i,plan)
        elif case==9:
            assert [(p['code'],p['qty']) for p in plan['parts']]==[(future,q)],(i,plan)
        else:assert not plan['parts'],(i,plan)
        assert 'Invoice Includes' in invoice and 'JOB COMPLETE' in invoice,(i,invoice)
        if case<6:assert future in quote,(i,quote)
        if case==7:assert 'broken' in quote.lower() and 'replace' not in quote.lower(),(i,quote)
        evidence=post('/pds/technical-documents/api/field-parts',dict(notes=notes,intent='invoice'))
        ids={opt['code'] for group in evidence['groups'] for opt in group['options']}
        if case<7:assert future not in ids,(i,ids)
        if case in (0,1,5,6):assert code in ids,(i,ids)
        if case==8:assert future in ids and code not in ids,(i,ids)
        if case==9:assert future not in ids,(i,ids)
        return 3
    with ThreadPoolExecutor(max_workers=6) as pool:
        total=sum(pool.map(scenario,range(640)))
    # Persist a sample from each family and read the exact totals used by the editor.
    for i,(code,hardware) in enumerate(PARTS):
        for mode in ('used','tried','future'):
            note={'used':f'We installed two {code} {hardware}.','tried':f'Tried to install {code} but it did not fit.','future':f'Recommend installing two {code} {hardware}.'}[mode]
            frm=dict(id='qa-source',form_kind='completion',form_date='2026-12-05',technician_name='Field QA',time_in='08:00',time_out='09:30',door_location=OPENINGS[i],tech_notes=note)
            result=s.put(base+'/calendar/jobs/'+job['id'],json={'completion_forms':[frm]})
            result.raise_for_status()
            result=s.post(base+'/calendar/jobs/'+job['id']+'/document-brief',json={})
            result.raise_for_status()
            brief=result.json()
            assert brief['labor'][0]['hours']==1.5 and [(p['Item'],p['quantity']) for p in brief['parts']]==([(code,2)] if mode=='used' else []),(mode,brief['parts'])
    thread=uuid4().hex
    version=0
    def say(text):
        nonlocal version
        r=s.post(base+'/doorks-assistant/chat',json=dict(message=text,task_context={'thread':thread,'turn':uuid4().hex,'version':version}),timeout=20)
        r.raise_for_status()
        result=r.json()
        version=result.get('task_version',version)
        return result
    first=say('Hey, help me build an estimate for a new job to replace a brush sweep.')
    assert 'customer' in first['answer'].lower() and 'job number' not in first['answer'].lower(),first['answer']
    second=say('West Coast Hardware')
    assert second.get('standalone_estimate',{}).get('customer')=='West Coast Hardware',second['answer']
    print(f'{total} authenticated description/catalog requests passed across 640 field reports; 24 saved-job labor and material checks passed.',flush=True)


if __name__=='__main__':
    seed = "from app.routers.data import _parts_path,_write_json_file\nfrom types import SimpleNamespace\n_write_json_file(_parts_path(SimpleNamespace(app=app)),{'items':"+repr([dict(id=code,part_number=code,description=part,price=19) for code,part in PARTS])+"})\n"
    run_fixture(SERVER.replace('uvicorn.run(',seed+'uvicorn.run('),check)
