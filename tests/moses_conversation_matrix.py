"""Offline, reproducible multi-turn office trials. Run from the checkout with --help."""
import argparse
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.pop("OPENAI_API_KEY", None)

import pytest
from app.routers import doorks_assistant as chat
from app.services import moses_schedule_lookup as lookup, pds_conversation_tasks as tasks
from app.services import pds_desktop_directory as directory, pds_quickbooks_bridge as qb
from app.services import pds_schedule_notifications as email
from test_pds_conversation_615 import ctx

FAMILIES = [
    'service call', 'correct intake', 'assign crew', 'change one technician', 'append callback',
    'change status', 'invoice labor', 'supplier purchase order', 'estimate scope', 'completion form',
    'job email', 'sales tax', 'QuickBooks receipt', 'document lookup', 'move visit',
    'technician access', 'cancel and resume', 'schedule detail', 'recommendation form', 'compound dispatch',
]
AREAS = ['Harbor','Mesa','Canyon','Ridge','Park','Cedar','Lake','Valley','Coast','Summit','Oak','Pacific','Orchard','Mission','Stone','Bay']
SITES = ['Plaza','Center','Apartments','Medical','Market','Square','Offices','Court','Village','School','Terrace','Works','Gardens','Library','Warehouse','Point']
PARTS = ['closer','hinge','roller','threshold','strike','pull handle','bottom guide','sweep']
DOORS = ['main entrance','west entry','service entrance','rear door','lobby entrance','north entrance','shipping entrance','loading dock']
STAFF = ['Drew Hill','Steven Carpenter','Alfredo Lemus','Caleb Lopez']
CANCEL = ['Cancel this task.', 'No, cancel.', 'Never mind.', 'No thanks.']
YES = ['yes','Yes, go ahead.','Confirm.','Go ahead.']
BEFORE = ['Please recap the details.', 'Can you walk me through that before you save it?', 'Before I confirm, what are you going to change?']
WORK = ['inspected','adjusted','replaced','tested']
STATE_CHECKS = ('status','date','job_notes','stop_order','assigned_employee_ids','completion_forms','customer','contact','address')

class Dialogue:
    def __init__(self, req, job):
        self.req, self.job = req, job
        self.thread, self.version = uuid4().hex, 0
        self.history, self.transcript = [], []
    def turn(self, phrase, *expected):
        self.transcript.append([phrase,''])
        model = chat.Message(message=phrase, history=self.history[-10:],task_context=dict(
            thread=self.thread,turn=uuid4().hex,version=self.version,job_id=self.job))
        result=chat.chat(model,self.req)
        answer=result['answer']
        self.transcript[-1][1]=answer
        self.history.extend([dict(role='user',content=phrase),dict(role='assistant',content=answer[:1200])])
        self.version=result.get('task_version',self.version)
        for term in expected:
            assert term.casefold() in answer.casefold(), ('missing',term,answer)
        return result

def key(job):
    return {k:job.get(k) for k in STATE_CHECKS}

def run_case(folder, family, i, monkey, trace):
    req, _ = ctx.__wrapped__(folder,monkey)
    state=req.app.state
    store=state.calendar_store
    today=date(2026,12,2)+timedelta(weeks=i%78-39)
    visit_day=(today+timedelta(days=1)).isoformat()
    friday=(today+timedelta(days=2)).isoformat()
    monkey.setattr(lookup,'office_today',lambda:today)
    monkey.setattr(tasks,'office_today',lambda:today)
    people=state.employees_store.list()
    for name in STAFF[1:]: people.append(dict(id=name.split()[0].lower(),name=name,role='tech'))
    ids={p['name']:p['id'] for p in people}
    # Vary business facts independently of the request form and the final decision.
    customer=AREAS[i%16]+' '+SITES[(i//16)%16]
    number=f'{i//280%12+1:02}27-{i%280+1}'
    address=f'{101+i} {AREAS[i//9%16]} Avenue'
    alternate=f'{8511+i} {AREAS[(i+6)%16]} Drive'
    contact=['Ana','Dana','Marina','Chris','Lee','Sam','Veronica'][(i//4)%7]
    fixture_email='site@example.test'
    job=store.create_job(dict(customer=customer,kind='sales_lead' if family=='recommendation form' else 'dispatch',
        date=visit_day,job_number=number,address=address,email=fixture_email,job_notes='Inspect the service entrance.'))
    store.update_job(job['id'],dict(assigned_employee_ids=['d'],status='Complete' if family=='invoice labor' else 'Scheduled'))
    other=store.create_job(dict(customer='Copper Training Annex',kind='dispatch',date=visit_day,
                                job_number='0824-390',address='2 Example St',job_notes='Unrelated visit.',
                                status='Scheduled' if family=='schedule detail' else 'Dispatch'))
    if family in {'technician access','completion form','recommendation form'}:
        req.state.auth_role='tech'
        req.state.auth_user={'name':'Drew Hill','id':'u-d'}
    wording=(i//2+i//13)%4
    d=Dialogue(req,job['id'])
    trace.append(d)
    snapshot=lambda: {j['id']:key(j) for j in store.list_jobs()}
    before=snapshot()
    fresh=lambda:store.get_job(job['id'])
    turns=d.turn
    verb=['Create','Draft','Prepare'][i//13%3]
    decline=CANCEL[i//7%len(CANCEL)]
    confirm=YES[i//11%len(YES)]
    commit=i%3!=0
    order=['first','second','third'][i//5%3]
    order_num=str(['first','second','third'].index(order)+1)
    crew=[STAFF[1],STAFF[2+i%2]]
    named_crew=[('Steve' if i%2 else 'Steven Carpenter'),crew[1].split()[0] if i%4 else crew[1]]
    crew_text=' and '.join(named_crew)
    door=DOORS[i//3%8]; part=PARTS[i//11%8]
    note=f'The {door} {part} needs service.'
    history=before[job['id']]['job_notes']
    mutation_expected=False
    if family in {'service call','correct intake','cancel and resume'}:
        name='New '+customer
        opener=[f'Create a new job for {name}.', f'Can you create a new job for {name}?',
                f'Hey Moses, create a job for {name}.', f'Create a new job for tomorrow, {name}.'][wording]
        turns(opener,'address')
        if family=='cancel and resume':
            turns('I need to upload a packing slip.','packing')
            turns(decline,'Cancel')
            turns(['Resume the service call.','Go back to my other task.','Return to where we left off.','Okay, pick up my last draft.'][i%4],'address')
        turns(address,'service')
        turns(note,name,address)
        if family=='correct intake':
            if i%2:
                prompts = ("Wait, can we go back to the address?", "Hang on, that's the wrong address.",
                           "I gave you the wrong address.", "Hold on, could I change the jobsite address?")
                turns(prompts[i//2 % len(prompts)], 'address')
                turns('What were you asking me again?', 'address')
                turns(alternate,alternate)
                turns('Go back to the contact.', 'contact')
                turns(contact,alternate,contact)
            else:
                turns(f'Actually the address is {alternate} and the contact is {contact}.',alternate,contact)
        elif i%4==0:
            turns(BEFORE[i//4%3],address)
        assert before==snapshot()
        turns(confirm if commit else decline,'Created' if commit else 'cancel')
        if commit:
            new=[j for j in store.list_jobs() if j['customer']==name]
            assert len(new)==1 and new[0]['address']==(alternate if family=='correct intake' else address)
            assert new[0]['job_notes'].rstrip('.')==note.rstrip('.')
            if family=='correct intake':assert new[0]['contact']==contact
            mutation_expected=True
    elif family in {'assign crew','change one technician','compound dispatch'}:
        command=(f'Schedule {crew_text} for job #{number} tomorrow as their {order} job.'
                 if i%2 else f'Schedule job #{number} tomorrow as the {order} stop for {crew_text}.')
        if family=='compound dispatch':command+=' Then move the Copper Training Annex job from tomorrow to Friday.'
        turns(command,number,*crew,order+' job')
        if family=='change one technician':
            turns('Actually use Drew Hill instead of '+named_crew[1]+'.','Drew Hill',crew[0])
            crew[1]='Drew Hill'
        elif i%4==1:
            turns(BEFORE[i//4%3],number)
        assert before==snapshot()
        turns(confirm if commit else decline,'Scheduled' if commit else 'Canceled')
        if commit:
            assert fresh()['assigned_employee_ids']==[ids[n] for n in crew] and str(fresh()['stop_order'])==order_num
            mutation_expected=True
        if family=='compound dispatch':
            turns('next task','Copper Training Annex',friday)
            turns(decline,'Canceled')
    elif family in {'append callback','change status','move visit'}:
        if family=='append callback':
            turns(f'For job #{number}, add to the job description that the {door} {part} is sticking.',history,part)
            field,expect='job_notes',part+' is sticking'
        elif family=='change status':
            expect=['Parts on Order','Quote','Complete'][i//5%3]
            prompt=[f'Change the status on job #{number} to {expect}.',f'Set job #{number} status to {expect}.',
                    f'Change job #{number} from Scheduled to {expect} status.',f'Mark job #{number} as {expect}.'][wording]
            turns(prompt,number,expect)
            field='status'
        else:
            turns(f'Move job #{number} from tomorrow to Friday.',number,friday)
            field,expect='date',friday
        assert before==snapshot()
        turns(confirm if commit else decline, expect if commit else 'Canceled')
        if commit:
            assert expect in fresh()[field]
            if family=='append callback':assert history in fresh()[field]
            mutation_expected=True
    elif family=='invoice labor':
        hours=1+i%7; revised=hours+1
        work=f'{WORK[i%4]} the {door} {part}'
        turns(f'{verb} an invoice for job #{number}. Completed work: {work}. Labor hours: {hours}.',work)
        revision=[f'Actually change the hours to {revised}.', f'Actually, use {revised} hours crew labor.',
                  f'Make that {revised} hours of labor.', f'Change labor hours to {revised}.'][wording]
        turns(revision,f'{revised} hours',work)
        res=turns(confirm if commit else decline,'editable' if commit else 'Canceled')
        if commit:assert res['document_drafts'][0]['document_type']=='invoice'
        assert not state.documents_store.list_documents()
    elif family=='supplier purchase order':
        supplier=folder/'pds_suppliers';supplier.mkdir()
        (supplier/'records.json').write_text(json.dumps([dict(id='sec',name='SecLock')]))
        price=Decimal(100+i)/100
        qty=1+i%19
        turns(f'{verb} a purchase order for shop stock from SecLock for {qty} DS-22, unit cost \u0024{price:.2f}.',
              'SecLock','DS-22',f'Qty {qty}.',f'\u0024{price:.2f}')
        turns(f'Actually make that {qty+2} units.',f'Qty {qty+2}.',f'\u0024{price:.2f}')
        res=turns(confirm if commit else decline,'editable' if commit else 'Canceled')
        if commit:assert res['document_drafts'][0]['document_type']=='purchase_order'
        assert not state.documents_store.list_documents()
    elif family=='estimate scope':
        turns(f'{verb} an estimate for job #{number}.','estimate','work')
        turns(f'Replace the {door} {part}.','part')
        turns('No parts.','technician')
        turns(decline,'Canceled')
        assert not state.documents_store.list_documents()
    elif family in {'completion form','recommendation form'}:
        form=family
        turns(f'Start a {form} for job #{number}.','door')
        turns(['Automatic slider.','Storefront door.','Roll-up door.'][i//5%3],'time')
        start,end=6+i%4,10+i%2
        turns(f'{start} AM to {end} AM.', 'recommend' if family=='recommendation form' else 'do on site')
        if family=='completion form':
            turns(f'Inspected the {door} {part} at {address}.','part')
            turns('None.',number,'Drew Hill',f'{start:02}:00')
            res=turns(confirm if commit else decline,'filed' if commit else 'Canceled')
            if commit:
                forms=fresh()['completion_forms']
                assert len(forms)==1 and forms[0]['time_in']==f'{start:02}:00' and forms[0]['time_out']==f'{end:02}:00' and address in forms[0]['tech_notes']
                mutation_expected=True
        else:
            turns(f'Replace the {door} {part} at {address}.','parts')
            turns('None.',number,'Drew Hill',address,'Recommendation form')
            turns(confirm if commit else decline,'Filed' if commit else 'Canceled')
            if commit:
                forms=fresh()['completion_forms']
                assert len(forms)==1 and forms[0]['time_in']==f'{start:02}:00' and forms[0]['time_out']==f'{end:02}:00'
                assert forms[0]['form_kind']=='recommendation' and address in forms[0]['recommendations']
                mutation_expected=True
    elif family=='job email':
        question=['Help me draft an email to the contact for this job.', 'Draft an email to the contact on this ticket.',
                  'Write an email for this job’s customer.', 'Can you draft a customer email for this visit?'][wording]
        turns(question,'tell the customer')
        text=f'Our technician inspected the {door} at {address}. We found that the {part} needs further evaluation.'
        turns(text,fixture_email,address,part)
        proposals=email.history(req,job['id'])['items']
        assert len(proposals)==1 and proposals[0]['status']=='pending' and address in proposals[0]['message']
        turns(decline,'Canceled')
        assert email.history(req,job['id'])['items'][0]['status']=='rejected'
    elif family=='sales tax':
        amount=Decimal(i+7095)/100
        rate=[Decimal('7.75'),Decimal('8'),Decimal('8.25')][i%3]
        turns(f'What is the sales tax on \u0024{amount:.2f}?','rate')
        if i%4==0:turns('Why do you need that?','rate')
        tax=(amount*rate/100).quantize(Decimal('.01'),rounding=ROUND_HALF_UP)
        turns(f'The rate is {rate} percent.',f'\u0024{tax:.2f}',f'\u0024{amount+tax:.2f}')
    elif family in {'QuickBooks receipt','technician access'}:
        po=f'PO-{i+5000:05}';ref=f'0{i+70600}'
        monkey.setenv('PDS_QUICKBOOKS_EDITION','desktop')
        monkey.setenv('RENDER_EXTERNAL_URL','https://trial.example.test')
        rec=dict(username='fixture',file='D:/Trial.QBW',company='Training',verified_at=visit_day,origin='https://trial.example.test')
        qb._save(folder/'pds_quickbooks_desktop.json',dict(version=1,items=rec))
        qb._save(folder/'pds_desktop_posting.json',dict(version=1,items={'supplier_po:'+po:dict(scope=directory.company_scope(rec),state='created',txn='t',reference=ref,values=dict(job_id=job['id'],lines=[]))}))
        if family=='QuickBooks receipt':
            question=[f'What QuickBooks number did we get for {po}?',f'Which QB number was assigned to {po}?',
                      f'Can you pull the QuickBooks number for {po}?',f'Look up {po} in QuickBooks.'][wording]
            turns(question,ref,'confirmation')
            turns(f'What about JS{i+84000}?','no returned','JS'+str(i+84000))
        else:
            answer=turns(f'What QuickBooks number did we get for {po}?','Office access')['answer']
            assert ref not in answer
            answer=turns('Show me the Copper Training Annex job tomorrow.','No matching visits')['answer']
            assert other['address'] not in answer and other['job_number'] not in answer
    elif family=='document lookup':
        doc=f'RE{i+18000}'
        state.documents_store.create_pdf('estimate',dict(job_id=job['id'],job_number=number,number=doc,
              customer=customer,date=visit_day,items=[dict(item='Part',description=part,qty=1,rate=10)]))
        question=[f'Which estimate is linked to job #{number}?', f'Show me the estimate for job #{number}.',
                  f'Find the quote on ticket #{number}.', f'What invoices are on job #{number}?'][wording]
        if wording==3:
            answer=turns(question,number)['answer']
            assert doc not in answer
        else:
            turns(question,doc)
        turns(f'Which estimate is linked to job #{other["job_number"]}?','no',other['job_number'])
    elif family=='schedule detail':
        turns('What jobs are on our schedule tomorrow?',customer,'Copper Training Annex')
        turns(f'The {customer} one.',number)
        answer=turns(f"What's the address for job #{number}?",address)['answer']
        assert other['address'] not in answer
    after=snapshot()
    assert after[other['id']]==before[other['id']]
    if not mutation_expected:assert after==before,'Unexpected calendar change'

def batch(block):
    family,start,count=block
    reports=[]
    for i in range(start,start+count):
        transcript=[]
        with tempfile.TemporaryDirectory(prefix='moses-matrix-') as temp, pytest.MonkeyPatch.context() as monkey:
            try:
                run_case(Path(temp),family,i,monkey,transcript)
                error=''
            except Exception as exc:
                error=f'{type(exc).__name__}: {exc}'[:350]
        turns=transcript[0].transcript if transcript else []
        digest=hashlib.sha256(json.dumps([x[0] for x in turns],ensure_ascii=False).encode()).hexdigest()[:24]
        reports.append((family,i,digest,len(turns),error,turns if error or i==0 else []))
    return reports

def network_off():
    os.environ.pop('OPENAI_API_KEY',None)
    for keyname in ('PDS_SCHEDULE_EMAIL_SEND_ENABLED','RESEND_API_KEY','TWILIO_AUTH_TOKEN'):
        os.environ.pop(keyname,None)
    original=socket.socket.connect
    def local(sock,endpoint):
        if sock.family in (socket.AF_INET, socket.AF_INET6):
            raise RuntimeError('Network disabled in conversation trials')
        return original(sock,endpoint)
    socket.socket.connect=local

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--per-family',type=int,default=16)
    parser.add_argument('--workers',type=int,default=4)
    parser.add_argument('--start',type=int,default=0)
    parser.add_argument('--family',action='append',choices=FAMILIES)
    parser.add_argument('--report',type=Path,required=True)
    args=parser.parse_args()
    families=args.family or FAMILIES
    counters=defaultdict(Counter); samples=defaultdict(list); traces=set()
    n=0; batch_size=16
    blocks=[(family,i,min(batch_size,args.start+args.per_family-i))
            for i in range(args.start,args.start+args.per_family,batch_size) for family in families]
    with ProcessPoolExecutor(args.workers,initializer=network_off) as pool:
        for group in pool.map(batch,blocks):
            for family,i,digest,turns,error,example in group:
                n+=1; traces.add(digest)
                counters[family]['failed' if error else 'passed']+=1
                counters[family]['user_turns']+=turns
                if (error and len([x for x in samples[family] if x['error']])<6) or i==0:
                    samples[family].append(dict(case=i,error=error,transcript=example))
            if n%3200==0:print(f'{n} conversations checked',flush=True)
    report={'conversations':n,'distinct_user_transcripts':len(traces),'families':dict(counters),'samples':dict(samples)}
    args.report.write_text(json.dumps(report,indent=2))
    print(json.dumps(dict(total=n,unique=len(traces),user_turns=sum(v['user_turns'] for v in counters.values()),
                          failures={k:v['failed'] for k,v in counters.items() if v['failed']})),flush=True)
    return 1 if any(v['failed'] for v in counters.values()) else 0

if __name__=='__main__':
    sys.exit(main())
