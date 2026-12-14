"""Office-reviewed week proposals from open dispatch and sales leads."""
from collections import defaultdict
from datetime import date, timedelta, datetime
from hashlib import sha256
import json
import re
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from app.services import pds_dispatch_ranks as ranks, pds_trade_terms
from app.services.moses_dispatch_board import occurrences
from app.services.pds_visit_slot import awaits_calendar_date


def office_today():
    return datetime.now(ZoneInfo("America/Los_Angeles")).date()


def requirements(job, pref):
    scope = ' '.join(str(job.get(k) or '') for k in ('description','job_notes','door_type','job_type'))
    forms = job.get('recommendation_forms') or job.get('completion_forms') or []
    labor = next((str(f['time_required']) for f in reversed(forms) if isinstance(f,dict) and f.get('time_required')), '')
    hint = str(job.get('estimated_hours') or labor)
    size = max(1, int(pref['crew_size']))
    if re.search(r'\b(?:two techs?|2 techs?|two technicians|crew|roll[ -]?up|grill(?:e)? gate)\b',scope+' '+labor,re.I):
        size = max(2,size)
    match = re.fullmatch(r'\s*(\d+(?:\.\d+)?)\s*(?:h(?:ours?|rs?)?)?\s*',hint,re.I) or re.search(r'\b(\d+(?:\.\d+)?)\s*(?:hours?|hrs?)\b',hint,re.I)
    duration = float(match[1]) if match else 8 if re.search(r'full[ -]day|all day',scope+' '+labor,re.I) else 4 if size>1 else 2
    if job.get('_quoted_labor'):
        quote_size,quote_hours=job['_quoted_labor']
        return max(size,quote_size),max(.5,quote_hours),'Linked estimate labor',scope
    return size, max(.5,duration), ('Recorded labor' if match else 'Planning allowance'),scope


def propose(jobs, people, prefs, profiles, days, away):
    used = defaultdict(float)
    stops = defaultdict(int)
    aliases = {str(key):p['id'] for p in people for key in (p['id'],p.get('login_user_id')) if key}
    def reserve(day,ids,hours):
        for uid in set(aliases.get(uid,uid) for uid in ids):
            used[day,uid] += hours
            stops[day,uid] += 1
    for job,visit in occurrences(jobs):
        if visit['date'] in days:
            reserve(visit['date'],visit['employee_ids'],requirements(job,ranks.config(prefs.get(job['id'])))[1])
    for job in jobs:
        planned=job.get('scheduled_date')
        if planned in days:
            ids=set(job.get('planned_employee_ids') or ([job['planned_employee_id']] if job.get('planned_employee_id') else []))
            if planned==job.get('date'):
                from app.services.pds_visit_slot import primary_visit
                ids-=set(primary_visit(job)['employee_ids'])
            reserve(planned,ids,requirements(job,ranks.config(prefs.get(job['id'])))[1])
    baseline={day:{p['id']:[used[day,p['id']],stops[day,p['id']]] for p in people} for day in days}
    rows=[]
    for job in sorted(jobs,key=lambda j:(str(j.get('created_at') or ''),str(j.get('id')))):
        if not awaits_calendar_date(job) or job.get('schedule_visits') or job.get('scheduled_date') or job.get('planned_employee_ids'):continue
        pref=ranks.config(prefs.get(job['id']))
        size,hours,reason,scope=requirements(job,pref)
        skills=[*pds_trade_terms.families(scope),*(s for s,pat in ranks.WORK_SKILLS.items() if re.search(pat,scope,re.I))]
        for day in days:
            available=[p for p in people if p['id'] not in away[day] and used[day,p['id']]+hours<=8 and stops[day,p['id']]<4]
            def merit(p):
                uid=p['id'];ratings=profiles.get(uid,{})
                return (pref['ranked'].index(uid) if uid in pref['ranked'] else 99,
                        -sum(float(ratings.get(k) or 0) for k in skills),-float(ratings.get('Overall experience') or 0),used[day,uid],uid)
            if len(available)<size:continue
            ids=[p['id'] for p in sorted(available,key=merit)[:size]]
            reserve(day,ids,hours)
            rows.append(dict(job=job['id'],scope=scope[:300],updated=job.get('updated_at',''),label=' · '.join(filter(None,[job.get('job_number'),job.get('customer')])),day=day,staff=ids,hours=hours,reason=reason))
            break
    return dict(days=days,rows=rows,staff=[dict(id=p['id'],name=p['name']) for p in people],reserved=baseline,away={d:sorted(a) for d,a in away.items()})


def build(request, monday, jobs):
    today=office_today()
    if monday.weekday()!=0 or monday not in (today-timedelta(days=today.weekday()),today+timedelta(days=7-today.weekday())):
        raise HTTPException(422,'Choose this week or next week.')
    days=[(monday+timedelta(days=i)).isoformat() for i in range(5) if monday+timedelta(days=i)>=today]
    people=list(ranks._roster(request).values())
    away={}
    for day in days:
        names={r['employee_name'].strip().casefold() for r in request.app.state.timeoff_store.list_items(status='approved',calendar_range=(day,day),limit=100000)}
        away[day]={p['id'] for p in people if p['name'].strip().casefold() in names}
    profiles={p['id']:(p.get('scheduling_profile') or {}).get('ratings',{}) for p in request.app.state.employees_store.list()}
    from app.services.pds_desktop_items import line_identity
    docs=defaultdict(list)
    for doc in request.app.state.documents_store.list_indexed_documents():
        if doc.get("type")=="estimate" and doc.get("job_id") and doc.get("platform","pds")=="pds":
            docs[doc["job_id"]].append(doc)
    enriched=[]
    for job in jobs:
        number=job.get("estimate_number") or job.get("sent_quote_number")
        linked=[doc for doc in docs[job["id"]] if number and doc.get("number")==number]
        if len(linked)==1:
            lines=[(line_identity(line),line.get("qty")) for line in linked[0].get("items",[]) if isinstance(line,dict)]
            labor=[(kind,float(qty)) for kind,qty in lines if kind in ("service:single","service:crew")
                   and re.fullmatch(r"\d+(?:\.\d+)?",str(qty)) and float(qty)>0]
            if labor:
                job={**job,"_quoted_labor":(2 if any(k=="service:crew" for k,_ in labor) else 1,sum(q for _,q in labor))}
        enriched.append(job)
    plan=propose(enriched,people,ranks._read(ranks._path(request)),profiles,days,away)
    plan['revision']=sha256(json.dumps(plan,sort_keys=True).encode()).hexdigest()
    return plan
