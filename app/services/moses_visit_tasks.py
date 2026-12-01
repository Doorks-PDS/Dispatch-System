"""Conversational entry points for the existing PDS visit editor and estimate generator."""
import re
from difflib import SequenceMatcher

from fastapi import HTTPException
from app.routers import pds_scheduling as scheduler
from app.services import moses_schedule_lookup as schedule
from app.services.pds_conversation_tasks import ask, review
from app.services.pds_visit_slot import ORDINALS, primary_visit


def schedule_crew(request, task, message, commit):
    scheduler._dispatcher(request)
    d = task["fields"]
    if commit:
        change = scheduler.VisitChange(**d['change'])
        if not any(r['id'] == task['job'] and r['visit_id'] == d['visit_id'] for r in schedule.visits(request,d['day'],{"person":"","label":"PDS"})):
            raise HTTPException(409, "That visit moved or was canceled. Check the schedule again.")
        scheduler.save_visit(task['job'], d['visit_id'], change, request)
        return f"Scheduled {d['names']} for {d['customer']} on {change.date}. " + d["slot"]
    day = schedule.day_from(message) if schedule.DAY.search(message) else d.get('day')
    if day:
        d['day'] = day
    target = re.sub(r"\b(?:"+"|".join(ORDINALS)+r") (?:job|stop)\b","visit",message,flags=re.I)
    if not task.get("wait") or schedule.NUMBER.search(target) or re.search(r"\b(?:job|ticket|visit)\b",target,re.I) and not task.get("job"):
        d["selector"] = target
    for i, name in enumerate(ORDINALS,1):
        if re.search(r"\b"+name+r" (?:job|stop)\b",message,re.I):
            d["order"]=i
    crew = re.search(r"\b(?:technicians?|techs?|crew)\s+(.+?)(?=\s+(?:for|to|on|at|as)\b|[,.;!?]?$)", message, re.I)
    if not crew:
        crew = re.search(r"\b(?:assign|schedule|put)\s+(.+?)\s+(?:to|on|for)\b",message,re.I)
        if crew and re.search(r"\b(?:job|ticket|visit)\b",crew[1],re.I):
            crew = None
    if crew or task.get("wait") == "names":
        raw = crew[1] if crew else message
        people = scheduler._people(request)
        ids, names = [], []
        for entry in re.split(r"\s*(?:,|\band\b|&)\s*",raw,flags=re.I):
            words = re.findall(r"[\w'-]+",entry.casefold())
            if not words:
                continue
            exact = [p for p in people if p['name'].casefold() == ' '.join(words)]
            matches = exact or [p for p in people if len(words)==1 and words[0] in p['name'].casefold().split()
                or len(words)>=2 and words[-1] == p['name'].casefold().split()[-1]
                and SequenceMatcher(None,words[0],p['name'].casefold().split()[0]).ratio() >= .72]
            if len(matches)!=1:
                d.pop('crew',None)
                return ask(task,'names',f"Who should be on the crew? I couldn’t match “{entry.strip()}” to one employee. Please give the crew names.")
            if matches[0]['id'] not in ids:
                ids.append(matches[0]['id']);names.append(matches[0]['name'])
        if ids:
            d.update(crew=ids,names=' and '.join(names))
    if not day:
        return ask(task,'date','Which day should I schedule the visit?')
    rows=schedule.visits(request,day,{"person":"","label":"PDS"})
    # Stop order in this instruction is the new assignment, never a search filter.
    all_ids = [[r['id'],r['visit_id']] for r in rows]
    previous_choices = d.get("choices", [])
    followup = task.get("wait") == "job" and not schedule.DAY.search(message) and not schedule.NUMBER.search(message)
    if followup and previous_choices:
        live = [[r["id"], r["visit_id"]] for r in rows]
        if live != d.get("offered_day"):
            d.pop("choices",None)
            return ask(task,"job","The schedule changed. Please give the customer or job number again.")
        rows = [r for r in rows if [r["id"],r["visit_id"]] in previous_choices]
    if (task.get('wait') in ('names','date') or task.get('review') and not schedule.NUMBER.search(target) and not any(schedule.mentions_customer(target,r) for r in rows) and not re.search(r'\b(?:at|for|with)\s+(?:the )?[\w-]+\s+(?:job|visit)',target,re.I)) and d.get('selector'):
        query=d['selector']
    elif followup:
        query=message
    else:
        query=target
    candidates=schedule.choose(rows,query)
    if not candidates:
        return ask(task,'job',f"No matching visit on {day}. Which date or customer did you mean?")
    if len(candidates)>1:
        d['offered_day']=all_ids
        d['choices']=[[r['id'],r['visit_id']] for r in candidates]
        return ask(task,'job',"Which visit?\n"+"\n".join(f"{i}. {schedule.line(r)}" for i,r in enumerate(candidates,1)))
    row=candidates[0]
    d['selector']='#'+row['job_number']
    task['job']=row['id']
    if not d.get('crew'):
        return ask(task,'names','Who should be on the crew?')
    job=request.app.state.calendar_store.get_job(row['id'])
    visit=next((v for v in [primary_visit(job),*job.get('schedule_visits',[])] if v['id']==row['visit_id']),None) if job else None
    if not visit or visit['date']!=day:
        return ask(task,'job','The visit moved. Which visit should I schedule?')
    change=dict(date=day,employee_ids=d['crew'],expected={k:visit[k] for k in ('date','employee_ids','time','order')})
    if d.get('order'):
        change['order']=d['order']
    slot=schedule.visit_slot({'published_stop_order':change.get('order',visit['order']),'published_visit_time':visit['time']})['visit_label']
    d.update(change=change,visit_id=row['visit_id'],customer=row['customer'],slot=slot)
    return review(task,f"{row['customer']} · #{row['job_number']} · {day}\nCrew: {d['names']}\n{slot}")


def standalone(request, task, message):
    if request.state.auth_role not in {"office","office_admin"}:
        raise HTTPException(403,"Office access is required to start a standalone estimate.")
    d=task['fields']
    if not d.get('scope'):
        original=task['inputs'][0]
        scope=re.search(r"\b(?:to|for)\s+((?:furnish|install|replace|repair|adjust|provide)\b.+?)(?=\s+for (?:the )?(?:customer|client)\b|$)",original,re.I)
        if scope:
            d['scope']=scope[1].strip(" .")
    if task.get('wait')=='standalone_customer':
        d['customer']=message.strip()
    elif task.get('wait')=='standalone_scope':
        d['scope']=message.strip(' .')
    if not d.get('customer'):
        return ask(task,'standalone_customer','I can start an estimate without a job ticket. What customer name should appear on it?')
    if not d.get('scope'):
        return ask(task,'standalone_scope',f"What work should the estimate for {d['customer']} cover?")
    task['standalone_card']={'customer':d['customer'],'scope':d['scope']}
    task['finished']=True
    return f"Estimate for {d['customer']}\n{d['scope']}\nOpen the estimate to review parts and pricing."
