"""Private office preferences and read-only same-day dispatch recommendations."""
import json
import re
from pathlib import Path

from fastapi import HTTPException

from app.services.file_transaction import file_transaction, atomic_write_text
from app.services.pds_roles import FIELD_ROLES
from app.services.pds_visit_slot import awaits_calendar_date
from app.services import pds_trade_terms


def _path(request):
    return Path(request.app.state.data_dir) / 'pds_dispatch_rankings.json'


def _read(path):
    return json.loads(path.read_text()) if path.exists() else {}


def _roster(request):
    from app.routers.pds_scheduling import _people
    return {p['id']:p for p in _people(request) if p['role'] in FIELD_ROLES}


def label(person):
    initials=''.join(word[0].upper()+'.' for word in person['name'].split())
    return person['role'].title()+' '+initials


def _job(request, job_id):
    job=request.app.state.calendar_store.get_job(job_id)
    if not job or job.get('kind','dispatch') not in ('dispatch','sales_lead') or str(job.get('source','')).upper().startswith('LEGACY'):
        raise HTTPException(404,'Choose a current dispatch or sales lead.')
    return job


def roster(request):
    from app.routers.pds_scheduling import _dispatcher
    _dispatcher(request)
    return [{'id':p['id'],'label':label(p),'name':p['name'],'role':p['role']}
            for p in sorted(_roster(request).values(),key=lambda p:p['name'].casefold())]


def config(value):
    if isinstance(value,dict):
        return {'ranked':value.get('ranked',[]),'crew_size':value.get('crew_size',1)}
    return {'ranked':value or [],'crew_size':1}


def preferences(request,job_id):
    people=roster(request)
    _job(request,job_id)
    return {**config(_read(_path(request)).get(job_id)),'roster':people}


def validate(request,ranked,crew_size,previous=()):
    from app.routers.pds_scheduling import _dispatcher
    _dispatcher(request)
    if len(ranked)>3 or len(set(ranked))!=len(ranked) or set(ranked)-_roster(request).keys()-set(previous):
        raise HTTPException(422,'Choose up to three different active field staff.')
    if not 1<=crew_size<=99:
        raise HTTPException(422,'Enter a crew size between 1 and 99.')


def save(request,job_id,ranked,previous,crew_size=None,previous_size=None):
    from app.routers.pds_scheduling import _dispatcher
    _dispatcher(request)
    _job(request,job_id)
    path=_path(request)
    with file_transaction(path):
        data=_read(path)
        current=config(data.get(job_id))
        if current['ranked']!=previous or (previous_size is not None and current['crew_size']!=previous_size):
            raise HTTPException(409,'Preferences changed. Reopen the ticket to review the latest choices.')
        size=crew_size if crew_size is not None else current['crew_size']
        validate(request,ranked,size,current['ranked'])
        data[job_id]={'ranked':ranked,'crew_size':size}
        atomic_write_text(path,json.dumps(data))
    return data[job_id]


def initial(request,job_id,settings):
    # Retried intake may already have been edited on the ticket.
    path=_path(request)
    with file_transaction(path):
        data=_read(path)
        if job_id not in data:
            data[job_id]=settings
            atomic_write_text(path,json.dumps(data))


WORK_SKILLS = {
    'Troubleshooting': r'\b(?:troubleshoot\w*|diagnos\w*)\b',
    'Installation': r'\binstall(?:ation|ing)?\b',
    'Hardware repair': r'\b(?:hardware repair|repair hardware)\b',
    'Field measurements': r'\b(?:measur\w*|takeoffs?)\b',
}


def suggest(request,day):
    from app.routers.pds_scheduling import _dispatcher
    from app.services.moses_dispatch_board import occurrences
    _dispatcher(request)
    jobs=request.app.state.calendar_store.list_jobs()
    people=_roster(request)
    saved=_read(_path(request))
    from app.services import pds_crew_profiles as crew
    settings = crew.profiles(people.values(), request.app.state.employees_store.list(), request.app.state)
    profiles = {uid: profile.get('ratings', {}) for uid, profile in settings.items()}
    mentors = {uid for uid, profile in settings.items() if profile.get('can_lead_crew') and crew.may_lead(profile)}
    away={r['employee_name'].strip().casefold() for r in request.app.state.timeoff_store.list_items(status='approved',calendar_range=(day,day),limit=100000)}
    busy={uid for _,visit in occurrences(jobs) if visit['date']==day for uid in visit['employee_ids']}
    open_jobs=[j for j in jobs if (j.get('kind','dispatch')=='dispatch' or (j.get('kind')=='sales_lead' and j['id'] in saved)) and awaits_calendar_date(j)
               and (j.get('date')==day or (not j.get('date') and j['id'] in saved and str(j.get('status','')).lower() in ('','new','dispatch','sales lead')))]
    choices=[]
    for job in open_jobs:
        raw=job.get('door_type') or ''
        families=pds_trade_terms.families(raw or ' '.join(str(job.get(k) or '') for k in ('description','job_notes')))
        family=families[0] if len(families)==1 else raw
        scores={uid:profiles.get(uid,{}).get(family,0) for uid in people}
        scope=' '.join(str(job.get(key) or '') for key in ('description','job_notes','job_type'))
        relevant=[skill for skill,pattern in WORK_SKILLS.items() if re.search(pattern,scope,re.I)]
        order=config(saved.get(job['id']))['ranked']
        for uid,person in people.items():
            if person['name'].strip().casefold() in away or {uid,person.get('login_user_id')}&busy:continue
            if order and uid not in order:continue
            if not crew.may_lead(settings[uid]):continue
            overall=profiles.get(uid,{}).get("Overall experience",0)
            work_score=sum(profiles.get(uid,{}).get(skill,0) for skill in relevant) / max(1,len(relevant))
            if not order and not (scores[uid] or work_score or overall):
                if config(saved.get(job['id']))['crew_size']==1 or uid not in mentors:continue
            rank=order.index(uid)+1 if order else 4
            choices.append((rank,-scores[uid],-work_score,-overall,job['id'],uid))
    picks={}
    taken=set()
    for rank,neg_score,_work_score,_overall,jid,uid in sorted(choices):
        if jid not in picks and uid not in taken:
            picks[jid]=dict(_leader=uid,label=label(people[uid]),rank=rank if rank<=3 else None,skill=-neg_score or None)
            taken.add(uid)
    available=[p for uid,p in people.items() if p['name'].strip().casefold() not in away and not {uid,p.get('login_user_id')}&busy]
    for job in open_jobs:
        choice=picks.get(job['id'])
        if not choice:continue
        size=config(saved.get(job['id']))['crew_size']
        helpers=sorted((p for p in available if p['id'] not in taken and
                        (choice.get('_leader') in mentors or settings[p['id']].get('crew_preference') != 'partner_required')),
                       key=lambda p:(p['id'] in mentors,p['name']))[:size-1]
        taken.update(p['id'] for p in helpers)
        choice.pop('_leader')
        choice.update(helpers=[p['name'] for p in helpers],shortfall=size-1-len(helpers))
    return [{'crew_size':config(saved.get(j['id']))['crew_size'],'job_id':j['id'],'number':j.get('job_number',''),'customer':j.get('customer',''),'choice':picks.get(j['id'])} for j in open_jobs]
