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
from app.services import pds_crew_profiles as crew, pds_operations_settings as settings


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
    headcount = re.search(r'\b([2-9]|two|three|four)\s*[- ]?\s*(?:person|tech(?:nician)?s?|people|man)\b',scope+' '+labor,re.I)
    if headcount:
        count=headcount[1].lower()
        size=max(size,int(count) if count.isdigit() else {'two':2,'three':3,'four':4}[count])
    source = hint if hint else scope
    match = re.search(r'(?<![\d.])(\d+(?:\.\d+)?)\s*(?:[-–]\s*(\d+(?:\.\d+)?))?\s*(hours?|hrs?|h|min(?:ute)?s?)\b',source,re.I)
    full_day = re.search(r'full[ -]day|all day',scope+' '+labor,re.I)
    if match:
        duration=float(match[2] or match[1]) / (60 if match[3].lower().startswith('min') else 1)
    elif re.fullmatch(r'\d+(?:\.\d+)?',hint.strip()):
        duration=float(hint)
    else:
        if full_day:
            duration = 8
        elif re.search(r'\bhalf[ -]day\b', scope, re.I):
            duration = 4
        elif job.get('kind') == 'sales_lead':
            duration = 1
        elif re.search(r'\b(?:replace|install)\b', scope, re.I) and re.search(r'\b(?:door and frame|pair of doors|double doors|roll[ -]?up)\b', scope, re.I):
            duration = 5
        elif size > 1:
            duration = 4
        elif re.search(r'\b(?:inspect(?:ion)?|troubleshoot(?:ing)?|diagnos(?:e|tic)|site survey|adjust(?:ment)?)\b', scope, re.I):
            duration = 1
        elif re.search(r'\b(?:closer|hinges?|panic device)\b', scope, re.I):
            duration = 1.5
        else:
            duration = 2
    if job.get('_quoted_labor'):
        quote_size,quote_hours=job['_quoted_labor']
        return max(size,quote_size),max(.5,quote_hours),'Linked estimate labor',scope
    return size, max(.5,duration), ('Recorded labor' if match or hint.strip().replace('.', '', 1).isdigit() else 'Planning allowance'),scope


# Half an hour per stop covers ordinary travel and overruns. A full-day job owns its day.
def occupied(hours, rules):
    return max(hours, min(8, hours + rules["buffer_minutes"]/60))


def fits(capacity, hours, rules):
    used, stops = capacity
    return used + occupied(hours,rules) <= 8 and stops < rules["short_stops" if hours<=1 else "regular_stops"]


def area_of(job):
    address=str(job.get("address") or "")
    zipcode=re.search(r"\b(\d{5})(?:-\d{4})?\s*$",address)
    city=job.get("city") or job.get("service_city")
    if not city:
        parts=address.split(",")
        if len(parts)>1:
            candidate=re.sub(r"\b(?:CA|California|AZ|Arizona|\d{5}(?:-\d{4})?)\b","",parts[1],flags=re.I).strip()
            if candidate and not re.search(r"\d|suite|unit",candidate,re.I):city=candidate
    return str(city or (zipcode[1] if zipcode else "")).strip().casefold()


WEEKDAYS = ('monday','tuesday','wednesday','thursday','friday','saturday','sunday')
_DAY = r"(?:"+"|".join(WEEKDAYS)+r")s?\b"
_DAYS = _DAY+r"(?:\s*(?:(?:,\s*)?(?:or|and|through|thru|to)|,|/|[-–])\s*"+_DAY+r")*"
_AVAILABILITY = re.compile(
    r"\b(?P<condition>not available|unavailable|closed|avoid|except|no visits|no access|cannot (?:do|meet|schedule)|"
    r"can['’]t (?:do|meet|schedule)|do not schedule|don['’]t schedule|only available|available|only on|"
    r"can only (?:do|meet)|schedule (?:only )?(?:for|on))\s+(?:on\s+)?(?P<days>"+_DAYS+r")", re.I)
_BLOCKED = re.compile(r"not |unavailable|closed|avoid|except|no |cannot|can['’]t|do not|don['’]t",re.I)


def weekday_constraints(job):
    """Distinguish 'not available Monday' from 'available Monday' in office notes."""
    note='\n'.join(str(job.get(k) or '') for k in ('description','job_notes','office_notes'))
    allowed, blocked = set(), set()
    for match in _AVAILABILITY.finditer(note):
        days = match['days'].casefold()
        target = blocked if _BLOCKED.match(match['condition']) else allowed
        previous = None
        for found in re.finditer(_DAY, days):
            name=found[0].removesuffix('s')
            if previous and re.search(r'through|thru|to|[-–]', days[previous.end():found.start()]):
                start=WEEKDAYS.index(previous[0].removesuffix('s'))
                for n in range((WEEKDAYS.index(name)-start)%7):
                    target.add(WEEKDAYS[(start+n)%7])
            target.add(name)
            previous=found
    if not allowed and not blocked:
        return None
    return (allowed or set(WEEKDAYS)) - blocked


def propose(jobs, people, prefs, profiles, days, away, flex_count=2, rules=None):
    rules=rules or settings.Rules().model_dump()
    areas=defaultdict(set)
    last_stop=defaultdict(int)
    capacity = defaultdict(lambda: [0., 0])
    aliases = {str(key):p['id'] for p in people for key in (p['id'],p.get('login_user_id')) if key}
    def reserve(day,ids,hours,area="",order=0):
        for uid in {aliases.get(uid,uid) for uid in ids}:
            value=capacity[day,uid]
            value[0]+=occupied(hours,rules)
            if area:areas[day,uid].add(area)
            last_stop[day,uid]=max(last_stop[day,uid],order,value[1]+1)
            value[1]+=1
    existing=defaultdict(set)
    for job,visit in occurrences(jobs):
        if visit.get("id")=="primary" and job.get("calendar_queue_reopened"):
            continue
        day=visit['date']
        if day in days:
            ids={aliases.get(uid,uid) for uid in visit['employee_ids']}
            reserve(day,ids,requirements(job,ranks.config(prefs.get(job['id'])))[1],area_of(job),int(visit.get('order') or 0))
            existing[job['id'],day].update(ids)
    for job in jobs:
        day=job.get('scheduled_date')
        if day in days and not job.get('calendar_queue_reopened'):
            ids=job.get('planned_employee_ids') or ([job['planned_employee_id']] if job.get('planned_employee_id') else [])
            reserve(day,{aliases.get(uid,uid) for uid in ids}-existing[job['id'],day],
                    requirements(job,ranks.config(prefs.get(job['id'])))[1])
    booked_order={d:{p['id']:last_stop[d,p['id']] for p in people} for d in days}
    baseline={day:{p['id']:capacity[day,p['id']][:] for p in people} for day in days}
    mentors={p['id'] for p in people if crew.may_lead(profiles.get(p['id'],{})) and
             (profiles.get(p['id'],{}).get('can_lead_crew') is True or p.get('role') in ('lead','hybrid'))}
    staff=[dict(mentor=p['id'] in mentors,id=p['id'],name=p['name'],can_lead=crew.may_lead(profiles.get(p['id'],{})),
                needs_partner=profiles.get(p['id'],{}).get('crew_preference')=='partner_required') for p in people]
    rows,unplaced=[],[]
    pending=[]
    for job in jobs:
        if (job.get('platform') or 'pds')!='pds' or not awaits_calendar_date(job) or ((job.get('scheduled_date') or job.get('planned_employee_ids')) and not job.get('calendar_queue_reopened')):
            continue
        pref=ranks.config(prefs.get(job['id']))
        size,hours,reason,scope=requirements(job,pref)
        pending.append((job,pref,size,hours,reason,scope))
    def urgent(job):
        return bool(job.get('emergency') or str(job.get('priority') or '').lower() in {'emergency','urgent'}
                    or re.search(r'\b(?:emergency|urgent)\b',str(job.get('description') or ''),re.I))
    flexible=sorted((v for v in pending if v[2]==1 and v[3]<=2 and not urgent(v[0]) and weekday_constraints(v[0]) is None),
                    key=lambda v:(v[0].get('kind')!='sales_lead',v[3],str(v[0].get('created_at',''))),reverse=False)
    hold={v[0]['id'] for v in flexible[:min(flex_count,max(0,len(pending)-2))]}
    held=[]
    totals={p['id']:sum(baseline[d][p['id']][0] for d in days) for p in people}
    lead_visits = {uid: int(hours > 0) for uid, hours in totals.items()}
    for job,pref,size,hours,reason,scope in sorted(pending,key=lambda v:(not urgent(v[0]),-v[2] if rules['large_first'] else 0,-v[3] if rules['large_first'] else 0,str(v[0].get('created_at') or ''),v[0]['id'])):
        label=' · '.join(filter(None,[job.get('job_number'),job.get('customer')])) or 'Open ticket'
        if job['id'] in hold:
            held.append(dict(job=job['id'],label=label))
            continue
        area=area_of(job)
        weekdays=weekday_constraints(job)
        skills=[*pds_trade_terms.families(scope),*(s for s,pat in ranks.WORK_SKILLS.items() if re.search(pat,scope,re.I))]
        other_dates={visit.get('date') for visit in job.get('schedule_visits') or []}
        def day_rank(day):
            free=[p['id'] for p in people if p['id'] not in away[day] and fits(capacity[day,p['id']],hours,rules)]
            near=bool(area and any(area in areas[day,uid] for uid in free))
            morning=sum(not capacity[day,uid][1] for uid in free)>=size
            return (rules['large_first'] and (hours>=4 or size>=3) and not morning,
                    rules['group_locations'] and bool(area) and not near,day)
        ordered_days=days if urgent(job) else sorted(days,key=day_rank)
        for day in ordered_days:
            if day in other_dates or (weekdays is not None and date.fromisoformat(day).strftime('%A').lower() not in weekdays):continue
            available=[p['id'] for p in people if p['id'] not in away[day] and fits(capacity[day,p['id']],hours,rules)]
            profile=lambda uid:profiles.get(uid,{})
            def merit(uid):
                ratings=profile(uid).get('ratings') or {}
                return (pref['ranked'].index(uid) if uid in pref['ranked'] else 99,
                        -sum(float(ratings.get(k) or 0) for k in skills),
                        bool(rules['group_locations'] and area and area not in areas[day,uid]),capacity[day,uid][1],
                        {'first':0,'preferred':1}.get(profile(uid).get('dispatch_priority'),2),
                        -float(ratings.get('Overall experience') or 0),totals[uid],uid)
            if len(available)<size:continue
            leads=[uid for uid in available if (crew.may_lead(profile(uid)) if size>1 else profile(uid).get('crew_preference')!='partner_required')]
            if not leads:continue
            def lead_rank(uid):
                priority, skill, *remaining = merit(uid)
                return (priority, size > 1 and uid not in mentors, skill,
                        lead_visits[uid] > 0, totals[uid],
                        size > 1 and profile(uid).get('crew_preference') == 'solo_preferred',
                        *remaining)
            lead=min(leads,key=lead_rank)
            def partner_rank(uid):
                priority, skill, *remaining = merit(uid)
                return (priority, totals[uid] > 0, skill,
                        profile(lead).get('partner_id') != uid and profile(uid).get('partner_id') != lead,
                        totals[uid], profile(uid).get('crew_preference') != 'partner_required', *remaining)
            if size>1 and lead not in mentors and sum(profile(uid).get('crew_preference')!='partner_required' for uid in available)<size:
                qualified=[uid for uid in leads if uid in mentors]
                if not qualified:continue
                lead=min(qualified,key=lead_rank)
            helpers=sorted((uid for uid in available if uid!=lead and (lead in mentors or profile(uid).get('crew_preference')!='partner_required')),key=partner_rank)
            if len(helpers)<size-1:continue
            ids=[lead,*helpers[:size-1]]
            if size==1 and lead in mentors and profile(lead).get('crew_preference')!='solo_preferred' and job.get('kind')!='sales_lead':
                trainee=next((uid for uid in helpers if profile(uid).get('crew_preference')=='partner_required'),None)
                if trainee:ids.append(trainee)
            order=max(last_stop[day,uid] for uid in ids)+1
            reserve(day,ids,hours,area,order)
            lead_visits[lead] += 1
            for uid in ids:totals[uid]+=occupied(hours,rules)
            rows.append(dict(job=job['id'],scope=scope[:300],updated=job.get('updated_at',''),label=label,
                             day=day,staff=ids,hours=hours,area=area,stop=order,minimum_staff=size,other_dates=sorted(d for d in days if d in other_dates or (weekdays is not None and date.fromisoformat(d).strftime('%A').lower() not in weekdays)),reason=reason))
            break
        else:
            if weekdays is not None and not any(WEEKDAYS[date.fromisoformat(day).weekday()] in weekdays for day in days):
                why='No working day matches the site’s availability'
            else:
                why='Needs a multi-day plan' if hours>8 else 'No available crew fits this week'
            unplaced.append(dict(job=job['id'],label=label,reason=why,hours=hours,minimum_staff=size))
    rows.sort(key=lambda row:row['day'])
    return dict(days=days,rows=rows,staff=staff,reserved=baseline,away={d:sorted(a) for d,a in away.items()},unplaced=unplaced,held=held,flex_count=flex_count,rules=rules,booked_order=booked_order)


def build(request, monday, jobs, flex_count=None):
    rules=settings.read(request)['rules']
    if flex_count is None:flex_count=rules['flex_count']
    today=office_today()
    if monday.weekday()!=0 or monday not in (today-timedelta(days=today.weekday()),today+timedelta(days=7-today.weekday())):
        raise HTTPException(422,'Choose this week or next week.')
    days=[(monday+timedelta(days=i)).isoformat() for i in range(5) if monday+timedelta(days=i)>=today]
    from app.routers.pds_scheduling import active_people
    from app.services.pds_roles import FIELD_ROLES
    people=[p for p in active_people(request.app.state,include_unlinked=True) if p['role'] in FIELD_ROLES]
    away={}
    for day in days:
        names={r['employee_name'].strip().casefold() for r in request.app.state.timeoff_store.list_items(status='approved',calendar_range=(day,day),limit=100000)}
        away[day]={p['id'] for p in people if p['name'].strip().casefold() in names}
    profiles=crew.profiles(people,request.app.state.employees_store.list(), request.app.state)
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
    plan=propose(enriched,people,ranks._read(ranks._path(request)),profiles,days,away,flex_count,rules)
    plan['revision']=sha256(json.dumps(plan,sort_keys=True).encode()).hexdigest()
    return plan
